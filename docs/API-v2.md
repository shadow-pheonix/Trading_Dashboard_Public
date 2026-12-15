# Model dashboard API v2

V2 uses the same per-instance Bearer authentication, privacy allowlist, GET-only
HTTP interface, response limits, stream revocation and price lifecycle as
[v1](API.md). V1 responses and account selectors remain available to older APKs.
Neither version grants trading or bot service control.

## Private connection keys

New connections use `TD1.` followed by unpadded base64url-encoded UTF-8 JSON
containing `url` (an HTTPS origin) and `key` (the existing raw access token).
The app extracts both, validates them before connecting, and saves them only in
Android Keystore-encrypted connection records. The source and APK contain no
deployment address. HTTP, query strings, fragments, embedded credentials,
paths and malformed keys are rejected with errors that disclose neither value.
API, streaming, balance, MACD and alert requests use the saved connection address
and send only the inner token as Bearer authentication. The connection code is
never a query parameter or authorization header. Updates download directly from
public GitHub Releases without using saved server addresses or credentials. Existing saved
connections retain their addresses and tokens; new raw-token-only entries require
an encoded connection key. Encoding hides the address from public source/APKs,
not from a person holding the key. The [private key formatter](../scripts/encode-connection-key.py)
wraps existing tokens without rotating them, printing them, or overwriting files.

## Endpoints and model projection

`GET /v2/dashboard` and authenticated WebSocket `/v2/live` accept `period`, `model`
and `mode`. Defaults are `1M`, `all`, `real`; model values are `all`, `M1`, `M2`,
`M3`. Other account/instance selectors are rejected. The key alone determines
instance scope. `/healthz` never activates prices, files or balance queries.
The optional `portfolioAvailable` capability is true only for the configured
primary (`main`) instance. Its key may request `GET /v2/dashboard?view=portfolio`:
this exact, parameter-free view returns current Home projections and balances
for configured instances, with complete-or-null totals. An instance with a known,
successful combined balance below $1,000 is omitted from this Portfolio response;
all totals and the original-equity return use the remaining entries. Exactly
$1,000 qualifies, and funding an instance again automatically includes it on the
next refresh. Failed/missing balances stay unknown instead of being excluded.
If every instance is below the threshold, the route returns 503 rather than a
misleading return or an empty document unsupported by existing APKs. Individual
instance dashboards and balances are unchanged. Other keys receive 403
before any cross-instance reads or account queries. Revocation is checked again
before returning the response. No history, chart, alert or trading endpoint gains
cross-instance access. Collection is demand-only, with existing ten-second account
sample caching; the client requests it only while that view is resumed.
The Portfolio summary displays total P&L as `totals.equity - totals.originalEquity`
beside the existing original-equity return percentage. Equity already includes
open P&L; the app never adds `totals.unrealizedPnl` again. That separate Open P&L
section remains independent. Unknown equity or original investment leaves the
total P&L unavailable, never zero or an estimate.


