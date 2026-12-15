package com.shadowpheonix.tradingdashboard

import kotlinx.serialization.encodeToString
import org.junit.Assert.*
import org.junit.Test

class OpenPerformanceTest {
    @Test fun onlyForegroundRealDashboardRequestsRefreshVenueMargin() {
        val connection = Connection("test", "Test", "https://example.invalid", "a".repeat(32))
        assertEquals("1", dashboardRequest(connection, "All", "all").header("X-Dashboard-Margin"))
        assertEquals("1", dashboardStreamRequest(connection, "All", "all").header("X-Dashboard-Margin"))
        assertNull(dashboardRequest(connection, "All", "all", "edge").header("X-Dashboard-Margin"))
        assertNull(dashboardStreamRequest(connection, "All", "all", "edge").header("X-Dashboard-Margin"))
        assertNull(balanceRequest(connection).header("X-Dashboard-Margin"))
        assertNull(macdRequest(connection).header("X-Dashboard-Margin"))
        assertNull(alertRequest(connection, 0).header("X-Dashboard-Margin"))
    }

    private val time = 100_000L
    private fun snapshot(pnl: Double? = 60.0) = DashboardSnapshot(
        instance = "Main", generatedAt = time, live = true, period = "All",
        accounts = listOf(Account("M1", "M1"), Account("M2", "M2"), Account("M3", "M3")),
        metrics = Metrics(unrealizedPnl = pnl), dataSource = "bot_files_binance", priceUpdatedAt = time)

    private fun position(id: String, size: Double = 2.0, entry: Double = 100.0,
                         effectiveLeverage: Double? = 2.0) =
        Position(id, "M1", "BTCUSDT", "SHORT", size, entry, null, null, 6.0, effectiveLeverage = effectiveLeverage)

    @Test fun positionCapitalAndFullEntryCapitalHaveDifferentDisplayBases() {
        for (pnl in listOf(1000.0, -1000.0, 0.0)) {
            val performance = OpenPerformance(2000.0, 5000.0, pnl/2000*100, pnl/5000*100, investedBasis = "entry_margin")
            val value = snapshot(pnl).copy(openPerformance = performance,
                positions = listOf(position("M1", size = 100.0, effectiveLeverage = 4.0)))
            validateSnapshot(value, "All", "all")
            val returns = entryReturns(value)
            assertEquals(2500.0, returns[0].usd!!, 0.0)
            assertEquals(pnl/2500*100, returns[0].percentage!!, 0.0)
            assertEquals(5000.0, returns[1].usd!!, 0.0)
            assertEquals(pnl/5000*100, returns[1].percentage!!, 0.0)
            assertEquals(performance, dashboardJson.decodeFromString<DashboardSnapshot>(dashboardJson.encodeToString(value)).openPerformance)
        }
    }

    @Test fun homeMatchesCombinedWalletCapitalAtFullLeveragePrecision() {
        val value = snapshot(180.0).copy(
            positions = listOf(position("M1", size = 30.0, entry = 100.0,
                effectiveLeverage = 3000.0 / (1500.0 + 750.0))),
            openPerformance = OpenPerformance(500.0, 6000.0, 36.0, 3.0,
                investedBasis = "entry_margin", entryEquityBasis = "all_model_capital"))
        val returns = entryReturns(value)
        assertEquals("On capital used", returns[0].label)
        assertEquals(2250.0, returns[0].usd!!, 0.005)
        assertEquals(8.0, returns[0].percentage!!, 0.001)
        assertEquals(6000.0, returns[1].usd!!, 0.0)
    }

    @Test fun capitalUsedSumsOpposingPositionsAndRequiresEveryPositionsBasis() {
        val short = position("short")
        val long = position("long", size = 3.0, effectiveLeverage = 1.5).copy(side = "LONG")
        val value = snapshot().copy(positions = listOf(short, long))
        assertEquals(300.0, entryReturns(value)[0].usd!!, 0.0)
        assertEquals(20.0, entryReturns(value)[0].percentage!!, 0.0)
        val missing = entryReturns(value.copy(positions = listOf(short, long.copy(effectiveLeverage = null))))[0]
        assertNull(missing.usd)
        assertNull(missing.percentage)
    }

