"""Read existing bot files without importing its code, locking it or writing its files."""
import csv
from collections import OrderedDict
from datetime import datetime, timezone
import hashlib
import io
import os
from pathlib import Path
import stat
import threading

from .market import decimal
from .validation import InvalidData, decode, encode, number, snapshot, period_start
from .grouping import model_projection, validate_v2, normalized_equity, paired_trades, edge_closed_drawdowns, wallet
from .edge_history import reviewed_source, reviewed_rows, prepare_history

MAX_HISTORY_BYTES = 8 * 1024 * 1024


def positive_optional(value):
    # Missing/malformed optional capital telemetry must not hide the saved position.
    try:
        value = number(value)
        return value if value > 0 else None
    except InvalidData:
        return None


def chart_number(row, *names):
    for name in names:
        if row.get(name):
            try:
                return decimal(row[name])
            except InvalidData:
                return None
    return None


def complete_sum(values):
    return sum(values) if all(value is not None for value in values) else None


def entry_margin(trade, account, opened, samples, now):
    if opened is None:
        return None
    recorded = positive_optional(trade.get('entry_margin_usd'))
    if recorded is not None:
        return recorded
    try:
        sample = samples['accounts'][account.id]
        if sample['status'] != 'ok' or not opened <= samples['attemptedAt'] <= sample['sampledAt'] <= now:
            return None
        position = sample['positions'][account.symbol.removesuffix('USDT')]
        size, entry = number(position['size']), number(position['entryPrice'])
        expected_size = number(trade['sz']) * (1 if trade['side'] == 'LONG' else -1)
        expected_entry = number(trade['entry_price'])
        # Never borrow margin from a stale, reversed, trimmed or different entry.
        if (abs(size - expected_size) > max(1e-9, abs(expected_size) * 1e-8)
                or abs(entry - expected_entry) > max(0.01, expected_entry * 1e-8)):
            return None
        return positive_optional(position['entryMargin'])
    except (InvalidData, KeyError, TypeError):
        return None


def open_performance(pnl, capital, uses_idle=False, idle_sampled_at=None, all_model_capital=False):
    invested, equity = capital
    result = {"investedUsd": invested, "entryEquityUsd": equity,
            "investedReturnPct": pnl / invested * 100 if pnl is not None and invested is not None and invested > 0 else None,
            "entryEquityReturnPct": pnl / equity * 100 if pnl is not None and equity is not None and equity > 0 else None,
            "usesIdleBalances": uses_idle, "idleBalanceSampledAt": idle_sampled_at if equity is not None else None,
            "investedBasis": "entry_margin"}
    if all_model_capital:
        result['entryEquityBasis'] = 'all_model_capital'
    return result


def equity_open_estimate(samples, now):
    """Selected-model open P&L over the same wallets' full model entry capital."""
    if not samples:
        return None
    pnl = complete_sum([sample[0] for sample in samples])
    capital = complete_sum([sample[1] for sample in samples])
    times = [sample[2] for sample in samples]
    if (pnl is None or capital is None or capital <= 0
            or any(stamp is None or not 0 <= now - stamp <= 15000 for stamp in times)):
        return None
    fraction = number(pnl / capital * 100)
    return dict(returnPct=fraction, sampledAt=min(times)) if fraction > -100 else None


def edge_current_open_estimate(instance, selected, samples, now):
    """Telegram's open mark: P&L / (account equity - all open P&L)."""
    if not samples:
        return None
    equity, total_pnl, chosen_pnl, stamps = [], [], [], []
    for account in instance.accounts:
        sample = samples.get('accounts', {}).get(account.id)
        if not sample or sample.get('status') != 'ok':
            return None
        try:
            value, pnl, stamp = number(sample['equity']), number(sample['unrealizedPnl']), sample['sampledAt']
            if value <= 0 or not isinstance(stamp, int) or not 0 <= now - stamp <= 15000:
                return None
        except (KeyError, InvalidData, TypeError):
            return None
        equity.append(value); total_pnl.append(pnl); stamps.append(stamp)
        if selected == 'all' or account.strategy == selected:
            chosen_pnl.append(pnl)
    base = sum(equity) - sum(total_pnl)
    if base <= 0:
        return None
    fraction = number(sum(chosen_pnl) / base * 100)
    return dict(returnPct=fraction, sampledAt=min(stamps)) if fraction > -100 else None


