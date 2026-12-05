"""Public spot MACD charts; no bot imports, credentials, balances or idle polling."""
import asyncio
import copy
import json
import time
from urllib.parse import urlencode
from urllib.request import urlopen
from urllib.error import HTTPError

from .validation import InvalidData, integer, number

INTERVAL = 900000
HISTORY = 24999  # Bot's 25k spot buffer, excluding the open partial candle.
DISPLAY = 96
FORCED_REFRESH_WAIT_SECONDS = 8
LIVE_CHART_WINDOW = 1024
LIVE_CHART_QUERY = b'view=chart&history=1024&live=1'
COMPAT_LIVE_CHART_QUERY = b'view=chart&history=512&live=1'
LEGACY_LIVE_CHART_QUERY = b'view=chart&history=256&live=1'
LIVE_CHART_QUERIES = {LIVE_CHART_QUERY: LIVE_CHART_WINDOW,
                      COMPAT_LIVE_CHART_QUERY: 512, LEGACY_LIVE_CHART_QUERY: 256}
SPANS = (("M1", 300, 900, 300), ("M2", 450, 1350, 450), ("M3", 600, 1800, 600))


class MarketRateLimited(InvalidData):
    """A public provider throttle remains binding even for an explicit refresh."""


def fetch_candles(start, end):
    query = urlencode({"symbol": "BTCUSDT", "interval": "15m", "startTime": start,
                       "endTime": end, "limit": 1000})
    # Both are public spot klines. No keys, headers or bot state enter this request.
    for host in ("api.binance.com", "data-api.binance.vision"):
        try:
            with urlopen(f"https://{host}/api/v3/klines?{query}", timeout=4) as response:
                if response.status != 200:
                    raise InvalidData()
                raw = response.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise InvalidData()
            rows = json.loads(raw)
            candle_page(rows, start, end // INTERVAL * INTERVAL)
            return rows
        except HTTPError as error:
            # Both hosts share Binance's limits: do not evade throttling/IP bans.
            code = error.code
            error.close()
            if code in (418, 429):
                raise MarketRateLimited() from None
        except (OSError, ValueError, InvalidData):
            pass
    raise InvalidData() from None


def candle_page(rows, start, end):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 1000:
        raise InvalidData()
    output = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 12:
            raise InvalidData()
        stamp = integer(row[0], 1)
        close = number(float(row[4])) if isinstance(row[4], str) else None
        if (stamp % INTERVAL or not start <= stamp <= end or close is None or close <= 0
                or integer(row[6]) != stamp + INTERVAL - 1
                or output and stamp != output[-1][0] + INTERVAL):
            raise InvalidData()
        output.append((stamp, close))
    if output[0][0] != start:
        raise InvalidData()
    return output


def macd_models(candles):
    return warmed_macd(candles, DISPLAY)[0]


def warmed_macd(candles, display):
    if len(candles) != HISTORY:
        raise InvalidData()
    models, states = [], []
    for model, fast, slow, signal in SPANS:
        # Same seeded, recursive EMA as pandas ewm(span=..., adjust=False).
        ema_fast = ema_slow = candles[0][1]
        ema_signal = 0.0
        af, ass, ag = (2.0 / (span + 1) for span in (fast, slow, signal))
        points = []
        for index, (stamp, close) in enumerate(candles):
            if index:
                ema_fast = (1 - af) * ema_fast + af * close
                ema_slow = (1 - ass) * ema_slow + ass * close
            macd = ema_fast - ema_slow
            if index:
                ema_signal = (1 - ag) * ema_signal + ag * macd
            if index >= HISTORY - display:
                points.append({"timestamp": stamp, "macd": number(macd),
                               "signal": number(ema_signal), "histogram": number(macd - ema_signal)})
        models.append({"id": model, "fastPeriod": fast, "slowPeriod": slow,
                       "signalPeriod": signal, "points": points})
        states.append((ema_fast, ema_slow, ema_signal))
    return models, states


def project_macd(model, state, candle):
    fast, slow, signal = state
    af, ass, ag = (2.0 / (model[key] + 1) for key in ("fastPeriod", "slowPeriod", "signalPeriod"))
    close = candle["close"]
    macd = number(((1 - af) * fast + af * close) - ((1 - ass) * slow + ass * close))
    signal = number((1 - ag) * signal + ag * macd)
    return dict(model, points=[dict(timestamp=candle["timestamp"], macd=macd,
                                   signal=signal, histogram=number(macd - signal))])


def chart_time(value, now):
    """Recheck the final timestamp after independent chart components finish reading."""
    value['generatedAt'] = now
    target = now // INTERVAL * INTERVAL - INTERVAL
    if value.get('status') == 'ok' and value['models'][0]['points'][-1]['timestamp'] != target:
        value['status'] = 'stale'
    if value.get('candleStatus') == 'ok' and value['candles'][-1]['timestamp'] != target:
        value['candleStatus'] = 'stale'
    if value.get('formingCandle') is not None and (value['formingCandle']['timestamp'] != target + INTERVAL or
            not 0 <= now-value['candleSampledAt'] <= 15000):
        value.update(formingCandle=None, formingModels=[], candleStatus='stale')
        if value.get('chartModels'):
            value['chartMacdStatus'] = 'stale'
    return value


class Indicators:
    def __init__(self, clock=lambda: int(time.time() * 1000), fetch=fetch_candles, candle_fetch=fetch_candles):
        from .candles import CandleSeries, LiveCandleSeries
        self.price_candles = CandleSeries(clock, candle_fetch)
        self.live_candles = LiveCandleSeries(clock, candle_fetch)
        self.clock, self.fetch = clock, fetch
        self.candles = []
        self.pending_candles = []  # Validated seed progress, never exposed as a partial chart.
        self.models = []
        self.task = None
        self.sampled_at = None
        self.retry_at = 0
        self.rate_limited_until = 0
        self.failed = False
        self.bot_charts = {}
        self.public_chart_cache = None
        self.reconstruction_cache = {}

    async def chart(self, instance, live=False, history=LIVE_CHART_WINDOW, force=False):
        if live and history not in LIVE_CHART_QUERIES.values():
            raise InvalidData()
        series = self.live_candles if live else self.price_candles
        prices = series.get(force=True) if force else series.get()
        if (live or force) and getattr(series, 'task', None) is not None and not series.task.done():
            await asyncio.shield(series.task)
            prices = series.get()
        # Read the capture after price I/O, so a new bot export during that wait
        # is included in the same response rather than being stuck one poll behind.
        value = await self.get(instance, force=True) if force else await self.get(instance)
        value.update(prices)
        if live:
            # Older APKs retain their exact window while sharing the larger OHLC cache.
            all_closed = value['candles']
            self._extend_chart(instance, value, all_closed)
            if all_closed and not value['chartModels'] and value.get('source') in ('bot_spot_closed', 'binance_spot_closed'):
                self._public_chart(value, all_closed)
            value.update(chartWindow=history, candles=all_closed[-(history - 1):])
            value['chartModels'] = [dict(model, points=[dict(point) for point in model['points'][-(history - 1):]])
                                    for model in value['chartModels']]
        return chart_time(value, self.clock())

    def _extend_chart(self, instance, value, closed):
        from .chart_indicators import extend_chart, reconstruct_chart
        if not closed or not value['models']:
            extend_chart(value)
            return
        key = getattr(instance, 'id', instance.label)
        cached = self.reconstruction_cache.get(key)
        inputs = closed, value['models']
        if cached is None or cached[0] != inputs:
            self.reconstruction_cache[key] = cached = (inputs, reconstruct_chart(value['models'], closed))
        extend_chart(value, cached[1])

    def _public_chart(self, value, closed):
        # Warm up with public history, then calculate on the exact closes used in
        # the visible OHLC series. Never splice this estimate into captured MACD.
        first, last = closed[0]['timestamp'], closed[-1]['timestamp']
        earliest = last - (HISTORY - 1) * INTERVAL
        warmup = [item for item in self.candles if earliest <= item[0] < first]
        if (len(warmup) != HISTORY - len(closed) or not warmup or
                warmup[0][0] != earliest or warmup[-1][0] + INTERVAL != first):
            target = self.clock() // INTERVAL * INTERVAL - INTERVAL
            self._demand_public(target)
            if self.task is not None and not self.task.done():
                value['chartMacdStatus'] = 'loading'
            return
        visible = tuple((c['timestamp'], c['close']) for c in closed)
        cache_key = (self.sampled_at, visible)
        if self.public_chart_cache is None or self.public_chart_cache[0] != cache_key:
            models, states = warmed_macd(warmup + list(visible), len(visible))
            self.public_chart_cache = cache_key, models, states
        _, models, states = self.public_chart_cache
        value['chartModels'] = models
        forming = value.get('formingCandle')
        value['formingModels'] = [project_macd(model, state, forming) for model, state in zip(models, states)] if forming else []
        value['chartMacdStatus'] = 'ok' if value['candleStatus'] == 'ok' else 'stale'
        value['chartMacdSource'] = 'binance_spot_closed'

    async def get(self, instance, force=False):
        now = self.clock()
        if getattr(instance, "alerts_path", ""):
            # Import lazily to keep public candle constants in one canonical module.
            from .bot_indicators import bot_chart
            value = await asyncio.to_thread(bot_chart, instance, now)
            key = instance.alerts_path
            if value is not None:
                self.bot_charts[key] = value
                return copy.deepcopy(value)
            retained = self.bot_charts.get(key)
            if retained is not None:
                # Once this instance exports bot charts, never silently replace them
                # with an independently calculated public-market chart after failure.
                if retained["sampledAt"] <= now:
                    value = copy.deepcopy(retained)
                    value.update(instance=instance.label, generatedAt=now, status="stale")
                    return value
                return {"schemaVersion": 2, "instance": instance.label, "generatedAt": now,
                        "source": "bot_spot_closed", "symbol": "BTCUSDT", "intervalMinutes": 15,
                        "status": "failed", "sampledAt": None, "models": []}
        target = now // INTERVAL * INTERVAL - INTERVAL
        fresh = bool(self.candles and self.candles[-1][0] == target)
        self._demand_public(target, force=force)
        if force and self.task is not None and not self.task.done():
            try:
                await asyncio.wait_for(asyncio.shield(self.task), timeout=FORCED_REFRESH_WAIT_SECONDS)
            except asyncio.TimeoutError:
                pass  # Keep a cold seed running; do not block the page for minutes.
            return await self.get(instance)
        refreshing = self.task is not None and not self.task.done()
        status = ("ok" if fresh else "stale" if self.models else
                  "loading" if refreshing else "failed" if self.failed else "loading")
        return {"schemaVersion": 2, "instance": instance.label, "generatedAt": now,
                "source": "binance_spot_closed", "symbol": "BTCUSDT", "intervalMinutes": 15,
                "status": status, "sampledAt": self.sampled_at, "models": copy.deepcopy(self.models)}

    def _demand_public(self, target, force=False):
        now = self.clock()
        fresh = bool(self.candles and self.candles[-1][0] == target)
        if (force or not fresh) and (self.task is None or self.task.done()) and (
                now >= self.retry_at or force and now >= self.rate_limited_until):
            self.task = asyncio.create_task(self._refresh(target, force=force))

    async def _refresh(self, target, force=False):
        try:
            # Keep only the needed closed window; publish atomically after complete gap checks.
            earliest = target - (HISTORY - 1) * INTERVAL
            previous = self.pending_candles or self.candles
            candles = [c for c in previous if earliest <= c[0] <= target]
            if force and candles and candles[-1][0] == target:
                candles = candles[:-1]  # Re-read the final closed input, even within the same candle bucket.
            start = candles[-1][0] + INTERVAL if candles else earliest
            while start <= target:
                rows = await asyncio.to_thread(self.fetch, start, target + INTERVAL - 1)
                page = candle_page(rows, start, target)
                candles.extend(page)
                self.pending_candles = candles
                start = page[-1][0] + INTERVAL
            models = macd_models(candles)
            self.candles, self.models = candles, models
            self.pending_candles = []
            self.sampled_at = self.clock()
            self.public_chart_cache = None
            self.failed = False
            self.retry_at = 0
        except Exception as error:
            # Do not emit provider responses/exceptions or replace last good data with zeros.
            self.failed = True
            self.retry_at = self.clock() + 30000
            if isinstance(error, MarketRateLimited):
                self.rate_limited_until = self.retry_at
