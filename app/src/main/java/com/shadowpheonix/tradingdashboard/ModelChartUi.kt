package com.shadowpheonix.tradingdashboard

import android.content.pm.ActivityInfo
import android.content.res.Configuration
import androidx.compose.ui.platform.LocalConfiguration
import androidx.activity.compose.BackHandler
import androidx.activity.compose.LocalActivity
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectDragGesturesAfterLongPress
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.gestures.detectVerticalDragGestures
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculatePan
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.foundation.layout.*
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.ArrowBack
import androidx.compose.material.icons.outlined.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.listSaver
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.clipRect
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.drawText
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.floor
import kotlin.math.exp

private val chartWindowSaver = listSaver<ChartWindow, Any>(
    save = { listOf(it.firstTime, it.count, it.following, it.automaticCount) },
    restore = { ChartWindow(it[0] as Double, it[1] as Double, it[2] as Boolean, it.getOrNull(3) as? Boolean ?: false) })
private val chartCursorSaver = listSaver<ChartCursor?, Any>(
    save = { cursor -> if (cursor == null) emptyList() else listOf(cursor.time, cursor.paneId, cursor.paneFraction) },
    restore = { ChartCursor(it[0] as Double, it[1] as String, it[2] as Float) })
private val strategyPaneIds = listOf(BTC_CHART_ID) + STRATEGY_MACD_IDS

private val chartScalesSaver = listSaver<Map<String, ChartScale>, Double>(
    save = { scales -> strategyPaneIds.flatMap { id ->
        val scale = scales[id] ?: ChartScale()
        listOf(scale.low, scale.high)
    } },
    restore = { values -> strategyPaneIds.zip(values.chunked(2).map { ChartScale(it[0], it[1]) }).toMap() })

/** Gesture handlers stay mounted as saved history is replaced by the live series. */
internal fun chartWindowChangeHandler(window: MutableState<ChartWindow>, times: State<List<Long>>,
                                      defaultCount: State<Double>): ((ChartViewport) -> ChartViewport, Boolean) -> Unit =
    { transform, keepFollowing ->
        window.value = window.value.updated(times.value, defaultCount.value, keepFollowing, transform)
    }