def timestamp(value):
    try:
        if not isinstance(value, str) or len(value) > 64:
            raise InvalidData()
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        # Bot CSV's naive timestamps are explicitly written in UTC.
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        result = int(dt.timestamp() * 1000)
        if result <= 0:
            raise InvalidData()
        return result
    except (ValueError, OverflowError):
        raise InvalidData() from None


def entry_timestamp(value):
    # Manual adoption exports this exact sentinel; its actual opening time is unavailable.
    return None if value == "unknown" else timestamp(value)


def read_stable(path, limit, *, reviewed_engine=False):
    # JSON/CSV, plus the chart loader's exact adjacent reviewed module. Never
    # execute it, follow a symlink, or inspect an environment file.
    path = Path(path)
    if (path.suffix not in (".json", ".csv") and not (reviewed_engine and path.name == 'edge_engine.py')
            or path.name.startswith(".")):
        raise InvalidData()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as file:
        before = os.fstat(file.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise InvalidData()
        raw = file.read(limit + 1)
        after = os.fstat(file.fileno())
    signature = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
    if len(raw) > limit or signature(before) != signature(after):
        raise InvalidData()
    return raw, before


class BotFiles:
    def __init__(self):
        self.lock = threading.RLock()
        self.history_cache = OrderedDict()

    def cache(self, key, marker, rows):
        self.history_cache.pop(key, None)
        while self.history_cache and sum(len(v[1]) for v in self.history_cache.values()) + len(rows) > 20000:
            self.history_cache.popitem(last=False)
        self.history_cache[key] = marker, rows

    @staticmethod
    def trade_row(account, row, source="live"):
        if None in row or any(v is None for v in row.values()):
            raise InvalidData()
        opened, closed = entry_timestamp(row["entry_time"]), timestamp(row["exit_time"])
        identity = hashlib.sha256((source + ":" + account.id + ":" + row["trade_num"] + ":"
            + str(opened) + ":" + str(closed)).encode()).hexdigest()[:24]
        if row["side"] not in ("LONG", "SHORT") or opened is not None and opened > closed:
            raise InvalidData()
        return {"id": identity, "accountId": account.id, "strategy": account.strategy,
            "symbol": account.symbol, "side": row["side"], "openedAt": opened, "closedAt": closed,
            "entryPrice": decimal(row["entry_price"]), "exitPrice": decimal(row["exit_price"]),
            "netPnl": decimal(row["pnl_usd"]), "fees": decimal(row["total_fees"]), "funding": None,
            "source": source,
            "_equity": decimal(row["exit_equity"]) if row.get("exit_equity") else None,
            "_chart": {'cumulative': chart_number(row, 'cum_capital', 'final_capital'),
                'position': chart_number(row, 'pos_size_quote', 'pos_size'),
                'leverage': chart_number(row, 'leverage'),
                'combined': chart_number(row, 'combined_equity'),
                'entry': chart_number(row, 'entry_capital')}}

    def edge_history(self, instance):
        if not instance.edge_path or any(not a.edge_model for a in instance.accounts):
            raise InvalidData()
        mapping = {a.edge_model: a for a in instance.accounts}
        if len(mapping) != len(instance.accounts):
            raise InvalidData()
        info = os.stat(instance.edge_path, follow_symlinks=False)
        marker = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        key = ("edge", instance.edge_path, tuple((a.id, a.edge_model) for a in instance.accounts))
        cached = self.history_cache.get(key)
        if cached and cached[0] == marker:
            self.history_cache.move_to_end(key)
            return cached[1], info.st_mtime_ns // 1000000
        raw, info = read_stable(instance.edge_path, MAX_HISTORY_BYTES)
        if not raw.endswith(b"\n"):
            raise InvalidData()
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
        required = {"source", "model", "trade_num", "side", "entry_time", "exit_time",
                    "entry_price", "exit_price", "pnl_usd", "total_fees"}
        if (not reader.fieldnames or not required <= set(reader.fieldnames)
                or len(reader.fieldnames) != len(set(reader.fieldnames))):
            raise InvalidData()
        output, seen = [], set()
        for index, row in enumerate(reader):
            if index >= 20000 or None in row or any(v is None for v in row.values()):
                raise InvalidData()
            if row["source"] not in ("backtest", "live"):
                raise InvalidData()
            account = mapping.get(row["model"])
            if account is None:
                continue  # Other accounts in this shared log are outside the configured scope.
            trade = self.trade_row(account, row, row["source"])
            if trade["id"] in seen:
                raise InvalidData()
            seen.add(trade["id"])
            output.append(trade)
        output.sort(key=lambda t: t["closedAt"])  # Edge's stable CSV order at equal exit times.
        marker = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        self.cache(key, marker, output)
        return output, info.st_mtime_ns // 1000000

    def equity_history(self, instance, logged):
        """Same private reviewed + seed + live input as Edge's Telegram chart."""
        source, source_marker = reviewed_source(instance.edge_path)
        info = os.stat(instance.edge_path, follow_symlinks=False)
        marker = ((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns), source_marker)
        key = ('equity', instance.edge_path, str(source), instance.id,
               tuple((a.id, a.edge_model, wallet(a)) for a in instance.accounts))
        cached = self.history_cache.get(key)
        if cached and cached[0] == marker:
            self.history_cache.move_to_end(key)
            return cached[1]
        raw = reviewed_rows(source, lambda path, limit: read_stable(path, limit, reviewed_engine=True))
        offline_end = max((timestamp(row['exit_time']) for row in raw), default=None)
        accounts = instance.accounts
        mapping = {a.edge_model: a for a in accounts}
        ids = {a.id for a in accounts}
        offline = []
        for row in raw:
            account = mapping.get(row['model'])
            if account is not None:
                item = self.trade_row(account, row, 'backtest')
                item['_chart']['origin'] = 'offline_backtest'
                offline.append(item)
        logged = [dict(row, _chart=dict(row['_chart'])) for row in logged if row['accountId'] in ids]
        output = prepare_history(offline, logged, offline_end)
        if len(output) > 20000:
            raise InvalidData()
        self.cache(key, marker, output)
        return output

    def history(self, account):
        try:
            info = os.stat(account.history_path, follow_symlinks=False)
        except FileNotFoundError:
            return [], False  # A missing log does not prove zero closed trades.
        marker = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        cached = self.history_cache.get(account.history_path)
        if cached and cached[0] == marker:
            self.history_cache.move_to_end(account.history_path)
            return cached[1], True
        raw, info = read_stable(account.history_path, MAX_HISTORY_BYTES)
        if raw and not raw.endswith(b"\n"):
            raise InvalidData()  # An in-progress append must never become a fake complete row.
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
        required = {"trade_num", "side", "entry_time", "exit_time", "entry_price", "exit_price", "pnl_usd", "total_fees"}
        if not reader.fieldnames or not required <= set(reader.fieldnames) or len(reader.fieldnames) != len(set(reader.fieldnames)):
            raise InvalidData()
        output, seen = [], set()
        for row in reader:
            if None in row or any(v is None for v in row.values()) or len(output) >= 20000:
                raise InvalidData()
            if row.get("source", "live") != "live" or row.get("model", account.strategy) != account.strategy:
                raise InvalidData()  # Never blend seeded/offline backtests or other strategy records.
            trade = self.trade_row(account, row)
            if trade["id"] in seen:
                raise InvalidData()
            seen.add(trade["id"])
            output.append(trade)
        output.sort(key=lambda t: (t["closedAt"], t["id"]))
        marker = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        self.cache(account.history_path, marker, output)
        return output, True

    def chart_annotations(self, instance, now):
        """Allowlisted open entries/stops per wallet, never inferred from indicators."""
        output, complete = [], True
        with self.lock:
            for account in instance.accounts:
                if account.symbol != 'BTCUSDT' or account.strategy not in ('M1', 'M2', 'M3'):
                    continue
                try:
                    raw, info = read_stable(account.state_path, 1024 * 1024)
                    value = decode(raw)
                    if not isinstance(value, dict) or 'trade' not in value or not 0 < info.st_mtime_ns // 1000000 <= now:
                        raise InvalidData()
                    trade = value['trade']
                    if trade is None:
                        continue
                    if not isinstance(trade, dict):
                        raise InvalidData()
                    # A filled position awaiting protection still has a real entry.
                    # Approval prompts, skipped signals and closed records do not.
                    if trade.get('status') not in (None, 'ACTIVE', 'PENDING_PROTECTION'):
                        continue
                    if trade.get('side') not in ('LONG', 'SHORT') or number(trade.get('sz')) <= 0:
                        raise InvalidData()
                    opened = entry_timestamp(trade.get('entry_time'))
                    if opened is None or opened > now:
                        raise InvalidData()
                    entry = positive_optional(trade.get('entry_execution_price')) or number(trade.get('entry_price'))
                    if entry <= 0:
                        raise InvalidData()
                    history, available = self.history(account)
                    if not available:
                        raise InvalidData()
                    if any(t['openedAt'] == opened and t['side'] == trade['side'] for t in history):
                        continue  # Closing CSV/state writes can straddle a read.
                    stop = positive_optional(trade.get('sl'))
                    protection = ('unavailable' if stop is None else
                                  'pending' if trade.get('status') == 'PENDING_PROTECTION' or trade.get('sl_confirmed') is False else
                                  'confirmed' if trade.get('sl_confirmed') is True else 'saved')
                    output.append(dict(id=hashlib.sha256((account.id + ':' + str(opened) + ':' + trade['side']).encode()).hexdigest()[:24],
                        modelId=account.strategy, wallet=account.wallet, side=trade['side'],
                        enteredAt=opened, entryPrice=entry, stopPrice=stop, stopState=protection))
                except (OSError, InvalidData, ValueError, TypeError, csv.Error):
                    complete = False  # No raw path, state, exception or credential is returned.
        if len(output) > 6:
            return dict(tradeAnnotations=[], annotationStatus='unavailable', annotationSampledAt=None)
        return dict(tradeAnnotations=output, annotationStatus='ok' if complete else 'partial', annotationSampledAt=now)

    def read_position(self, account, prices, now):
        """Shared saved-position validation and mark P&L for Home and milestones."""
        raw, info = read_stable(account.state_path, 1024 * 1024)
        value = decode(raw)
        if not isinstance(value, dict) or "trade" not in value:
            raise InvalidData()
        updated = info.st_mtime_ns // 1000000
        if updated <= 0 or updated > now:
            raise InvalidData()
        history, available = self.history(account)
        trade, opened, pnl = value["trade"], None, 0.0
        price = prices.get(account.symbol)
        if trade is not None:
            if not isinstance(trade, dict) or trade.get("side") not in ("LONG", "SHORT"):
                raise InvalidData()
            size, entry = number(trade.get("sz")), number(trade.get("entry_price"))
            opened = entry_timestamp(trade.get("entry_time"))
            if size <= 0 or entry <= 0 or opened is not None and opened > now:
                raise InvalidData()
            if opened is not None and any(t["openedAt"] == opened and t["side"] == trade["side"] for t in history):
                raise InvalidData()  # State/CSV crossed a close-write boundary; retry next update.
            pnl = (price[0] - entry) * size * (1 if trade["side"] == "LONG" else -1) if price else None
        return trade, updated, history, available, price, opened, pnl

    def pnl_sample(self, instance, prices, now):
        """Read-only, instance-wide open P&L; never infer fills or fetch balances."""
        with self.lock:
            try:
                identities, values, price_times = [], [], []
                for account in instance.accounts:
                    trade, _, _, available, price, opened, pnl = self.read_position(account, prices, now)
                    if trade is None:
                        continue
                    if (not available or opened is None or pnl is None or price is None
                            or not 0 <= now - price[1] <= 15000):
                        return None
                    values.append(number(pnl))
                    price_times.append(price[1])
                    identities.append([account.id, opened, trade['side'], trade['sz'], trade['entry_price']])
                # Only an opaque position-set fingerprint leaves the server. Trims,
                # additions and closes establish a fresh baseline on the phone.
                key = hashlib.sha256(encode(sorted(identities))).hexdigest()
                return dict(positionsKey=key, value=number(sum(values)), activeCount=len(identities),
                            sampledAt=now, priceUpdatedAt=min(price_times) if price_times else None)
            except (OSError, InvalidData, ValueError, TypeError, csv.Error):
                return None

    def edge_analytics(self, instance, period, selected, now, rows=None, open_estimate=None):
        """Closed Edge history only, independent of regular trade CSVs and marks.

        The application supplies Main for every instance. Wallet twins collapse
        exactly as in the updated engine, retaining recorded combined capital.
        """
        try:
            if rows is None:
                rows, updated = self.edge_history(instance)
                if not 0 < updated <= now:
                    raise InvalidData()
            rows = self.equity_history(instance, rows)
            ids = {a.strategy for a in instance.accounts
                   if selected == 'all' or a.strategy == selected}
            selected_rows = [r for r in rows if r['strategy'] in ids]
            if any(r['closedAt'] > now for r in selected_rows):
                raise InvalidData()
            selected_rows = sorted(selected_rows, key=lambda r: r['closedAt'])
            start = period_start(period, now)
            curve = normalized_equity([r for r in selected_rows if r['closedAt'] >= start], start)
            drawdowns = edge_closed_drawdowns(selected_rows)
            scope = 'all'
            if curve is not None:
                curve.update(historySource='edge_csv', walletScope=scope, openEstimate=open_estimate)
            if drawdowns is not None:
                drawdowns['walletScope'] = scope
            return curve, drawdowns
        except (OSError, InvalidData, ValueError, TypeError, csv.Error):
            return None, None  # Never substitute regular trade CSVs or another instance.

    def build(self, instance, period, selected, prices, now, mode="real", version=1, idle_balances=None, clock=None,
              shared_chart=False, chart_instance=None, chart_balances=None, all_model_capital=False):
        with self.lock:
            def analytics(rows=None, estimate=None):
                if version != 2:
                    return None, None
                if shared_chart:
                    if chart_instance is None:
                        return None, None
                    mark = edge_current_open_estimate(chart_instance, selected, chart_balances, now) if mode == 'real' else None
                    return self.edge_analytics(chart_instance, period, selected, now,
                        rows if instance.id == chart_instance.id else None, mark)
                return self.edge_analytics(instance, period, selected, now, rows, estimate)
            if mode == "edge":
                rows, updated = self.edge_history(instance)
                if updated <= 0 or updated > now:
                    raise InvalidData()
                histories = {a.id: [r for r in rows if r["accountId"] == a.id] for a in instance.accounts}
                accounts = [{"id": a.id, "label": a.label, "equity": None, "unrealizedPnl": 0.0}
                            for a in instance.accounts]
                return self.summarize(instance, period, selected, histories, accounts, [], [],
                                      True, [], [], now, mode, version,
                                      edge_analytics=analytics(rows))
            if mode != "real":
                raise InvalidData()
            accounts, positions, histories, state_times, price_times, strategies = [], [], {}, [], [], []
            invested, entry_equities = [], []
            uses_idle, idle_times = False, []
            equity_samples = []
            complete = True
            for account in instance.accounts:
                trade, updated, history, available, price, opened, pnl = self.read_position(account, prices, now)
                histories[account.id] = history
                chosen = selected == "all" or selected == (account.strategy if version == 2 else account.id)
                if chosen:
                    complete = complete and available
                    state_times.append(updated)
                entry_equity = None
                status = "Flat (saved state)"
                if price and chosen:
                    price_times.append(price[1])
                if trade is not None:
                    size, entry = number(trade.get("sz")), number(trade.get("entry_price"))
                    mark = price[0] if price else None
                    status = trade.get("status") if trade.get("status") in ("ACTIVE", "PENDING_PROTECTION") else "Open (saved state)"
                    if chosen:
                        if version == 2:
                            notional = positive_optional(trade.get("pos_size_quote", size * entry))
                            leverage = positive_optional(trade.get("leverage"))
                            invested_capital = positive_optional(notional / leverage) if notional is not None and leverage is not None else None
                            # Saved bot leverage is exposure/account equity, not the
                            # exchange leverage or cash margin committed at entry.
                            # Prefer an original cash snapshot; otherwise use matched
                            # HL entry notional / actual venue leverage from the
                            # existing read-only account request, including legacy trades.
                            invested.append(entry_margin(trade, account, opened, idle_balances, now))
                        positions.append({"id": hashlib.sha256((account.id + ":" + str(opened)).encode()).hexdigest()[:24],
                            "accountId": account.id, "symbol": account.symbol, "side": trade["side"],
                            "size": size, "entryPrice": entry, "markPrice": mark, "unrealizedPnl": pnl,
                            "leverage": number(trade.get("leverage")),
                            "stopPrice": number(trade.get("sl")) if trade.get("sl") else None})
                        if version == 2:
                            # Telegram Current Trade Stats uses saved quote / leverage.
                            # Do not substitute a guessed quote when that input is absent.
                            positions[-1]['_investedCapital'] = invested_capital if 'pos_size_quote' in trade else None
                    if version == 2 and opened is not None:
                        entry_equity = positive_optional(trade.get("entry_capital"))
                elif version == 2:
                    uses_idle = uses_idle or all_model_capital
                    sample = (idle_balances or {}).get('accounts', {}).get(account.id)
                    attempted = (idle_balances or {}).get('attemptedAt')
                    # A balance fetched before this saved flat state could still include
                    # that wallet's prior position. Require a new demand-only refresh.
                    if sample and sample['status'] == 'ok' and updated <= attempted <= sample['sampledAt'] <= now:
                        idle_equity = number(sample['equity'])
                        if idle_equity >= 0:
                            entry_equity = idle_equity
                            idle_times.append(sample['sampledAt'])
                # Updated clients request all models: saved capital for open legs
                # plus valid idle cash for flat legs. Legacy clients keep their
                # active-only basis; the separate chart estimate is unchanged.
                if trade is not None or all_model_capital:
                    entry_equities.append(entry_equity)
                if version == 2:
                    # Legacy direct-reader estimate; the authenticated app uses
                    # the shared Main mark from the same HL equity/P&L sample.
                    # Model filters change the numerator, not the portfolio
                    # capital denominator within those same wallet(s).
                    stamp = price[1] if chosen and price else now if not chosen else None
                    equity_samples.append((pnl if chosen else 0.0, entry_equity, stamp))
                accounts.append({"id": account.id, "label": account.label, "equity": None, "unrealizedPnl": pnl})
                if chosen:
                    strategies.append({"id": account.id, "name": account.strategy, "status": status,
                        "signal": "UNAVAILABLE", "reason": "Saved position status; current strategy signals are not exported.",
                        "evaluatedAt": updated})
            btc_ticker = prices.ticker("BTCUSDT") if version == 2 else None
            if version == 2 and clock is not None:
                now = max(now, clock())
            if btc_ticker is not None and btc_ticker['updatedAt'] > now:
                btc_ticker = None  # An event arriving after this snapshot belongs to the next update.
            return self.summarize(instance, period, selected, histories, accounts, positions, strategies,
                                  complete, state_times, price_times, now, mode, version,
                                  capital=(complete_sum(invested), complete_sum(entry_equities)),
                                  btc_ticker=btc_ticker,
                                  uses_idle=uses_idle,
                                  idle_sampled_at=min(idle_times) if all_model_capital and idle_times else None,
                                  all_model_capital=all_model_capital,
                                  edge_analytics=analytics(estimate=equity_open_estimate(equity_samples, now)))

    @staticmethod
    def summarize(instance, period, selected, histories, accounts, positions, strategies,
                  complete, state_times, price_times, now, mode, version=1, capital=(None, None), btc_ticker=None,
                  uses_idle=False, idle_sampled_at=None, edge_analytics=(None, None), all_model_capital=False):
        chosen_count = sum(selected == "all" or selected == (a.strategy if version == 2 else a.id)
                           for a in instance.accounts)
        if version == 2:
            histories, accounts, positions, strategies = model_projection(
                instance, histories, accounts, positions, strategies)
        start = period_start(period, now)
        selected_rows = [r for aid, rows in histories.items() if selected == "all" or aid == selected for r in rows]
        if any(r["closedAt"] > now for r in selected_rows):
            raise InvalidData()
        trades = sorted((r for r in selected_rows if r["closedAt"] >= start), key=lambda r: (r["closedAt"], r["id"]))
        chosen_accounts = [a for a in accounts if selected == "all" or a["id"] == selected]
        upnl = sum(a["unrealizedPnl"] for a in chosen_accounts) if all(a["unrealizedPnl"] is not None for a in chosen_accounts) else None
        curve, running = [], 0.0
        for row in trades:
            running += row["netPnl"]
            equity = row["_equity"] if selected != "all" and version == 1 else None
            if curve and curve[-1]["timestamp"] == row["closedAt"]:
                curve[-1].update(pnl=running, equity=equity)
            else:
                curve.append({"timestamp": row["closedAt"], "pnl": running, "equity": equity})
        monthly = {}
        for row in (trades if version == 2 else selected_rows):
            dt = datetime.fromtimestamp(row["closedAt"] / 1000, timezone.utc)
            key = dt.year, dt.month
            monthly[key] = monthly.get(key, 0) + row["netPnl"]
        result = {"schemaVersion": 1, "instance": instance.label, "generatedAt": now,
            "live": mode == "real" and chosen_count > 0 and len(price_times) == chosen_count, "period": period, "selectedAccount": selected,
            "currency": "USD", "dataSource": "bot_files_binance" if mode == "real" else "edge_csv",
            "historyMode": mode, "pnlBasis": "logged_fees_only",
            "stateUpdatedAt": min(state_times) if state_times else None, "priceUpdatedAt": min(price_times) if price_times else None,
            "accounts": accounts, "positions": positions, "strategies": strategies,
            "metrics": {"equity": None, "unrealizedPnl": upnl,
                "realizedPnl": running if complete else None, "closedTrades": len(trades) if complete else None,
                "winRatePct": 100 * sum(r["netPnl"] > 0 for r in trades) / len(trades) if complete and trades else None},
            "curve": curve if complete else [],
            "monthlyReturns": [{"year": y, "month": m, "returnPct": None, "pnl": pnl}
                for (y, m), pnl in sorted(monthly.items())] if complete else [],
            "trades": [{k: v for k, v in t.items() if not k.startswith('_')} for t in trades]}
        if version == 2:
            result['portfolioAvailable'] = instance.id == 'main'
            result['normalizedEquity'], result['edgeDrawdowns'] = edge_analytics
            result['realDrawdowns'] = None  # Legacy field; never mislabel Edge history as real trades.
            result["openPerformance"] = open_performance(upnl, capital, uses_idle, idle_sampled_at, all_model_capital) if mode == "real" else None
            result["btcTicker"] = btc_ticker if mode == "real" else None
            return validate_v2(result, instance.label)
        return snapshot(result, [a.id for a in instance.accounts], instance.label)