Snapshots have `schemaVersion=2` and `selectedModel` in place of `selectedAccount`.
Their accounts array contains M1, M2 and M3, and position/trade `accountId` means
model ID. Strategies are also grouped by model. Other field types follow v1.
V2 strategy `signal` describes saved position direction: `LONG`, `SHORT`,
`LONG + SHORT`, or `FLAT`; it is not a current crossover evaluation. The Strategies
page uses the [MACD chart view](#macd-strategy-charts) instead of repeating Home's
position details. Bot evaluations remain in memory, with no new bot export or bot changes.
Open positions combine size and P&L only within the same model, symbol and
direction. Entry price and leverage are weighted by size. Different directions
remain separate; differing saved stops are listed individually. Missing mark prices keep
P&L unavailable; saved flat models have zero open P&L. A model with no configured
accounts has no positions, zero open P&L, and unavailable balance.
Home shows entry notional (`size × size-weighted entryPrice`) as combined USD
size with optional `effectiveLeverage` in parentheses, such as `$38,500.52 (4.0x)`.
This uses Telegram Current Trade Stats' calculation: combined entry notional
divided by the sum of each leg's saved `pos_size_quote / leverage`. It uses
saved bot sizes rather than querying live exchange positions. Missing capital
in any leg leaves this field null and hides the suffix; older servers omit it.
The existing size-weighted `leverage` field remains unchanged. Home replaces
the mark cell with saved stop prices. Position details retain
BTC size, mark and leverage and add USD size. The optional v2 `stopPrices` array
contains sorted distinct positive stops only when every grouped wallet has one.
A shared `stopPrice` remains null when they differ, preserving older clients;
Home displays the midpoint if the spread (highest minus lowest) is at most
0.1% of that midpoint, labelled Stop loss (midpoint); larger differences stay
separate. Position details always retain exact saved stops. Missing stops leave
both the shared value and the list unavailable. This is presentation only:
saved stops and V1 position fields are unchanged.

`real` continues using regular real-trade CSVs and saved state plus Binance
prices. `edge` combines both backtest and live rows from the edge CSV and never
activates saved-state or price reads. Home always requests `real`, `All`, `all`;
Analytics and Trades have independent source, period and model selections.

## MACD strategy charts

Authenticated `GET /v2/dashboard?view=macd` returns a separate indicator document;
it accepts only that exact query. No new proxy path is required.
The response contains `schemaVersion=2`, `instance`, `generatedAt`,
`source` (`bot_spot_closed` or `binance_spot_closed`), `symbol=BTCUSDT`, `intervalMinutes=15`, `status`,
`sampledAt`, and `models`. Each model has `id`, `fastPeriod`, `slowPeriod`,
`signalPeriod` and 96 ordered `points` of `timestamp`, `macd`, `signal`, `histogram`.
Point timestamps are candle opening times; only fully closed candles are included.

Opening Strategies, returning to it, resuming the app there, and both refresh
buttons send one authenticated `X-Dashboard-Refresh: 1` request. It bypasses chart
freshness and ordinary failure caches, awaits the shared price fetch, then reads
the latest bot capture. Public seeding waits at most eight seconds before returning
loading while the shared task continues. Provider 418/429 cooldowns remain binding.
Normal five-second live polling uses the existing cache; no chart request polls
wallets or changes a bot. Only a single exact refresh header is accepted after
authentication. Legacy chart/MACD fallbacks keep the header; older servers may
ignore it. Strategy refresh progress is separate from the dashboard connection,
and its button stays available during a reconnect or an in-flight chart request.

When the bot's export is available, `bot_spot_closed` copies its existing MACD
and signal series from evaluation, without calculating EMA or fetching candles
in the dashboard. The API reads one `macd_chart` row from the instance's existing
alert outbox with SQLite read-only/query-only access. The bot captures 96 closed
points per model, collapses identical Wallet B models, and writes one atomic
replaceable document (maximum 64 KiB) on existing bounded notification workers.
It saves chart values, not credentials, wallet identities or trade state. No
archive accumulates; after 1,000 alternating replacements the synthetic SQLite
fixture remained under 256 KiB, including test alerts. The existing alert
retention remains separate. Older worker completions cannot replace newer data.
Stale, missing or corrupt exports retain the last bot chart visibly stale; once
an instance supplies an export in the API process, an outage does not switch it
to independent EMA. A dashboard restart reads the saved export again.

Before the export's human bot activation and first successful evaluation,
`binance_spot_closed` remains the explicitly labelled public-market calculation.
It is not a captured bot evaluation or trade signal. It uses [Binance's public spot klines](https://github.com/binance/binance-spot-api-docs/blob/master/faqs/market_data_only.md),
the bot's 300/900/300, 450/1350/450 and 600/1800/600 spans, recursively seeded
EMA (`adjust=False`), and its 24,999 closed-candle window. MACD is fast EMA minus
slow EMA; signal is the EMA of MACD; histogram is MACD minus signal.
Gaps, partial candles and nonfinite values reject the whole update. The chart
does not imply the bot evaluated that candle or passed its entry gates.

For the public-market source, the backend shares one lazy in-memory candle cache
across authenticated instances;
initial pagination is followed by incremental fetching only on requests for a
new closed candle. Public spot requests use `api.binance.com` with
`data-api.binance.vision` as a validated fallback; each attempt has a four-second
socket timeout and a one-MiB response limit. Throttling/IP bans do not switch
hosts. Validated pages survive a failed seed in memory, so retry resumes at the
missing page; no partial chart is published. An active seed retry is loading,
not a completed failure, and clears the app's previous failure message. There
is no timer, idle collection, balance query or bot file write. Simultaneous requests share the seed/update task. Status is `loading`,
`ok`, `failed`, or `stale`; failures retain the last complete chart visibly stale,
with a 30-second retry cooldown. The app requests this view only in foreground
Strategies, retries loading every two seconds, checks ready data every 30 seconds,
and cancels its requests on tab exit/background. Portfolio WebSockets are unchanged.
The phone saves the last validated complete chart per connection in private app
storage and shows it before the next request. Saved charts are labelled while
refreshing; expired candles remain visibly stale. Loading or failed responses do
not erase a complete chart. Credential changes invalidate the cache, forgetting
an instance deletes it, and no raw dashboard key is serialized into chart files.
First use without a saved chart still requires the server's initial calculation.

### Candle preview and full-screen charts

Legacy authenticated `GET /v2/dashboard?view=chart` adds `candles`, `candleStatus` and
`candleSampledAt` to the indicator document. It accepts only that exact query;
the MACD-only view remains unchanged and does not fetch OHLC. Each of the 96
ordered candles contains `timestamp`, `open`, `high`, `low` and `close` from public
BTCUSDT spot klines. Times are aligned 15-minute opening times for fully closed
candles. Positive finite prices and low/open/close/high ordering are validated;
gaps, duplicates, partial or incomplete windows reject the update.

The demand-only OHLC cache is shared across instances. One bounded request seeds
the latest 96 candles, and requests for a new closed-candle boundary refresh that
window. It reuses the public provider timeout, byte limit and rate-limit policy
above. Concurrent viewers share a task. Failure retains the complete window with
`stale` status and a 30-second cooldown; there is no idle collector, balance query
or bot write. Candle freshness is independent of the MACD document's status.
The legacy view keeps the captured bot evaluation and closed spot data. Current
apps use the [extended live view](#live-candle-and-extended-macd).

The previews fit about one candle or closed MACD sample per 5 dp of actual plot
width, up to 512 available samples, with sparse axes; MACD keeps at least its
existing 96-sample phone window when available. MACD previews use extended
closed history when available and fall back to the legacy 96-sample series;
provisional MACD stays in full-screen charts. The BTC preview and model headers
open one full-screen stack with BTC above M1, M2 and M3. All four panes use a
shared time axis and independent vertical scales. BTC occupies 44% of the plot
and the MACD panes divide the remaining space evenly. Double-tap a pane to
expand it, then double-tap again or press Back to restore the stack with its
current viewport, scales and inspection. Back from the stack returns to Strategies.
The app header, app navigation and system bars are hidden. A compact top bar
contains Back, rotation, Refresh and chart options. The options include the
entry/stop overlay toggle, crosshair, Follow latest, zoom and scale reset.
The BTC pane retains all M1/M2/M3 trade overlays. Portrait starts with the latest
60 candles. Landscape defaults to 120–512, using about 6 dp per candle after
reserving 120 dp for the price axis and right gap, capped by available history.
All modes zoom between 12 and 1,024 and pan throughout the retained history.
A stable 56 dp right inset (capped at 20% of plot width) leaves space between the
latest candle and price axis in both orientations. It sets default candle spacing,
while the entire plot up to the price axis stays drawable and selectable. Panning
into the gap reveals real candles, MACD and entry markers there; automatic scales
include those visible samples. The right inset does not change the selected zoom.
No clipping, selection clamp or false time boundary is placed at the inset edge,
and no synthetic candles fill the gap. Stop/quote rays extend to the actual axis.
Horizontal dragging may move past the latest candle into empty future time. The
axis projects future time, and the crosshair can move into it. Candle and MACD
readouts require an actual sample. An entirely future window keeps a recent-data vertical scale,
without treating the deliberate empty area as a load failure. Manual time windows
stay anchored across quote updates and rollover; Follow latest restores the
orientation/width-based default view and right inset. Zoom buttons use the centre in future
windows and the right edge only when exactly following the latest data.
Pinch zoom anchors at the gesture centroid. Tap or hold to show the crosshair.
Drag a finger from anywhere in the plot to move the active crosshair without
repositioning it on touch-down. The vertical guide follows continuous time
across panes, while the horizontal guide and value label follow the active pane.
The nearest candle slot supplies OHLC and MACD readouts. Missing MACD points
leave gaps. Manual horizontal windows remain anchored by timestamp as data changes.
Each gesture delta and axis adjustment updates the latest stored window/scale,
independently of render timing. Input handlers keep the selected connection as
their identity while data loads, so a refresh does not restart a drag.
The dashboard follows the device's orientation preference and supports resizable
tablet windows. Strategy charts inherit the current orientation; their rotation
button explicitly toggles landscape and portrait. Leaving a fullscreen chart
restores the prior orientation setting, including automatic rotation. OHLC
appears on the price pane during inspection. Default time windows adapt to the
new width. Manual zoom and pan stay in place until Follow latest.
Android large-screen/windowing policy can override requested orientation.
Dragging the bottom time axis adjusts horizontal
zoom within the same 12–1,024 limits; its double-tap resumes following latest.

Automatic price scale fits only visible candles, excluding entry/stop levels.
Distant stops stay outside the view instead of compressing the candles or
clamping a badge to a false price. Drag the right price axis vertically to set
a manual scale; dragging inside that pane then moves its vertical position.
Pinch changes horizontal candle spacing only, even when a vertical scale is
manual or the horizontal zoom limit has been reached. Only a right-axis drag
changes the manual vertical span. Each MACD pane has its own axis. Manual ranges
survive quote updates and horizontal navigation. Double-tap an axis to reset
that scale, or choose Reset vertical scales in the chart menu to restore all
axes without moving the horizontal window.
Axis gestures use separate hit regions from inspection and chart panning.
The price gutter and toolbar stay independent of changing data.

The phone's existing private per-connection cache retains both closed series.
An active-session refresh retains its accepted online snapshot while fetching;
it does not replace it with the closed-only disk copy. A new foreground session
or changed connection/credential still loads the safe disk cache first.
Partial responses keep the other complete series visibly stale; loading and
failures do not replace it with invented values. Older servers returning 400 for
the 1,024 view fall back to the 512 and 256 live views, then the legacy chart and
MACD-only requests. Old applications retain their original response shape.
The original foreground/lock/cancellation rules apply to the full-screen view.
Phone gesture handling, appearance and system-bar restoration require device
verification in addition to the viewport, alignment and pane geometry tests.

### Live candle and extended MACD

Current apps request the exact authenticated query
`GET /v2/dashboard?view=chart&history=1024&live=1`. It returns `chartWindow=1024`,
1,023 final `candles` and a separate `formingCandle`, covering 256 hours.
The 512- and 256-slot views share the same public spot cache. A cold load uses
two bounded Binance pages. Subsequent five-second polls fetch the forming candle
and any newly closed candles. Manual refresh also rechecks the latest closed
candle. Failed or incomplete pages preserve the last complete cache. Requests
share in-flight work across instances and retain the 30-second failure cooldown.
There is no idle collector or bot write.

Only the 1,024-slot view returns a `chartHistoryRevision` for its closed series.
A request with the matching `X-Dashboard-Chart-Revision` returns
`chartHistoryUnchanged=true` and omits `candles`, `models`, and `chartModels`.
It still returns forming data, trade annotations and freshness metadata. The app
restores the closed series from the matching instance and revision before
validating the complete snapshot. A rollover, correction, or missing revision
sends the full history.

`models` retains the exact 96 captured closed MACD points.
`chartModels` supplies one MACD point per closed BTC candle for each model.
`formingModels` supplies one
provisional point per model at the partial candle's timestamp. `chartMacdStatus`
is `ok`, `stale`, `loading` or `failed`. The full-screen chart joins every pane
by candle time. A missing live MACD leaves a gap instead of a fabricated value.
Cards and full-screen charts prefer the newest series. A newer captured series,
or a current capture paired with stale extended history, takes precedence over
retained extended points. This can temporarily show only the captured 96 MACD
points while the full price history remains available; invalid long-history reconstruction
must not freeze the latest bot values or be relabelled as fresh.

The backend recovers EMA states and effective sampled closes from consecutive
captured MACD values. Finalized exchange closes can differ from the bot's minute
samples. A strict majority of recovered closes must match public spot prices
within 0.0001; their median offset anchors the EMA price level. All three models
must recover the same input closes within 0.0001, and consecutive signal values
must obey the signal EMA within 0.00001. Failure withholds the derived series.
Captured overlap is preserved exactly. Older history uses inverse EMA steps with
public spot closes; new closes and the provisional sample use forward steps.
One closed bar can bridge the bot's evaluation delay; older seeds are rejected.
Ticks restart from the closed seed without compounding EMA steps. This derived
display history and provisional preview never change bot signals or execution.

If the captured series cannot be reconstructed, the dashboard calculates all
three MACD series from the displayed spot candle closes after a validated public
warm-up. The shared warm-up starts on demand and may take several requests on a
cold start. While it loads, the latest captured points are still available.
Once warm, this fallback provides one MACD point per price candle and projects
the forming point from the last closed EMA states. The original 96 captured
points remain in `models`. The independent full-length series is marked
`chartMacdSource=binance_spot_closed` and shown as **Spot close MACD**. Valid bot
reconstruction still takes priority.

Partial data expires after 15 seconds or immediately at a candle rollover,
refresh failure, cached-only view or background return without a fresh sample.
Its time slot remains empty when hidden, keeping the horizontal window stable;
no OHLC, MACD or entry arrow is invented for that slot.
The private per-connection disk cache is bounded to 1 MiB for the extended series.
The partial sample is excluded, so it never becomes a saved final
candle. Closed price/MACD histories remain independently available through partial
refreshes; missing matching timestamps leave gaps. Trade markers can appear on
the live entry candle as soon as its fresh price data is available.

### Entry and stop-loss overlays

The authenticated chart view also adds `tradeAnnotations`, `annotationStatus`
(`ok`, `partial` or `unavailable`) and `annotationSampledAt`. Each annotation
allowlists an opaque `id`, `modelId`, `wallet` (empty for a single wallet, or
`A`/`B`), `side`, `enteredAt`, `entryPrice`, `stopPrice` and `stopState`.
The MACD-only view does not read these records. No paths, credentials, order IDs
or raw state documents are returned.

Only currently open, recorded filled trades qualify, including filled trades
awaiting protection. Unknown entry times, approval requests, skipped trades and
closed trades do not create arrows. Known-time manual entries qualify. Saved
execution price takes precedence over the position's saved entry price. The
backend cross-checks closed history to suppress a closing trade whose state
file has not yet been cleared. Unreadable accounts are omitted with partial
status; values are never inferred from file modification time or signal time.

Mint upward arrows mark long entries; rose downward arrows mark short entries.
The recorded entry time selects its 15-minute candle. A dashed rose stop ray
starts at that candle's centre and extends right to the price axis. The current
saved stop moves without moving the entry anchor; profit-protecting stops are
valid. `stopState` is `confirmed`, `saved`, `pending` or `unavailable`; pending
protection is identified in the status row and inspection details; missing stops produce no invented line.
These are saved bot records, not independent exchange-order verification.

Wallets retain separate entry prices and stops. Same-candle arrows of the same
direction within one model can share a label; selecting that candle reveals
individual fills. The main BTC chart prefixes labels with model IDs and stacks
separate same-candle model arrows without moving their time anchors.
Stop labels appear only on the right price axis as red numeric prices without
model, wallet or SL prefixes. Each model shows the arithmetic mean of its saved
A/B stop prices; a single wallet shows its actual stop. An incomplete model stop
pair has no averaged label. Equal numeric labels share one axis mark. The actual
wallet stop rays retain their exact prices and entry anchors. Nearby axis labels
are spaced with leaders, and off-screen levels stay hidden until the price axis
is moved; no label is drawn over the candles or stop rays.
An entry before the visible window has a clipped continuation ray, without a
false entry arrow at the left edge. The live view can mark a forming entry candle;
legacy closed-only views wait for that candle to close.

Annotations are not persisted or restored with the phone's candle/MACD cache.
Cached-only views and samples older than 90 seconds hide them. A failed refresh
retains the accepted online annotations until their original 90-second expiry,
labelled as saved markers; it never renews their timestamp.
Every response replaces annotations independently of the price/indicator series,
so closing a trade or losing its source cannot retain an old active stop line.
For online charts, the phone advances the response's server clock from receipt.
This keeps freshness checks for forming candles and trade overlays consistent
even when the device clock is slightly behind.

## Live BTC and open returns

Real snapshots add optional `btcTicker` and `openPerformance` objects; missing
objects remain compatible with older v2 servers. Edge snapshots return both as
null. V1 responses retain their existing shape and calculations.

`btcTicker` contains `symbol=BTCUSDT`, `price`, `change24hPct` and `updatedAt`.
Price is the last Binance USD-M Futures trade price; the percentage is its
rolling 24-hour change, from the public
[`btcusdt@ticker` stream](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/ws-streams/market#individual-symbol-ticker-streams).
V2 real viewers subscribe even when their configured trades use another symbol.
The ticker shares the existing viewer-only socket, is independently validated
and expires after 15 seconds; no active viewer means no exposed ticker. A shared,
bounded [public REST startup sample](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data#ticker24hr-price-change-statistics)
provides price/change while the socket connects. It runs on viewer acquisition,
shares in-flight requests, reuses fresh samples and has a ten-second failure
cooldown; there is no recurring REST polling. It never seeds mark prices.
V2 stamps real snapshots after reading their prices, so a ticker received during
CSV processing is not discarded merely for arriving after request start.
The phone retains the newest validated ticker through empty snapshots and caches
public price/change/timestamp for up to one day, writing at most every 15 seconds.
Cached/offline quotes show Last price until the connection and 15-second freshness
checks pass; this cache never changes portfolio or Analytics snapshots.
Mark prices still calculate open P&L; account refreshes follow the demand rules below.

`openPerformance` has four nullable numeric fields: `investedUsd`,
`entryEquityUsd`, `investedReturnPct`, and `entryEquityReturnPct`.
Optional `usesIdleBalances` and `idleBalanceSampledAt` identify a mixed capital
basis and the oldest included idle sample; old servers omit these fields.
`investedBasis="entry_margin"` identifies the corrected margin contract. Invested
USD sums each active wallet's entry-margin basis before merging A/B positions.
A positive saved `entry_margin_usd` takes precedence. Otherwise the existing
read-only Hyperliquid account request supplies `abs(szi) * entryPx / leverage.value`.
This matches HL's entry-notional ROE denominator and works at zero P&L, where
dividing `unrealizedPnl / returnOnEquity` would be undefined. The venue leverage
must be a valid cross/isolated integer setting. It is distinct from the bot's
saved effective account-exposure leverage. Current `marginUsed` is not substituted:
it can change with mark price and isolated collateral/P&L. Existing trades can
therefore display returns without bot changes. This live entry basis follows the
current exchange leverage; it does not claim to recover a historical leverage
setting after a manual change. No bot state is written.

The exchange sample must start after entry and match symbol, side, size and entry
price. Opposing positions add margin separately; a missing/invalid/mismatched leg
makes the denominator unavailable. Addresses and per-wallet position samples stay
server-private. The combined percentage remains combined marked P&L / summed margin.
The marker is optional for API compatibility and has no other accepted value.
Home's **On capital used** figure matches Telegram trade stats. The app divides
each combined position's entry notional by its unrounded `effectiveLeverage`,
which is already based on the sum of the underlying wallets' capital. It adds
the results across active positions, including opposing directions. If any
position lacks its effective leverage, the app leaves the total and return
unavailable. The API's exchange-margin fields remain available to older clients.

Updated real-money dashboard HTTP/WebSocket requests opt in with
`X-Dashboard-Capital: all_models`. The denominator includes every configured
model/wallet: open legs use positive saved `entry_capital` with known entry
times; flat legs use successful current perpetual equity from the existing
shared demand-only balance request. Selected-model filters affect only the
numerator. Current equity never replaces missing capital on an open trade.

The response marks this basis with `entryEquityBasis="all_model_capital"`.
The updated app shows it as **On all-model capital**, including mixed entry/idle
capital. `usesIdleBalances` and `idleBalanceSampledAt` retain honest metadata;
a flat sample must have started at or after its saved flat state was written.
Missing active capital or an unavailable/invalid idle sample makes the whole
denominator unknown, never a smaller partial denominator. Zero idle equity is valid.
When a flat leg enters, its saved entry capital immediately replaces its idle
cash, even if the account-request cache predates entry. A/B legs transition
independently; once all models are open the denominator is solely their summed
entry snapshots. No cash is double-counted or carried forward from a flat leg.

The opt-in and response marker preserve existing APKs: requests without the
header retain their active-only entry-capital basis and no new marker. Updated
clients still hide unverified older mixed data as historical entry capital.
The separate legacy chart estimator and shared Main Edge mark retain their own
capital calculations. Margin/balance availability and the ten-second shared
account-query cache are unchanged; no background collector or bot write is added.
The app shows the displayed snapshot's update time once beside Read-only portfolio;
sample timestamps remain in the API, independently of live prices.

Each return is combined open P&L divided by its complete positive denominator,
times 100. Missing P&L or a zero/unavailable denominator produces a null return.
Home requests all models. Its [Prism overview](../README.md#app-behavior) combines
BTC, instance balance equity and open P&L without changing these data sources.
The headline values share a fitted size; the BTC 24-hour change and open returns
use half that size. The overview ends after the two percentage labels. Active
positions and balance details follow. Analytics retains its blue P&L gradient
and metric cards stretch to a common height per row. Analytics and Trades place
their heading above the period bar, with source/model selectors side by side;
Trades has no search bar.

## Closed-trade pairing and accounting

Within an instance, a Wallet A row pairs with Wallet B only if model, symbol,
direction and source match, both opening times are known, and the absolute
opening and closing differences are each at most 60,000 milliseconds. Each row
must have exactly one candidate in the original set. Ambiguous matches remain
separate, without greedy matching or pairing after removing other candidates.
Backtest and live rows never pair with each other. Explicit account `wallet`
mapping wins; legacy configs can derive wallet from their unique edge model
suffix (`-B`), or exact `a`/`b` IDs. Unknown wallet mappings remain unpaired.

Paired opening time is the earliest, closing time the latest. Period filtering
happens after pairing, including v2 monthly results. Paired net P&L and fees are
summed once; `pnl_usd` already includes fees. The pair counts as one closed trade,
and wins only if combined net P&L is positive. Curves and monthly dollar P&L use
these same rows. Paired entry/exit prices are the arithmetic mean because legacy
closed CSVs provide no size for weighting; they do not imply a known combined
fill price. Recorded historical combined equity, funding and percentage analytics remain
unavailable. V1 retains its original separate-row calculations.

## Edge Monitor equity and chart inspection

The optional v2 `normalizedEquity` object contains `baseEquity=10000`,
`legacyCapitalEstimate`, optional `drawdown` with `usd` and `pct`, and `points` with UTC-millisecond `timestamp` and
`equity`. This is the Edge Monitor's **$10k reference equity** calculation,
not recorded account balance history. It is available for either source and
any model selection when the Edge history has sufficient capital metadata.
All three instances use **Main's Telegram Edge chart**, including Main's combined
wallet history. This is the same derived equity/drawdown series for each key;
Home balances, positions, raw trades and ordinary statistics retain their own
instance scope. If Main's history is unavailable, no other instance is substituted.
Both Real money and Backtest port the updated `edge_engine.py`'s `load_edge_history`
and `_prepare_equity_curve` pipeline. The loader reads Main's configured
`edge_trades_combined.csv` and its adjacent reviewed historical artifact.
It decodes only `_EMBEDDED_OFFLINE_B85` and `_EMBEDDED_OFFLINE_SHA256` literal
assignments from `edge_engine.py`, verifies the decompressed checksum, and never
imports or executes that module. The private dataset is never packaged in public
source or APK assets. Embedded history takes precedence over a stale adjacent
offline CSV; legacy engines without those constants use their adjacent
`edge_history_offline.csv`. No artifact means Edge's seed/live fallback; an
existing malformed artifact makes analytics unavailable.

Before merging or removing overlaps, capture **each simulation source's own
pre-close capital** on its complete history after exact wallet-leg collapse.
This preserves fractional returns when the reviewed history and seed use different
dollar scales. Merge precedence is reviewed history, seed, then live for an
identical model/entry/exit. Logged rows through the reviewed history's final exit
are excluded even if fill times differ. Collapse exact model/entry/exit wallet
legs, then rebuild merged cumulative capital by compounding returns, never by
adding independently scaled source dollars. Period/model filters follow this
preparation. The selected statistics source does not change the chart source.
`historySource="edge_csv"` and `walletScope="all"` identify the shared curve.

Backtest fractional returns use the preserved source pre-close capital, matching
`_edge_source_capital` in the updated engine. Standalone legacy histories use
successive backtest capital. Live returns retain recorded post-close
`combined_equity` minus the trade's P&L. When absent, Edge's legacy fallback is
position quote size divided by leverage and model weight (M1 40%, M2 20%, M3 40%).
No wallet split or replacement denominator is applied. YTD filters the complete
prepared history at January 1 UTC and compounds the included fractional returns.
The curve compounds these fractional returns on $10,000. The reference is
`edge_engine.py`: `_unified_return_series` and
`_equity_and_drawdown_from_returns`. Analytics opens on Equity and displays
percentage growth `(equity / baseEquity - 1) * 100`, starting at 0%. Convert
only after compounding closed returns and applying any captured open mark;
a +10% trade followed by -10% produces -1%. The wire values remain on the
$10k scale. If capital is unavailable, the labelled Cumulative fallback remains
available and never invents percentage returns. Legacy Edge CSV capital aliases
`final_capital`/`pos_size` map to `cum_capital`/`pos_size_quote`. Legacy
estimates are labelled. Missing required capital leaves the curve unavailable;
it does not create a zero return. YTD begins at January 1 UTC on the $10k base.
This reference curve does not populate cash-flow-adjusted return, Sharpe or
recorded percentage drawdown metrics.

Cumulative P&L and reference equity show a closed-trade line and a separate
captured point including active P&L. Raw P&L adds captured saved-position P&L
from Binance marks once. Reference equity applies Main's current open return to the last closed equity
point, exactly as `prepare_ytd_mark_to_market_curve`. The shared `openEstimate`
contains `returnPct` and `sampledAt`. It uses Main's fresh Hyperliquid account
samples: selected-model open P&L divided by **total equity minus all open P&L**
across Main's accounts. All-model selection matches Telegram's
`_fetch_current_unrealized_fraction`. Every account must be complete, positive
in equity, and sampled within 15 seconds; no entry-capital or other-instance
fallback changes this denominator. Foreground dashboard demand shares Main's
existing 10-second account cache, including when Vinay or Madhu requests the
chart. There is no background collection. Only derived percentages and chart
points are shared; Main's raw account samples are not returned to other keys.
The dotted extension remains linked across equity and drawdown, never inserted
as a closed trade. Backtest has no open point. No bot import or environment
access is used.
Marks already stale at capture or missing capital make that open point unavailable;
historical open P&L is not invented. Backtest never receives real positions.
Recorded equity remains a separate view available only for actual samples.
Daily/monthly bars group closed P&L in UTC. Tap, drag or use previous/next controls
to inspect points; axis ranges include both the closed curve and captured point.
The last closed point retains its actual close timestamp. A dashed estimate
connects it to the captured point at the snapshot timestamp across the elapsed
time axis; no synthetic close is appended at now and no open-P&L history is inferred.

Both equity views place a red, filled drawdown pane directly below equity,
with zero at the top and negative percentages below. It uses the same samples,
timestamps, source, period and selected models: `(equity / runningPeak - 1) * 100`.
Calculate from equity levels before converting equity to displayed percentage
growth. Reference equity includes its untouched base in the peak; recorded equity
uses its first recorded sample as a positive baseline. Nonpositive baselines or negative
equity make drawdown unavailable. A zero equity value below a positive peak is
-100%. A captured open estimate remains a separate point connected by a dashed
segment on both panes.
One selection and the same horizontal geometry link tap, drag and previous/next
inspection across both panes. The full-screen button opens the same two-pane
renderer in landscape, without navigation chrome. It retains point inspection,
period/model scope and dotted estimates; closing restores the prior orientation.
This filtered chart remains independent of the lifetime Edge drawdown cards.

`normalizedEquity.drawdown` keeps its legacy contract for older clients: the
largest percentage drop below the running peak and the independent largest
reference-dollar drop, calculated before timestamp coalescing. They may occur at
different troughs. The untouched start belongs to the peak; source, period and
model filters still apply. Missing capital or incomplete history leaves it null.
Current cards use [lifetime Edge drawdowns](#lifetime-edge-drawdown-cards)
instead. Neither metric uses original instance equity or current balances as a denominator.

Analytics fetches one HTTP snapshot on tab entry and holds it until a filter
change, manual refresh, instance switch or foreground resume. Stream packets
do not fetch or replace its snapshot, including Real money / All models / All.
The badge says Snapshot and the chart legend says Open at snapshot. Capture-time
freshness uses the server's timestamps, so the phone clock and later UI ticks
cannot drop the captured open point or repeatedly rescale the chart. A mark
arriving within one second after `generatedAt` is accepted as the bounded server
capture race; larger future timestamps remain unavailable. This is a historical
estimate at the displayed timestamp, not a continuously live balance. Home
continues following the real stream; Trades continues refreshing its selected
history on stream updates. Neither navigation policy adds balance requests.

### Lifetime Edge drawdown cards

The optional v2 `edgeDrawdowns` object supplies Current drawdown and Max drawdown:
`period="All"`, `source="edge"`, `walletScope="A"|"all"`, `closedTrades`,
`legacyCapitalEstimate`, and `current` / `maximum` objects containing `pct` and
nullable `usd`. Both cards always use Main's complete reviewed-plus-seed/live
Edge history, including closes older than a year, independently of the visible
statistics source/timeframe. Selected models still apply. All instance keys
receive the same Main closed drawdowns. No regular trade CSV, open position or
price estimate enters the cards. Missing/invalid/incomplete Edge capital leaves them unavailable.

Percentages reuse the Edge Monitor compounding above, including untouched starting
capital in the high-water mark. If a legacy live Edge row lacks position/leverage,
positive recorded `entry_capital` can provide the same model-weight estimate;
`legacyCapitalEstimate` identifies this. Missing capital never becomes zero return.
Each `usd` is the logged net Edge P&L loss from the same interval as its percentage;
it includes simulated P&L when the interval contains seeded backtest rows. Maximum
is ranked by percentage and retains that interval's dollars. An equal return peak
starts a new interval; the first maximum tie is retained. Calculate before timestamp
coalescing. A net logged dollar gain during a return drawdown yields `usd=null`.
Both cards show percentage first and corresponding dollars below; the linked chart
keeps its separate open-trade estimate. Account samples are never fetched just to
calculate closed equity or drawdowns.

### Lifetime real-trade drawdown cards (legacy)

`realDrawdowns` remains a recognized legacy field for older servers. New responses
leave it null rather than mislabelling Edge results as real-only trades. New cards
use only `edgeDrawdowns`; no reference-scale or regular-trade fallback is used.

## Demand-only perpetual balances

`GET /v2/balances` accepts no query parameters. After authentication, it queries
only the configured public sub-account addresses for the key's instance using
Hyperliquid `clearinghouseState`, extracting `marginSummary.accountValue` as
[current perpetual account equity](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/perpetuals#retrieve-users-perpetuals-account-summary).
It uses no trading keys, bot imports, bot environment access or signing SDK.
Public addresses are private configuration and never appear in API responses,
logs or source. Setup and service changes are [human-run](UPDATE.md).

Main sums six configured accounts; Vinay and Madhu each sum three. HTTP calls
share one in-flight fetch per instance. Results completed less than ten seconds
ago are reused, including failures. A cancelled viewer cannot cancel a shared
fetch. Balance fetching has no independent timer. Opening/selecting/resuming an
instance or manual refresh still requests the balance cards. Real foreground
dashboard HTTP/live requests additionally send `X-Dashboard-Margin: 1`, reusing
the same fetch/cache for margin inputs. Live frames keep them fresh at most once
per ten seconds per instance, including shared viewers and failure caching.
Legacy clients without this header only reuse explicit balance samples. Chart,
Backtest and alert/background feeds never activate this refresh, even if the
header is supplied. Authentication is rechecked after the account request.

The response contains `schemaVersion=2`, `instance`, `generatedAt`, `attemptedAt`,
`sampledAt`, `status`, `equity`, and `models` (M1, M2, M3, each with `id`, `equity`,
`sampledAt`, `status`, and optional `walletAllocations`). Timestamps are UTC Unix milliseconds. `sampledAt` is the
oldest successful sample in a complete sum; it is null when that sum is unavailable.
`attemptedAt` reports the fetch attempt, including failures. Balance timestamps
are independent of Binance prices and the stream's generated time.
Optional instance-total fields `originalEquity`, `pnl` and `returnPct` use the
instance's dashboard-owned `originalEquity`, imported from its `ORIGINAL_EQUITY`
through human-run setup. P&L is complete current equity minus that positive
baseline; return is P&L divided by baseline times 100. Missing baseline or an
incomplete current balance leaves both return fields null. Home displays this
under the instance total as USDT (percentage). No original model allocations
are inferred. This equity difference includes funding and account cash flows.

Statuses are `ok`, `failed`, `unconfigured`, and model-only `not_configured`.
Failure or missing addresses make the affected model and instance total null;
complete other model sums may still be shown. A model absent from configuration
does not invalidate the instance's configured total. Never show a partial sum as
full equity. Failures expose no provider payload. On client/network failure,
the last successful sample may remain visible with an explicit stale label;
its timestamp stays in the API. Returning to the foreground marks old samples stale until
the requested balance response arrives. No background refresh is introduced.

`walletAllocations` contains only configured wallet labels A/B and `pct`: each
model's equity in that wallet divided by that wallet's total equity times 100,
matching Telegram System Health. It reuses the same balance samples; no extra
queries or private account identifiers are added. Incomplete samples, unknown
wallet mappings, or a nonpositive wallet total leave percentages null. Absent
models have an empty list. Home keeps combined model dollars and shows rounded
whole percentages beside them: `$2,005.00 (A: 40%, B: 40%)` for two-wallet instances,
or `$2,005.00 (40%)` for single-wallet instances. Null percentages show `—`;
older backends without this field retain dollar-only rows. Stale labeling covers
both amounts and percentages, and narrow screens can wrap the suffix.
