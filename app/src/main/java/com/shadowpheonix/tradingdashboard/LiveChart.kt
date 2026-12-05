package com.shadowpheonix.tradingdashboard

import kotlin.math.abs

internal const val LIVE_CHART_CANDLES = 1024
internal val LIVE_CHART_WINDOWS = listOf(LIVE_CHART_CANDLES, 512, 256)
private val historyRevisionPattern = Regex("[0-9a-f]{64}")

internal fun restoreChartHistory(value: MacdSnapshot, saved: MacdSnapshot?): MacdSnapshot {
    if (!value.chartHistoryUnchanged) return value
    require(saved != null && saved.chartHistoryRevision != null &&
        value.chartHistoryRevision == saved.chartHistoryRevision && value.instance == saved.instance &&
        value.chartWindow == saved.chartWindow && value.candles.isEmpty() &&
        value.models.isEmpty() && value.chartModels.isEmpty())
    return value.copy(candles = saved.candles, models = saved.models, chartModels = saved.chartModels,
        chartHistoryUnchanged = false)
}

internal fun validMacdPoint(p: MacdPoint) = listOf(p.macd, p.signal, p.histogram).all { it.isFinite() && abs(it) <= 1e20 } &&
    abs(p.histogram - (p.macd - p.signal)) < 0.000001

internal fun validateLiveChart(value: MacdSnapshot) {
    require(value.chartMacdSource == null || value.chartMacdSource == "binance_spot_closed" &&
        value.chartWindow > 96 && value.chartModels.isNotEmpty())
    require(value.chartWindow == 96 || value.chartWindow in LIVE_CHART_WINDOWS)
    require(!value.chartHistoryUnchanged && (value.chartHistoryRevision == null ||
        value.chartWindow == LIVE_CHART_CANDLES && value.candles.isNotEmpty() && historyRevisionPattern.matches(value.chartHistoryRevision)))
    if (value.chartWindow == 96) {
        require(value.formingCandle == null && value.chartModels.isEmpty() && value.formingModels.isEmpty() && value.chartMacdStatus == null)
        return
    }
    require(value.chartMacdStatus in setOf("ok", "stale", "loading", "failed"))
    value.formingCandle?.let { c ->
        require(value.candles.isNotEmpty() && value.candleStatus == "ok" &&
            c.timestamp == value.generatedAt / MACD_INTERVAL * MACD_INTERVAL &&
            c.timestamp == value.candles.last().timestamp + MACD_INTERVAL &&
            listOf(c.open,c.high,c.low,c.close).all { it.isFinite() && it > 0 && it <= 1e20 } &&
            c.low <= minOf(c.open,c.close) && c.high >= maxOf(c.open,c.close) &&
            value.candleSampledAt?.let { value.generatedAt-it in 0L..15_000L } == true)
    }
    if (value.candleStatus == "ok") require(value.formingCandle != null)
    if (value.chartModels.isEmpty()) {
        require(value.chartMacdStatus in setOf("loading", "failed") && value.formingModels.isEmpty())
        return
    }
    require(value.chartMacdStatus in setOf("ok", "stale") && value.chartModels.map { it.id } == listOf("M1","M2","M3"))
    value.chartModels.forEachIndexed { i,m ->
        val fast = (i+2)*150
        require(m.fastPeriod == fast && m.slowPeriod == fast*3 && m.signalPeriod == fast &&
            m.points.size == value.chartWindow - 1 && m.points.all(::validMacdPoint))
        m.points.forEachIndexed { index,p -> require(p.timestamp > 0 && p.timestamp % MACD_INTERVAL == 0L &&
            p.timestamp+MACD_INTERVAL <= value.generatedAt &&
            (index == 0 || p.timestamp-m.points[index-1].timestamp == MACD_INTERVAL)) }
        require(m.points.map { it.timestamp } == value.chartModels.first().points.map { it.timestamp })
        if (value.chartMacdStatus == "ok") require(m.points.map { it.timestamp } == value.candles.map { it.timestamp })
    }
    if (value.formingModels.isNotEmpty()) {
        require(value.formingCandle != null && value.chartMacdStatus == "ok" && value.formingModels.size == 3)
        value.formingModels.forEachIndexed { i,m ->
            val closed = value.chartModels[i]
            require(m.copy(points=closed.points) == closed && m.points.size == 1 &&
                m.points.single().timestamp == value.formingCandle.timestamp && validMacdPoint(m.points.single()))
        }
    }
}

