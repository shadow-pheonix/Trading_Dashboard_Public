package com.shadowpheonix.tradingdashboard

import kotlinx.coroutines.*
import org.junit.Assert.*
import org.junit.Test

class MacdTest {
    private val connection = Connection("main", "Main", DASHBOARD_URL, "x".repeat(43))
    private fun snapshot(status: String = "ok"): MacdSnapshot {
        val time = 1800000000000L
        val target = time / MACD_INTERVAL * MACD_INTERVAL - MACD_INTERVAL
        return MacdSnapshot(2, "Main", time, "binance_spot_closed", "BTCUSDT", 15, status, time,
            (1..3).map { n -> MacdModel("M$n", (n + 1) * 150, (n + 1) * 450, (n + 1) * 150,
                (0..95).map { i -> MacdPoint(target - (95 - i) * MACD_INTERVAL, i.toDouble(), 20.0, i - 20.0) }) })
    }

    @Test fun enteringAndManualRefreshForceNetworkWhileRegularPollingDoesNot() = runBlocking {
        var normal = 0; var forced = 0; var busy = false
        val session = MacdSession(this, { normal++; snapshot() }, {}, { fail(it) },
            pause = { if (normal == 0) yield() else awaitCancellation() },
            forceFetch = { forced++; snapshot() }, onFetching = { busy = it })
        suspend fun drain() { repeat(12) { yield() } }
        try {
            session.select(connection, true); drain()
            assertEquals(1, forced); assertEquals(1, normal); assertFalse(busy)
            session.select(connection, true); drain(); assertEquals(1, forced)
            session.select(connection, false); session.select(connection, true); drain()
            assertEquals(2, forced)
            session.select(connection, true, refresh = true); drain(); assertEquals(3, forced)
        } finally { session.close() }
    }

    @Test fun cancelledOldRefreshCannotClearTheNewRequestsProgress() = runBlocking {
        var count = 0; var busy = false; var published = 0
        val old = CompletableDeferred<Unit>(); val next = CompletableDeferred<Unit>()
        val session = MacdSession(this, { snapshot() }, { published++ }, { fail(it) },
            pause = { awaitCancellation() }, forceFetch = {
                count++
                if (count == 1) try { awaitCancellation() } finally { withContext(NonCancellable) { old.await() } }
                else { next.await(); snapshot() }
            }, onFetching = { busy = it })
        suspend fun drain() { repeat(12) { yield() } }
        try {
            session.select(connection, true); drain(); assertTrue(busy)
            session.select(connection, true, refresh = true); drain(); assertTrue(busy)
            old.complete(Unit); drain(); assertTrue(busy)
            next.complete(Unit); drain(); assertFalse(busy); assertEquals(1, published)
        } finally { old.complete(Unit); next.complete(Unit); session.close() }
    }

    @Test fun forceHeadersStayOnChartRequestsAndKeepEveryLegacyFallback() {
        val requests = listOf(liveChartRequest(connection, force = true), liveChartRequest(connection, 256, force = true),
            chartRequest(connection, force = true), macdRequest(connection, force = true))
        requests.forEach {
            assertEquals("1", it.header("X-Dashboard-Refresh"))
            assertEquals("no-cache", it.header("Cache-Control"))
            assertNull(it.header("X-Dashboard-Margin")); assertNull(it.header("X-Dashboard-Capital"))
        }
        listOf(liveChartRequest(connection), macdRequest(connection), dashboardRequest(connection, "All", "all"),
            balanceRequest(connection), alertRequest(connection, 0)).forEach { assertNull(it.header("X-Dashboard-Refresh")) }
    }
    @Test fun strictThreeModelsClosedCandlesAndStaleness() {
        val value = snapshot(); validateMacd(value)
        assertFalse(macdIsStale(value, value.generatedAt))
        assertTrue(macdIsStale(value, value.generatedAt + MACD_INTERVAL))
        assertTrue(macdIsStale(value.copy(status = "stale"), value.generatedAt))
        val first = value.models.first()
        val point = first.points.first()
        val invalid = listOf(value.copy(source = "binance_futures"), value.copy(models = value.models.reversed()),
            value.copy(models = listOf(first)), value.copy(models = value.models.map { it.copy(signalPeriod = 9) }),
            value.copy(models = value.models.map { it.copy(points = listOf(point)) }),
            value.copy(models = value.models.map { it.copy(points = it.points.map { p -> p.copy(histogram = Double.NaN) }) }),
            value.copy(models = value.models.map { it.copy(points = it.points.map { p -> p.copy(histogram = p.histogram + 1) }) }),
            value.copy(models = value.models.map { it.copy(points = it.points.map { p -> p.copy(timestamp = p.timestamp + 1) }) }),
            value.copy(models = value.models.map { it.copy(points = it.points.map { p -> p.copy(timestamp = p.timestamp + MACD_INTERVAL) }) }))
        invalid.forEach { try { validateMacd(it); fail("Invalid chart accepted") } catch (_: IllegalArgumentException) { } }
        validateMacd(value.copy(status = "loading", sampledAt = null, models = emptyList()))
    }
    @Test fun botCalculatedSourceUsesSameStrictChartAndStalenessValidation() {
        val bot = snapshot().copy(source = "bot_spot_closed")
        validateMacd(bot)
        assertFalse(macdIsStale(bot, bot.generatedAt))
        assertTrue(macdIsStale(bot, bot.generatedAt + MACD_INTERVAL))
        assertThrows(IllegalArgumentException::class.java) { validateMacd(bot.copy(source = "estimated")) }
    }
    @Test fun requestUsesExistingAuthenticatedRouteWithoutTradingOrHistoryFilters() {
        val request = macdRequest(connection)
        assertEquals("/v2/dashboard", request.url.encodedPath)
        assertEquals("view=macd", request.url.encodedQuery)
        assertEquals("Bearer ${connection.accessKey}", request.header("Authorization"))
        assertFalse(request.url.toString().contains(connection.accessKey))
    }
    @Test fun onlyStrategiesInForegroundFetchesAndNavigationCancelsPendingWork() = runBlocking {
        var fetches = 0
        val values = mutableListOf<MacdSnapshot>()
        val session = MacdSession(this, { fetches++; snapshot() }, { values.add(it) }, { fail(it) },
            pause = { awaitCancellation() })
        suspend fun drain() { repeat(12) { yield() } }
        try {
            session.select(connection, false); drain(); assertEquals(0, fetches)
            session.select(connection, true); drain(); assertEquals(1, fetches)
            session.select(connection.copy(label = "Server name"), true); drain(); assertEquals(1, fetches)
            session.select(connection, false); drain(); assertEquals(1, fetches)
            session.select(connection, true); drain(); assertEquals(2, fetches)
            session.select(connection, true, refresh = true); drain(); assertEquals(3, fetches)
            session.select(connection.copy(id = "vinay"), true); drain(); assertEquals(4, fetches)
            session.close(); drain(); assertEquals(4, values.size)
        } finally { session.close() }
    }
}