@Composable
internal fun ModelChartScreen(state: DashboardState, onBack: () -> Unit, onRefresh: () -> Unit) {
    val activity = LocalActivity.current
    val configuration = LocalConfiguration.current
    val wide = configuration.orientation == Configuration.ORIENTATION_LANDSCAPE
    val previousOrientation = rememberSaveable { activity?.requestedOrientation ?: ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED }
    val scope = state.active?.id.orEmpty()
    var landscape by rememberSaveable(scope) { mutableStateOf(wide) }
    var focused by rememberSaveable(scope) { mutableStateOf<String?>(null) }
    var menuOpen by remember { mutableStateOf(false) }
    fun back() { if (focused != null) focused = null else onBack() }
    BackHandler(onBack = ::back)

    val defaultCount = defaultChartCandleCount(configuration.screenWidthDp, wide)
    LaunchedEffect(activity, landscape) {
        activity?.requestedOrientation = if (landscape) ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE else ActivityInfo.SCREEN_ORIENTATION_PORTRAIT
    }
    DisposableEffect(activity) {
        val controller = activity?.window?.let { WindowCompat.getInsetsController(it, it.decorView) }
        controller?.systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        controller?.hide(WindowInsetsCompat.Type.systemBars())
        onDispose {
            controller?.show(WindowInsetsCompat.Type.systemBars())
            if (activity?.isChangingConfigurations == false) activity.requestedOrientation = previousOrientation
        }
    }

    val value = state.macd
    val chartNow = state.chartNow
    val failed = state.macdError != null
    val candles = remember(value, chartNow, state.macdCached, failed) {
        chartCandles(value, chartNow, state.macdCached, failed)
    }
    val live = formingIsFresh(value, chartNow, state.macdCached, failed)
    val models = remember(value, live) {
        STRATEGY_MACD_IDS.associateWith { chartModel(value, it, chartNow, state.macdCached, failed) }
    }
    val times = remember(value, candles, models) { chartTimes(value, candles, models.values.firstOrNull { it != null }) }
    val aligned = remember(times, models) { models.mapValues { (_, model) -> alignedMacd(times, model) } }
    val staleModels = STRATEGY_MACD_IDS.filter { failed || previewMacdIsStale(value, it, chartNow) }.toSet()
    val publicModels = STRATEGY_MACD_IDS.filter { publicChartMacd(value, it) }.toSet()
    var showOverlays by rememberSaveable(scope) { mutableStateOf(true) }
    val annotations = if (showOverlays) visibleTradeAnnotations(value, BTC_CHART_ID, chartNow, state.macdCached) else emptyList()
    val overlayMetadata = mapOf(DiagnosticField.Enabled to if (showOverlays) 1L else 0L,
        DiagnosticField.Count to value?.tradeAnnotations.orEmpty().size.toLong(),
        DiagnosticField.Visible to annotations.size.toLong(),
        DiagnosticField.Status to when (value?.annotationStatus) { "ok" -> 1L; "partial" -> 2L; else -> 0L },
        DiagnosticField.AgeMs to (value?.annotationSampledAt?.let { chartNow - it } ?: Long.MIN_VALUE),
        DiagnosticField.Cached to if (state.macdCached) 1L else 0L, DiagnosticField.Failed to if (failed) 1L else 0L)
    val colors = MaterialTheme.colorScheme
    val logScope = remember(scope) { diagnosticScope(scope).value }
    val windowState = rememberSaveable(scope, stateSaver = chartWindowSaver) { mutableStateOf(ChartWindow()) }
    var window by windowState
    val currentTimes = rememberUpdatedState(times)
    val currentDefaultCount = rememberUpdatedState(defaultCount)
    val changeWindow = remember(windowState, currentTimes, currentDefaultCount) {
        chartWindowChangeHandler(windowState, currentTimes, currentDefaultCount)
    }
    var scales by rememberSaveable(scope, stateSaver = chartScalesSaver) { mutableStateOf(emptyMap<String, ChartScale>()) }
    var cursor by rememberSaveable(scope, stateSaver = chartCursorSaver) { mutableStateOf<ChartCursor?>(null) }
    val inspecting = cursor != null
    val viewport = window.viewport(times, defaultCount)
    val paneModel = diagnosticModel(focused ?: BTC_CHART_ID)
    val alignedCount = aligned.values.sumOf { points -> points.count { it != null } }

    LaunchedEffect(scope, wide, focused) {
        AppDiagnostics.record(DiagnosticEvent.ChartOpened, mapOf(DiagnosticField.Scope to logScope, DiagnosticField.Model to paneModel,
            DiagnosticField.Landscape to if (wide) 1L else 0L))
    }
    LaunchedEffect(scope, candles.size, alignedCount, live, state.macdCached, failed, times.firstOrNull(), times.lastOrNull()) {
        AppDiagnostics.record(DiagnosticEvent.ChartData, mapOf(DiagnosticField.Scope to logScope, DiagnosticField.Candles to candles.size.toLong(),
            DiagnosticField.Macd to alignedCount.toLong(), DiagnosticField.Forming to if (live) 1L else 0L,
            DiagnosticField.Cached to if (state.macdCached) 1L else 0L, DiagnosticField.Failed to if (failed) 1L else 0L,
            DiagnosticField.FirstTimestamp to (times.firstOrNull() ?: 0L), DiagnosticField.LastTimestamp to (times.lastOrNull() ?: 0L)))
    }
    LaunchedEffect(scope, viewport, scales, inspecting) {
        AppDiagnostics.record(DiagnosticEvent.ChartViewport, mapOf(DiagnosticField.Scope to logScope, DiagnosticField.Visible to viewport.count.toLong(),
            DiagnosticField.FirstSlot to (viewport.first * 1000).toLong(),
            DiagnosticField.Following to if (window.following) 1L else 0L,
            DiagnosticField.ManualPrice to if (scales[BTC_CHART_ID]?.automatic == false) 1L else 0L,
            DiagnosticField.ManualMacd to if (STRATEGY_MACD_IDS.any { scales[it]?.automatic == false }) 1L else 0L,
            DiagnosticField.Inspecting to if (inspecting) 1L else 0L), throttle = true)
    }

    fun latest() { window = ChartWindow(); cursor = null }
    fun toggleInspection() {
        cursor = if (inspecting) null else times.firstOrNull()?.let { first ->
            val pane = StrategyChartPane(focused ?: BTC_CHART_ID, 0f, 1f)
            ChartCursor.at(viewport, first, 0.5, pane, 0.5f)
        }
    }

    val selectedIndex = times.firstOrNull()?.let { cursor?.sampleIndex(it, times.size) }
    val selectedTime = selectedIndex?.let(times::get)
    val selectedCandle = selectedIndex?.let(candles::getOrNull)
    val selectedTrades = annotations.filter { it.enteredAt / MACD_INTERVAL * MACD_INTERVAL == selectedTime }
    val status = when {
        state.macdRefreshing && !live -> "Refreshing"
        failed -> "Refresh failed"
        state.macdCached -> "Saved"
        focused != null && focused != BTC_CHART_ID -> if (staleModels.any { it == focused }) "Stale" else if (live && value?.formingModels?.isNotEmpty() == true) "Live" else "Closed"
        live -> "Live"
        candlesAreStale(value, chartNow) -> "Stale"
        else -> "Closed"
    }
    val title = focused?.takeUnless { it == BTC_CHART_ID }?.let { "${strategyLabel(it)} MACD" } ?: "BTC / USDT"
    Box(Modifier.fillMaxSize().background(colors.background).windowInsetsPadding(WindowInsets.displayCutout)) {
        Box(Modifier.fillMaxSize().padding(top = 48.dp), contentAlignment = Alignment.Center) {
            if (times.isEmpty()) {
                Text(if (state.macdRefreshing || value?.status == "loading") "Loading chart…"
                    else "Chart unavailable. Tap Refresh to retry.", color = colors.onSurfaceVariant)
            } else {
                InteractiveModelCanvas(candles, times, aligned, annotations, viewport, selectedIndex, cursor,
                    scales, focused, staleModels, publicModels, scope, logScope, overlayMetadata,
                    onWindow = changeWindow,
                    onCursor = { update -> cursor = update(cursor) },
                    onFocus = { pane -> focused = if (focused == pane) null else pane },
                    onScale = { pane, transform -> scales = scales + (pane to transform(scales[pane] ?: ChartScale())) },
                    onGestureTrace = { fields ->
                        val current = window.viewport(times, defaultCount)
                        AppDiagnostics.record(DiagnosticEvent.ChartGesture, fields + mapOf(
                            DiagnosticField.Scope to logScope, DiagnosticField.Model to paneModel,
                            DiagnosticField.FirstSlot to (current.first * 1000).toLong(), DiagnosticField.Visible to current.count.toLong(),
                            DiagnosticField.Inspecting to if (inspecting) 1L else 0L, DiagnosticField.Following to if (window.following) 1L else 0L))
                    },
                    onLatest = ::latest, modifier = Modifier.fillMaxSize().onSizeChanged {
                        AppDiagnostics.record(DiagnosticEvent.ChartLayout, mapOf(DiagnosticField.Scope to logScope,
                            DiagnosticField.Width to it.width.toLong(), DiagnosticField.Height to it.height.toLong()))
                    })
                if ((focused == null || focused == BTC_CHART_ID) && selectedCandle != null) {
                    val ohlc = listOf("O" to selectedCandle.open, "H" to selectedCandle.high,
                        "L" to selectedCandle.low, "C" to selectedCandle.close)
                        .joinToString("   ") { (label, price) -> "$label ${chartNumber(price, 2)}" }
                    Surface(Modifier.align(Alignment.TopStart).padding(start = 6.dp, end = 76.dp, top = 3.dp),
                        color = colors.surface.copy(alpha = 0.92f), shape = MaterialTheme.shapes.extraSmall) {
                        Text(ohlc, Modifier.padding(horizontal = 6.dp, vertical = 3.dp), fontSize = 9.sp, maxLines = 2)
                    }
                }
            }
        }
        Row(Modifier.align(Alignment.TopCenter).fillMaxWidth().height(48.dp),
            verticalAlignment = Alignment.CenterVertically) {
            IconButton(onClick = ::back) {
                Icon(if (focused == null) Icons.AutoMirrored.Outlined.ArrowBack else Icons.Outlined.FullscreenExit,
                    if (focused == null) "Back to Strategies" else "Show all chart panes", Modifier.size(20.dp))
            }
            Column(Modifier.weight(1f)) {
                Text(title, fontWeight = FontWeight.Bold, fontSize = 15.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                Text("15m · $status", fontSize = 10.sp, color = colors.onSurfaceVariant, maxLines = 1)
            }
            IconButton(onClick = { landscape = !wide }) {
                Icon(Icons.Outlined.ScreenRotation, if (wide) "Switch to portrait" else "Switch to landscape", Modifier.size(20.dp))
            }
            IconButton(onClick = onRefresh) { Icon(Icons.Outlined.Refresh, "Refresh chart", Modifier.size(20.dp)) }
            Box {
                IconButton(onClick = { menuOpen = true }) {
                    Icon(Icons.Outlined.MoreVert, "Chart options", Modifier.size(20.dp))
                }
                DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
                    DropdownMenuItem(text = { Text(if (showOverlays) "Hide entries and stop losses" else "Show entries and stop losses") },
                        onClick = { menuOpen = false; showOverlays = !showOverlays })
                    DropdownMenuItem(text = { Text(if (inspecting) "Hide crosshair" else "Show crosshair") },
                        enabled = times.isNotEmpty(), onClick = { menuOpen = false; toggleInspection() })
                    DropdownMenuItem(text = { Text("Follow latest candles") }, enabled = times.isNotEmpty(),
                        onClick = { menuOpen = false; latest() })
                    DropdownMenuItem(text = { Text("Reset vertical scales") }, onClick = { menuOpen = false; scales = emptyMap() })
                    DropdownMenuItem(text = { Text("Zoom in") }, enabled = viewport.count > minOf(12, times.size) && times.isNotEmpty(),
                        onClick = { menuOpen = false; changeWindow({ it.zoomControl(currentTimes.value.size, 1.35) }, true) })
                    DropdownMenuItem(text = { Text("Zoom out") }, enabled = viewport.count < minOf(MAX_VISIBLE_CHART_CANDLES, times.size),
                        onClick = { menuOpen = false; changeWindow({ it.zoomControl(currentTimes.value.size, 1 / 1.35) }, true) })
                    if (selectedTrades.isNotEmpty()) {
                        HorizontalDivider()
                        selectedTrades.forEach { trade ->
                            Text("${trade.modelId} · ${entryAnnotationLabel(trade)}\n" +
                                (trade.stopPrice?.let { stopAnnotationLabel(listOf(trade)) } ?: "SL unavailable"),
                                Modifier.padding(horizontal = 12.dp, vertical = 6.dp), fontSize = 11.sp)
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun InteractiveModelCanvas(candles: List<PriceCandle>, times: List<Long>,
    alignedModels: Map<String, List<MacdPoint?>>, annotations: List<ChartTradeAnnotation>,
    viewport: ChartViewport, selectedIndex: Int?, cursor: ChartCursor?,
    scales: Map<String, ChartScale>, focused: String?, staleModels: Set<String>, publicModels: Set<String>,
    interactionKey: String, logScope: Long, overlayMetadata: Map<DiagnosticField, Long>,
    onWindow: ((ChartViewport) -> ChartViewport, Boolean) -> Unit,
    onCursor: ((ChartCursor?) -> ChartCursor?) -> Unit,
    onFocus: (String) -> Unit, onScale: (String, (ChartScale) -> ChartScale) -> Unit,
    onGestureTrace: (Map<DiagnosticField, Long>) -> Unit, onLatest: () -> Unit, modifier: Modifier) {
    val colors = MaterialTheme.colorScheme
    val measurer = rememberTextMeasurer()
    val labelStyle = TextStyle(fontSize = 10.sp, color = colors.onSurfaceVariant)
    // Stable gutter: changing quotes, wallet labels and marker availability cannot resize the plot.
    val priceWidth = measurer.measure("888,888.88", labelStyle).size.width.toFloat()
    val density = androidx.compose.ui.platform.LocalDensity.current
    val axisWidthDp = with(density) { maxOf(64.dp, (priceWidth + 14.dp.toPx()).toDp()) }
    val axisWidth = with(density) { axisWidthDp.roundToPx() }.toFloat()
    val trailingSpace = with(density) { 56.dp.toPx() }
    val timeHeight = with(density) { 28.dp.roundToPx().toFloat() }
    BoxWithConstraints(modifier) {
    // Resolve geometry before drawing: the inset controls spacing, never clipping or data visibility.
    val plotWidth = (constraints.maxWidth.toFloat() - axisWidth).coerceAtLeast(1f)
    val contentWidth = chartContentWidth(plotWidth, trailingSpace)
    val plotViewport = viewport.forPlot(plotWidth, contentWidth)
    val panes = strategyChartPanes(constraints.maxHeight - timeHeight, focused)
    val automaticRanges = remember(panes, candles, alignedModels, plotViewport) {
        panes.associate { pane ->
            pane.id to if (pane.id == BTC_CHART_ID) chartPriceRange(candles, plotViewport)
            else chartMacdRange(alignedModels.getValue(pane.id), plotViewport)
        }
    }
    val ranges = automaticRanges.mapValues { (id, range) -> scales[id]?.range(range) ?: range }
    val priceRange = ranges[BTC_CHART_ID]
    LaunchedEffect(interactionKey, annotations, plotViewport, priceRange, overlayMetadata - DiagnosticField.AgeMs) {
        if (priceRange == null) return@LaunchedEffect
        val entries = entryChartMarkers(annotations, times).count { marker ->
            marker.index in plotViewport.visibleIndices(times.size) && candles.getOrNull(marker.index)?.let {
                (if (marker.side == "LONG") it.low else it.high) in priceRange.low..priceRange.high
            } == true
        }
        val stops = annotations.count { trade ->
            val index = entryCandleIndex(trade, times)
            index != null && trade.stopPrice?.let { it in priceRange.low..priceRange.high } == true &&
                stopLineStart(index, plotViewport, plotWidth) != null
        }
        AppDiagnostics.record(DiagnosticEvent.ChartOverlays, overlayMetadata + mapOf(
            DiagnosticField.Scope to logScope, DiagnosticField.Model to diagnosticModel(BTC_CHART_ID),
            DiagnosticField.Entries to entries.toLong(), DiagnosticField.Stops to stops.toLong()), throttle = true)
    }
    val currentViewport by rememberUpdatedState(viewport)
    val currentInspecting by rememberUpdatedState(cursor != null)
    val currentOnWindow by rememberUpdatedState(onWindow)
    val currentOnCursor by rememberUpdatedState(onCursor)
    val currentOnLatest by rememberUpdatedState(onLatest)
    val currentOnFocus by rememberUpdatedState(onFocus)
    val currentPanes by rememberUpdatedState(panes)
    val currentAutomaticRanges by rememberUpdatedState(automaticRanges)
    val currentOnScale by rememberUpdatedState(onScale)
    val paneTitles = panes.associate { pane ->
        pane.id to if (pane.id == BTC_CHART_ID) "BTC / USDT" else strategyLabel(pane.id)
    }
    val currentOnGestureTrace by rememberUpdatedState(onGestureTrace)
    val currentTotal by rememberUpdatedState(times.size)
    val currentStart by rememberUpdatedState(times.first())
    var touchedPane by remember(interactionKey, focused) { mutableStateOf(panes.first().id) }
    var pointerCount by remember(interactionKey) { mutableIntStateOf(0) }
    fun inspect(point: Offset, width: Float, delta: Offset? = null) {
        val fullWidth = width.coerceAtLeast(1f)
        val currentPlot = currentViewport.forPlot(fullWidth, chartContentWidth(fullWidth, trailingSpace))
        val start = currentStart
        val activePanes = currentPanes
        currentOnCursor { existing ->
            val moved = delta?.let { existing?.dragged(currentPlot, start, fullWidth, activePanes, it.x, it.y) }
            moved ?: ChartCursor.at(currentPlot, start, (point.x / fullWidth).toDouble(), activePanes.paneAt(point.y), point.y)
        }
    }
    val gestures = Modifier
        // Observe without consuming. Start/end records compare total physical movement
        // with the applied window; no finger coordinates or price values are logged.
        .pointerInput(interactionKey) {
            awaitEachGesture {
                awaitFirstDown(requireUnconsumed = false, pass = PointerEventPass.Initial)
                pointerCount = 1
                val started = android.os.SystemClock.uptimeMillis()
                val width = chartContentWidth(size.width.toFloat(), trailingSpace)
                var panX = 0.0; var panY = 0.0; var zoom = 1.0; var events = 0L; var pointers = 1L
                var phase = 2L // cancelled; a normal release changes this to 1
                currentOnGestureTrace(mapOf(DiagnosticField.Phase to 0L))
                try {
                    do {
                        val event = awaitPointerEvent(PointerEventPass.Initial)
                        val pan = event.calculatePan()
                        panX += pan.x / width; panY += pan.y / size.height.coerceAtLeast(1).toDouble()
                        zoom = (zoom * event.calculateZoom()).coerceIn(0.000001, 1_000_000.0)
                        events++
                        pointerCount = event.changes.count { it.pressed }
                        pointers = maxOf(pointers, pointerCount.toLong())
                    } while (event.changes.any { it.pressed })
                    phase = 1L
                } finally {
                    pointerCount = 0
                    currentOnGestureTrace(mapOf(DiagnosticField.Phase to phase,
                        DiagnosticField.PanX to (panX * 1_000_000).toLong(), DiagnosticField.PanY to (panY * 1_000_000).toLong(),
                        DiagnosticField.Zoom to (zoom * 1_000_000).toLong(), DiagnosticField.Count to events,
                        DiagnosticField.Pointers to pointers, DiagnosticField.DurationMs to (android.os.SystemClock.uptimeMillis() - started)))
                }
            }
        }
        .pointerInput(interactionKey) {
            detectTapGestures(onPress = { touchedPane = currentPanes.paneAt(it.y).id },
                onTap = { if (currentInspecting) currentOnCursor { null } else inspect(it, size.width.toFloat()) },
                onDoubleTap = { currentOnFocus(currentPanes.paneAt(it.y).id) })
        }
        .pointerInput(interactionKey) {
            detectDragGesturesAfterLongPress(onDragStart = {
                if (!currentInspecting) inspect(it, size.width.toFloat())
            }) { change, delta ->
                change.consume()
                inspect(change.position, size.width.toFloat(), delta)
            }
        }
        .pointerInput(interactionKey) {
            detectTransformGestures { centroid, pan, zoom, _ ->
                val width = chartContentWidth(size.width.toFloat(), trailingSpace)
                if (currentInspecting && pointerCount == 1) {
                    inspect(centroid + pan, size.width.toFloat(), pan)
                } else {
                    val total = currentTotal
                    val panFraction = (pan.x / width).toDouble()
                    val anchor = (centroid.x.coerceIn(0f,size.width.toFloat()) / width).toDouble()
                    currentOnWindow({ it.transform(total, zoom.toDouble(), panFraction, anchor) }, abs(pan.x) < 0.01f)
                    val pane = currentPanes.firstOrNull { it.id == touchedPane }
                    val auto = currentAutomaticRanges[touchedPane]
                    if (pane != null && auto != null && pan.y != 0f) {
                        val span = (pane.height - 20.dp.toPx()).coerceAtLeast(1f)
                        currentOnScale(pane.id) { it.fromPlotGesture(auto, zoom.toDouble(), (pan.y / span).toDouble()) }
                    }
                }
            }
        }
    Canvas(Modifier.matchParentSize().semantics {
        contentDescription = "Chart panes: ${paneTitles.values.joinToString()}. Double tap a pane to expand or restore it. " +
            "Pinch to zoom. Drag to pan or move the active crosshair. Tap to toggle it or hold to inspect. Drag a right axis to scale its pane."
        customActions = paneTitles.map { (id, title) ->
            CustomAccessibilityAction(if (focused == null) "Expand $title" else "Show all chart panes") {
                onFocus(id)
                true
            }
        }
    }) {
        val plotHeight = (size.height - timeHeight).coerceAtLeast(1f)
        val right = plotWidth
        val visibleIndices = plotViewport.visibleIndices(times.size)
        val from = visibleIndices.first
        val step = right / plotViewport.count.toFloat()
        val cursorX = cursor?.x(plotViewport, times.first(), right)?.takeIf { it in 0f..right }
        fun x(index: Int) = plotViewport.candleX(index, right)
        val shownCandles = chartVisible(candles, plotViewport)
        val stops = if (candles.isEmpty()) emptyList() else annotations.mapNotNull { trade ->
            val index = entryCandleIndex(trade, times)
            if (index != null && trade.stopPrice != null && stopLineStart(index, plotViewport, right) != null) index to trade else null
        }
        val entries = if (candles.isEmpty()) emptyList() else entryChartMarkers(annotations, times).filter { it.index in visibleIndices }
        val line = colors.outlineVariant.copy(alpha = 0.42f)
        val dashed = PathEffect.dashPathEffect(floatArrayOf(4.dp.toPx(), 4.dp.toPx()))
        fun label(text: String, left: Float, top: Float, color: Color = colors.onSurfaceVariant) {
            drawText(measurer, text, topLeft = Offset(left, top), style = labelStyle.copy(color = color))
        }
        fun drawCursorValue(pane: StrategyChartPane, range: ChartRange, top: Float, bottom: Float, decimals: Int) {
            if (cursorX == null) return
            val y = cursor?.y(pane) ?: return
            drawLine(colors.onSurfaceVariant, Offset(0f, y), Offset(right, y), pathEffect = dashed)
            val value = range.high - (range.high - range.low) * ((y - top) / (bottom - top))
            val text = measurer.measure(chartNumber(value, decimals), labelStyle.copy(color = colors.onPrimary))
            val height = minOf(pane.height, text.size.height + 6.dp.toPx())
            val badgeTop = (y - height / 2).coerceIn(pane.top, (pane.bottom - height).coerceAtLeast(pane.top))
            drawRect(colors.primary, Offset(right, badgeTop), Size(size.width - right, height))
            drawText(text, topLeft = Offset(right + 6.dp.toPx(), badgeTop + (height - text.size.height) / 2))
        }
        val firstTick = floor(plotViewport.first).toInt()
        listOf(firstTick, floor(plotViewport.first + plotViewport.count / 2).toInt(), ceil(plotViewport.first + plotViewport.count).toInt() - 1)
            .distinct().forEach { index ->
            val stamp = chartTimestamp(times, index) ?: return@forEach
            val xx = x(index).coerceIn(0f, right)
            drawLine(line, Offset(xx, 0f), Offset(xx, plotHeight))
            val text = chartTime(stamp, if (index == firstTick) "dd MMM HH:mm" else "HH:mm")
            val measured = measurer.measure(text, labelStyle)
            drawText(measured, topLeft = Offset((xx - measured.size.width / 2).coerceIn(0f,
                (right - measured.size.width).coerceAtLeast(0f)), plotHeight + 7.dp.toPx()))
        }
        drawLine(line, Offset(right, 0f), Offset(right, plotHeight))
        val inspectionIndex = selectedIndex?.takeIf { it in visibleIndices }
        if (priceRange != null) {
            val pane = panes.first()
            val priceScale = priceRange
            val padding = minOf(12.dp.toPx(), pane.height * 0.16f)
            val priceTop = pane.top + padding
            val priceBottom = pane.bottom - padding
            fun priceY(value: Double) = priceTop + (priceBottom - priceTop) * priceScale.fraction(value)
            data class PriceBadge(val text: String, val y: Float, val background: Color, val foreground: Color)
            val badges = mutableListOf<PriceBadge>()
            fun axisBadge(text: String, y: Float, background: Color, foreground: Color) {
                if (y in priceTop..priceBottom) badges.add(PriceBadge(text, y, background, foreground))
            }
            val ticks = if (priceBottom - priceTop >= 130.dp.toPx()) 4 else 2
            for (i in 0..ticks) {
                val y = priceTop + (priceBottom - priceTop) * i / ticks
                drawLine(line, Offset(0f, y), Offset(right, y))
                if (candles.isNotEmpty()) label(chartNumber(priceRange.high - (priceRange.high - priceRange.low) * i / ticks),
                    right + 6.dp.toPx(), y - 6.dp.toPx())
            }
            clipRect(0f, priceTop, right, priceBottom) {
                drawPriceCandles(shownCandles, { x(it + from) }, step, ::priceY, colors.secondary, colors.error)
            }
            if (candles.isEmpty()) label("15-minute candles unavailable", 12.dp.toPx(), (priceTop + priceBottom) / 2)
            candles.lastOrNull()?.let { latest ->
                val yy = priceY(latest.close)
                if (yy in priceTop..priceBottom) {
                    val up = latest.close >= latest.open
                    val accent = if (up) colors.secondary else colors.error
                    drawLine(accent.copy(alpha = 0.6f), Offset(0f, yy), Offset(right, yy), pathEffect = dashed)
                    axisBadge(chartNumber(latest.close), yy, accent, if (up) colors.onSecondary else colors.onError)
                }
            }
            clipRect(0f, priceTop, right, priceBottom) {
                stops.forEach { (index, trade) ->
                    val start = stopLineStart(index, plotViewport, right)!!
                    val yy = priceY(trade.stopPrice!!)
                    drawLine(colors.error, Offset(start, yy), Offset(right, yy), 1.dp.toPx(), pathEffect = dashed)
                    if (x(index) in 0f..right) drawCircle(colors.error, 2.5.dp.toPx(), Offset(start, yy))
                }
            }
            val rayModels = stops.map { it.second.modelId }.toSet()
            stopAxisPrices(annotations.filter { it.modelId in rayModels }).forEach { price ->
                axisBadge(tradePrice(price), priceY(price), colors.background, colors.error)
            }
            val occupied = mutableListOf<androidx.compose.ui.geometry.Rect>()
            clipRect(0f, priceTop, right, priceBottom) {
                entries.forEach { marker ->
                    val candle = candles.getOrNull(marker.index) ?: return@forEach
                    val long = marker.side == "LONG"
                    val xx = x(marker.index)
                    val direction = if (long) 1f else -1f
                    val tip = if (long) priceY(candle.low) + 4.dp.toPx() else priceY(candle.high) - 4.dp.toPx()
                    if (tip !in priceTop..priceBottom) return@forEach
                    val stack = entries.filter { it.index == marker.index && it.side == marker.side }
                    val rank = stack.indexOf(marker)
                    val extent = (stack.size-1) * 16.dp.toPx() + 14.dp.toPx()
                    val firstTip = if (long) minOf(tip, priceBottom-extent) else maxOf(tip, priceTop+extent)
                    val arrowTip = firstTip + direction * rank * 16.dp.toPx()
                    val base = arrowTip + direction * 9.dp.toPx()
                    val color = if (long) colors.secondary else colors.error
                    val arrow = Path().apply {
                        moveTo(xx, arrowTip); lineTo(xx - 5.dp.toPx(), base); lineTo(xx + 5.dp.toPx(), base); close()
                    }
                    drawPath(arrow, color)
                    drawLine(color, Offset(xx, base), Offset(xx, base + direction * 5.dp.toPx()), 2.dp.toPx())
                    val text = measurer.measure(entryAnnotationLabel(marker, includeModel = true), labelStyle.copy(color = color))
                    val height = text.size.height + 6.dp.toPx()
                    val width = (text.size.width + 8.dp.toPx()).coerceAtMost(right)
                    val preferredY = if (long) base + 7.dp.toPx() else base - height - 7.dp.toPx()
                    val rect = entryLabelRect(xx, preferredY, width, height, right, priceTop, priceBottom, occupied)
                    occupied.add(rect)
                    drawRect(colors.surface.copy(alpha = 0.96f), rect.topLeft, rect.size)
                    drawRect(color.copy(alpha = 0.7f), rect.topLeft, rect.size, style = Stroke(0.7.dp.toPx()))
                    drawText(text, topLeft = rect.topLeft + Offset(4.dp.toPx(), 3.dp.toPx()))
                }
            }
            val badgeHeight = measurer.measure("0", labelStyle).size.height + 6.dp.toPx()
            val centers = priceLabelCenters(badges.map { it.y }, badgeHeight, priceTop, priceBottom)
            badges.forEachIndexed { index, badge ->
                val center = centers[index]
                if (abs(center - badge.y) > 1.dp.toPx()) drawLine(badge.foreground,
                    Offset(right, badge.y), Offset(right + 3.dp.toPx(), center), 1.dp.toPx())
                drawRect(badge.background, Offset(right + 3.dp.toPx(), center - badgeHeight / 2),
                    Size(size.width - right - 3.dp.toPx(), badgeHeight))
                drawText(measurer, badge.text, topLeft = Offset(right + 6.dp.toPx(), center - badgeHeight / 2 + 3.dp.toPx()),
                    style = labelStyle.copy(color = badge.foreground))
            }
            drawCursorValue(pane, priceScale, priceTop, priceBottom, decimals = 2)
        }

        for (pane in panes.filter { it.id != BTC_CHART_ID }) {
            val aligned = alignedModels.getValue(pane.id)
            val indicatorRange = ranges.getValue(pane.id)
            val labelHeight = minOf(21.dp.toPx(), pane.height * 0.38f)
            val macdTop = pane.top + labelHeight
            val macdBottom = pane.bottom - minOf(7.dp.toPx(), pane.height * 0.10f)
            fun macdY(value: Double) = macdTop + (macdBottom - macdTop) * indicatorRange.fraction(value)
            if (pane.top > 0f) drawLine(colors.outlineVariant, Offset(0f, pane.top), Offset(size.width, pane.top))
            val sourceLabel = if (pane.id in publicModels) "Spot close MACD" else "MACD"
            val legend = "${strategyLabel(pane.id)} · $sourceLabel" + if (pane.id in staleModels) " · Stale" else ""
            clipRect(0f, pane.top, right, pane.bottom) {
                label(legend, 8.dp.toPx(), pane.top + 2.dp.toPx())
            }
            val ticks = if (macdBottom - macdTop >= 64.dp.toPx()) 2 else 1
            for (i in 0..ticks) {
                val y = macdTop + (macdBottom - macdTop) * i / ticks
                drawLine(line, Offset(0f, y), Offset(right, y))
                label(chartNumber(indicatorRange.high - (indicatorRange.high - indicatorRange.low) * i / ticks),
                    right + 6.dp.toPx(), y - 6.dp.toPx())
            }
            val zero = macdY(0.0)
            if (zero in macdTop..macdBottom) drawLine(line, Offset(0f, zero), Offset(right, zero), pathEffect = dashed)
            clipRect(0f, macdTop, right, macdBottom) {
                visibleIndices.forEach { index -> aligned[index]?.let { point ->
                    val tint = histogramBarColor(point.histogram, aligned.getOrNull(index - 1)?.histogram,
                        colors.secondary, colors.error)
                    drawLine(tint,
                        Offset(x(index), zero), Offset(x(index), macdY(point.histogram)), (step * 0.65f).coerceAtLeast(1f))
                } }
                fun curve(color: Color, value: (MacdPoint) -> Double) {
                    val path = Path(); var started = false
                    visibleIndices.forEach { index ->
                        val point = aligned[index]
                        if (point == null) started = false
                        else {
                            if (started) path.lineTo(x(index), macdY(value(point))) else path.moveTo(x(index), macdY(value(point)))
                            started = true
                        }
                    }
                    drawPath(path, color, style = Stroke(1.8.dp.toPx()))
                }
                curve(colors.primary) { it.macd }; curve(colors.secondary) { it.signal }
            }

            val point = if (cursor != null) inspectionIndex?.let(aligned::get) else aligned.lastOrNull { it != null }
            if (point != null && pane.height >= 45.dp.toPx()) {
                val badgeHeight = measurer.measure("0", labelStyle).size.height + 4.dp.toPx()
                val values = listOf(point.macd to colors.primary, point.signal to colors.secondary,
                    point.histogram to if (point.histogram >= 0) colors.secondary else colors.error)
                    .filter { (number, _) -> macdY(number) in macdTop..macdBottom }
                val positions = priceLabelCenters(values.map { macdY(it.first) }, badgeHeight, macdTop, pane.bottom)
                values.forEachIndexed { index, (number, color) ->
                    val center = positions[index]
                    drawRect(colors.surface, Offset(right + 2.dp.toPx(), center - badgeHeight / 2),
                        Size((size.width - right - 2.dp.toPx()).coerceAtLeast(0f), badgeHeight))
                    label(chartNumber(number, 1), right + 6.dp.toPx(), center - badgeHeight / 2 + 2.dp.toPx(), color)
                }
            }
            if (!visibleIndices.isEmpty() && visibleIndices.none { aligned[it] != null }) {
                clipRect(0f, macdTop, right, pane.bottom) {
                    label("No MACD for these candles", 8.dp.toPx(), macdTop)
                }
            }
            drawCursorValue(pane, indicatorRange, macdTop, macdBottom, decimals = 1)
        }

        if (cursor != null && cursorX != null) {
            drawLine(colors.onSurfaceVariant, Offset(cursorX, 0f), Offset(cursorX, plotHeight), pathEffect = dashed)
            val text = measurer.measure(chartTime(cursor.time.toLong(), "dd MMM HH:mm"), labelStyle.copy(color = colors.onPrimary))
            val width = text.size.width + 10.dp.toPx()
            val left = (cursorX - width / 2).coerceIn(0f, (right - width).coerceAtLeast(0f))
            drawRect(colors.primary, Offset(left, plotHeight + 3.dp.toPx()), Size(width, 23.dp.toPx()))
            drawText(text, topLeft = Offset(left + 5.dp.toPx(), plotHeight + 7.dp.toPx()))
        }
    }
    // Separate hit regions keep axis drags out of candle panning and crosshair detectors.
    Row(Modifier.matchParentSize()) {
        Column(Modifier.weight(1f).fillMaxHeight()) {
            Box(Modifier.weight(1f).fillMaxWidth().then(gestures))
            Box(Modifier.height(28.dp).fillMaxWidth()
                .semantics { contentDescription = "Time axis. Drag horizontally to zoom; double tap to follow latest." }
                .pointerInput(interactionKey) { detectTapGestures(onDoubleTap = { currentOnLatest() }) }
                .pointerInput(interactionKey) {
                    detectHorizontalDragGestures { change, amount ->
                        change.consume()
                        val zoom = exp(amount.toDouble()/chartContentWidth(size.width.toFloat(),trailingSpace)*3)
                        val total = currentTotal
                        currentOnWindow({ it.zoomControl(total,zoom) },true)
                    }
                })
        }
        Box(Modifier.width(axisWidthDp).fillMaxHeight().padding(bottom = 28.dp)
            .semantics { contentDescription = "Pane value axes. Drag to set the scale. Double tap to restore Auto." }
            .pointerInput(interactionKey) {
                detectTapGestures(onDoubleTap = { point ->
                    val pane = currentPanes.paneAt(point.y)
                    currentOnScale(pane.id) { ChartScale() }
                })
            }
            .pointerInput(interactionKey) {
                var paneId = currentPanes.first().id
                detectVerticalDragGestures(onDragStart = { paneId = currentPanes.paneAt(it.y).id }) { change, amount ->
                    change.consume()
                    val pane = currentPanes.firstOrNull { it.id == paneId }
                    val auto = currentAutomaticRanges[paneId]
                    if (pane != null && auto != null) {
                        val zoom = exp(-amount.toDouble() / pane.height.coerceAtLeast(1f) * 3)
                        currentOnScale(pane.id) { it.transformed(auto, zoom, 0.0) }
                    }
                }
            })
    }
    }
}