internal fun formingIsFresh(value: MacdSnapshot?, now: Long, cached: Boolean = false, failed: Boolean = false): Boolean =
    value != null && !cached && !failed && value.candleStatus == "ok" && value.formingCandle != null &&
        value.formingCandle.timestamp == now / MACD_INTERVAL * MACD_INTERVAL &&
        value.candleSampledAt?.let { now-it in 0L..15_000L } == true

internal fun chartCandles(value: MacdSnapshot?, now: Long, cached: Boolean = false, failed: Boolean = false): List<PriceCandle> =
    value?.candles.orEmpty() + if (formingIsFresh(value,now,cached,failed)) listOf(value!!.formingCandle!!) else emptyList()

internal fun chartModel(value: MacdSnapshot?, id: String, now: Long, cached: Boolean = false, failed: Boolean = false): MacdModel? {
    val snapshot = value ?: return null
    val closed = previewMacdModel(snapshot, id) ?: return null
    val live = if (formingIsFresh(snapshot,now,cached,failed) && snapshot.chartMacdStatus == "ok")
        snapshot.formingModels.find { it.id == id }?.points.orEmpty() else emptyList()
    return closed.copy(points=closed.points+live)
}

/** Choose the newest closed series; retained long history never covers fresher bot values. */
internal fun previewMacdModel(value: MacdSnapshot?, id: String): MacdModel? {
    val snapshot = value ?: return null
    val extended = snapshot.chartModels.find { it.id == id }
    val captured = snapshot.models.find { it.id == id }
    if (extended == null) return captured
    if (captured == null) return extended
    val capturedTime = captured.points.lastOrNull()?.timestamp ?: 0L
    val extendedTime = extended.points.lastOrNull()?.timestamp ?: 0L
    // Retained long history must never cover a newer authoritative bot capture.
    return if (capturedTime > extendedTime || capturedTime == extendedTime &&
        snapshot.status == "ok" && snapshot.chartMacdStatus != "ok" &&
        snapshot.chartMacdSource == null) captured else extended
}

internal fun publicChartMacd(value: MacdSnapshot?, id: String): Boolean {
    val snapshot = value ?: return false
    if (snapshot.chartMacdSource != "binance_spot_closed") return false
    val selected = previewMacdModel(snapshot, id)
    return snapshot.chartModels.any { it === selected }
}

internal fun previewMacdIsStale(value: MacdSnapshot?, id: String, now: Long): Boolean {
    val snapshot = value ?: return true
    val selected = previewMacdModel(snapshot, id) ?: return true
    val status = if (snapshot.chartModels.any { it === selected }) snapshot.chartMacdStatus else snapshot.status
    return status != "ok" || selected.points.lastOrNull()?.timestamp !=
        now / MACD_INTERVAL * MACD_INTERVAL - MACD_INTERVAL
}

/** Keep an empty forming slot when its sample is hidden; never invent OHLC or MACD. */
internal fun chartTimes(value: MacdSnapshot?, candles: List<PriceCandle>, model: MacdModel?): List<Long> =
    if (value != null && value.chartWindow > 96 && value.candles.isNotEmpty())
        value.candles.map { it.timestamp } + (value.candles.last().timestamp+MACD_INTERVAL)
    else candles.map { it.timestamp }.ifEmpty { model?.points?.map { it.timestamp }.orEmpty() }

internal fun MacdSnapshot.withoutLivePreview() = copy(formingCandle=null, formingModels=emptyList(),
    candleStatus=if (chartWindow > 96 && candleStatus == "ok") "stale" else candleStatus,
    chartMacdStatus=if (chartMacdStatus == "ok") "stale" else chartMacdStatus)