    @Test fun oldIncorrectInvestmentBasisAndCurrentIdleCashAreNotShownAsEntryAmounts() {
        val legacy = OpenPerformance(5000.0, 5000.0, 20.0, 20.0)
        val saved = snapshot(1000.0).copy(openPerformance = legacy)
        assertNull(entryReturns(saved)[0].percentage)
        assertNull(entryReturns(saved)[0].usd)
        assertEquals(20.0, entryReturns(saved)[1].percentage!!, 0.0)
        val idle = legacy.copy(usesIdleBalances = true, idleBalanceSampledAt = time, investedBasis = "entry_margin")
        assertNull(entryReturns(saved.copy(openPerformance = idle))[1].percentage)
        assertNull(entryReturns(saved.copy(openPerformance = idle))[1].usd)
        assertTrue(entryReturns(null).all { it.percentage == null && it.usd == null })
        // Existing Analytics snapshot compounding still receives its labelled mixed basis.
        assertEquals(20.0, idle.entryEquityReturnPct!!, 0.0)
    }

    @Test fun verifiedAllModelCapitalIsShownWithIdleCashAndRemainsShownAfterAllModelsEnter() {
        val mixed = OpenPerformance(1000.0, 9000.0, 6.0, 60.0/9000*100,
            usesIdleBalances = true, idleBalanceSampledAt = time,
            investedBasis = "entry_margin", entryEquityBasis = "all_model_capital")
        validateSnapshot(snapshot().copy(openPerformance = mixed), "All", "all")
        val allOpen = mixed.copy(entryEquityUsd = 9600.0, entryEquityReturnPct = 60.0/9600*100,
            usesIdleBalances = false, idleBalanceSampledAt = null)
        validateSnapshot(snapshot().copy(openPerformance = allOpen), "All", "all")
        for (value in listOf(mixed, allOpen)) {
            val capital = entryReturns(snapshot().copy(openPerformance = value))[1]
            assertEquals("On all-model capital", capital.label)
            assertEquals(value.entryEquityUsd, capital.usd)
            assertEquals(value.entryEquityReturnPct, capital.percentage)
            val encoded = dashboardJson.encodeToString(snapshot().copy(openPerformance = value))
            assertEquals(value, dashboardJson.decodeFromString<DashboardSnapshot>(encoded).openPerformance)
        }
        val missing = entryReturns(snapshot().copy(openPerformance = mixed.copy(
            entryEquityUsd = null, entryEquityReturnPct = null, idleBalanceSampledAt = null)))[1]
        assertNull(missing.percentage)
        assertEquals("Capital amount unavailable", missing.missingAmountLabel)
        val invalid = mixed.copy(entryEquityBasis = "current_total_equity")
        assertThrows(DashboardError::class.java) { validateSnapshot(snapshot().copy(openPerformance = invalid), "All", "all") }
    }

    @Test fun allModelCapitalDemandIsOnlyAddedToForegroundRealDashboardRequests() {
        val connection = Connection("a", "Main", DASHBOARD_URL, "synthetic-key-" + "x".repeat(32))
        assertEquals("all_models", dashboardRequest(connection, "All", "all").header("X-Dashboard-Capital"))
        assertEquals("all_models", dashboardStreamRequest(connection, "All", "all").header("X-Dashboard-Capital"))
        val other = listOf(dashboardRequest(connection, "All", "all", "edge"),
            dashboardStreamRequest(connection, "All", "all", "edge"), balanceRequest(connection),
            macdRequest(connection), liveChartRequest(connection), alertRequest(connection, 0), portfolioRequest(connection))
        other.forEach { assertNull(it.header("X-Dashboard-Capital")) }
    }

    @Test fun unknownMarginBasisIsRejected() {
        val bad = snapshot().copy(openPerformance = OpenPerformance(1000.0, 3000.0, 6.0, 2.0, investedBasis = "effective_leverage"))
        assertThrows(DashboardError::class.java) { validateSnapshot(bad, "All", "all") }
    }

    @Test fun olderV2SnapshotsLeaveNewFieldsUnavailable() {
        val original = snapshot()
        val json = dashboardJson.encodeToString(original)
        assertFalse(json.contains("btcTicker"))
        assertFalse(json.contains("openPerformance"))
        val value = dashboardJson.decodeFromString<DashboardSnapshot>(json)
        validateSnapshot(value, "All", "all")
        assertNull(value.btcTicker)
        assertNull(value.openPerformance)
    }

    @Test fun returnsAcceptPositiveNegativeAndZeroPnlOnSavedCapital() {
        listOf(60.0, -60.0, 0.0).forEach { pnl ->
            val value = snapshot(pnl).copy(openPerformance = OpenPerformance(1000.0, 3000.0,
                pnl / 1000 * 100, pnl / 3000 * 100))
            validateSnapshot(value, "All", "all")
            assertEquals(pnl / 1000 * 100, value.openPerformance!!.investedReturnPct!!, 0.0)
        }
    }

    @Test fun missingEntryEquityAndMissingMarksNeverGetAComputedReturn() {
        validateSnapshot(snapshot().copy(openPerformance = OpenPerformance(1000.0, null, 6.0, null)), "All", "all")
        validateSnapshot(snapshot(null).copy(openPerformance = OpenPerformance(1000.0, 3000.0, null, null)), "All", "all")
        validateSnapshot(snapshot(0.0).copy(openPerformance = OpenPerformance(0.0, null, null, null)), "All", "all")
        listOf(OpenPerformance(null, null, 0.0, null), OpenPerformance(1000.0, null, 60.0, null),
            OpenPerformance(-1.0, null, null, null), OpenPerformance(1000.0, 3000.0, 6.0, 3.0),
            OpenPerformance(Double.NaN, null, null, null), OpenPerformance(1000.0, null, Double.NaN, null)).forEach { bad ->
            assertThrows(DashboardError::class.java) { validateSnapshot(snapshot().copy(openPerformance = bad), "All", "all") }
        }
    }

    @Test fun tickerFreshnessHasIndependentFifteenSecondBoundary() {
        val value = snapshot().copy(btcTicker = BtcTicker("BTCUSDT", 81000.0, -2.5, time))
        validateSnapshot(value, "All", "all")
        assertTrue(isBtcFresh(value, time + 15_000))
        assertFalse(isBtcFresh(value, time + 15_001))
        assertFalse(isBtcFresh(value, time - 1))
        assertFalse(isBtcFresh(snapshot(), time))
        assertTrue(isBtcFresh(value.copy(priceUpdatedAt = null, live = false), time))
    }

    @Test fun mixedEntryAndIdleCapitalRequiresAnHonestSampleTimestamp() {
        val valid = OpenPerformance(1000.0, 1500.0, 6.0, 4.0, true, time - 1000)
        validateSnapshot(snapshot().copy(openPerformance = valid), "All", "all")
        val json = dashboardJson.encodeToString(snapshot().copy(openPerformance = valid))
        assertEquals(valid, dashboardJson.decodeFromString<DashboardSnapshot>(json).openPerformance)
        validateSnapshot(snapshot().copy(openPerformance = valid.copy(entryEquityUsd = null,
            entryEquityReturnPct = null, idleBalanceSampledAt = null)), "All", "all")
        listOf(valid.copy(idleBalanceSampledAt = null), valid.copy(idleBalanceSampledAt = time + 1),
            valid.copy(idleBalanceSampledAt = 0), valid.copy(usesIdleBalances = false)).forEach { bad ->
            assertThrows(DashboardError::class.java) { validateSnapshot(snapshot().copy(openPerformance = bad), "All", "all") }
        }
    }

    @Test fun tickerRejectsWrongSymbolInvalidPriceAndImpossibleTimestamps() {
        val valid = BtcTicker("BTCUSDT", 81000.0, -2.5, time)
        listOf(valid.copy(symbol = "ETHUSDT"), valid.copy(price = 0.0), valid.copy(price = Double.NaN),
            valid.copy(change24hPct = Double.POSITIVE_INFINITY), valid.copy(change24hPct = -100.1),
            valid.copy(updatedAt = time + 1), valid.copy(updatedAt = time - 15_001)).forEach { bad ->
            assertThrows(DashboardError::class.java) { validateSnapshot(snapshot().copy(btcTicker = bad), "All", "all") }
        }
    }

    @Test fun backtestCannotCarryLiveTickerOrEntryCapital() {
        val edge = snapshot(null).copy(historyMode = "edge", dataSource = "edge_csv", live = false, priceUpdatedAt = null)
        validateSnapshot(edge, "All", "all", "edge")
        assertThrows(DashboardError::class.java) { validateSnapshot(edge.copy(btcTicker =
            BtcTicker("BTCUSDT", 81000.0, 2.5, time)), "All", "all", "edge") }
        assertThrows(DashboardError::class.java) { validateSnapshot(edge.copy(openPerformance =
            OpenPerformance(null, null, null, null)), "All", "all", "edge") }
    }
}
