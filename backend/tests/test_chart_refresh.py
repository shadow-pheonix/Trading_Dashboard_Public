import asyncio
import copy
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from dashboard_backend.candles import CandleSeries, LiveCandleSeries
from dashboard_backend.indicators import Indicators, INTERVAL, MarketRateLimited
from test_live_charts import NOW, rows
from test_candles import rows as closed_rows


class ChartRefreshCase(unittest.IsolatedAsyncioTestCase):
    async def test_forced_cold_seed_returns_loading_without_abandoning_shared_work(self):
        import threading
        from test_indicators import row
        gate = threading.Event()
        def fetch(start, end):
            gate.wait(2)
            return [row(t, 80000) for t in range(start, min(end // INTERVAL * INTERVAL, start + 999 * INTERVAL) + 1, INTERVAL)]
        service = Indicators(lambda: NOW, fetch)
        try:
            with patch('dashboard_backend.indicators.FORCED_REFRESH_WAIT_SECONDS', 0.01):
                value = await service.get(SimpleNamespace(label='Main'), force=True)
            self.assertEqual(value['status'], 'loading')
            self.assertFalse(service.task.cancelled())
        finally:
            gate.set()
            if service.task is not None: await service.task

    async def test_explicit_refresh_replaces_fresh_cached_prices(self):
        for kind, fixture, cold_pages in ((LiveCandleSeries, rows, 2), (CandleSeries, lambda start, _: closed_rows(start), 1)):
            calls = []
            def fetch(start, end):
                calls.append(start)
                value = fixture(start, end)
                value[-1][4] = str(80050 + len(calls))
                return value
            series = kind(lambda: NOW, fetch)
            series.get(); await series.task
            first = series.sampled_at
            series.get(); self.assertEqual(len(calls), cold_pages)
            series.get(force=True); await series.task
            current = series.forming if isinstance(series, LiveCandleSeries) else series.candles[-1]
            self.assertEqual(current['close'], 80051 + cold_pages)
            self.assertEqual(len(calls), cold_pages + 1)
            self.assertEqual(series.sampled_at, first)  # Same-clock refresh still replaces values.

    async def test_force_retries_an_ordinary_failure_but_not_a_provider_throttle(self):
        for kind, fixture in ((LiveCandleSeries, rows), (CandleSeries, lambda start, _: closed_rows(start))):
            for error, retry in ((OSError(), True), (MarketRateLimited(), False)):
                calls = []; now = [NOW]
                def fetch(start, end):
                    calls.append(start)
                    if len(calls) == 1:
                        raise error
                    return fixture(start, end)
                series = kind(lambda: now[0], fetch)
                series.get(); await series.task
                first = series.task
                series.get(); self.assertIs(series.task, first)
                series.get(force=True)
                if retry:
                    self.assertIsNot(series.task, first)
                    await series.task
                    self.assertFalse(series.failed)
                else:
                    self.assertIs(series.task, first)
                    self.assertEqual(len(calls), 1)
                    now[0] += 30000
                    series.get(force=True); await series.task
                    self.assertFalse(series.failed)

    async def test_force_waits_for_new_prices_before_reading_the_bot_capture(self):
        capture = [0]
        def fetch(start, end):
            capture[0] = 1
            return rows(start, end)
        service = Indicators(lambda: NOW, candle_fetch=fetch)
        service.get = AsyncMock(side_effect=lambda *a, **kw: dict(status='loading', models=[], sampledAt=capture[0]))
        value = await service.chart(SimpleNamespace(label='Main'), live=True, force=True)
        self.assertEqual(value['sampledAt'], 1)
        self.assertEqual(len(value['candles']), 1023)
        service.get.assert_awaited_once_with(SimpleNamespace(label='Main'), force=True)

    async def test_simultaneous_forced_viewers_share_the_same_live_fetch(self):
        gate = asyncio.Event(); calls = []
        service = Indicators(lambda: NOW, candle_fetch=lambda start, end: calls.append(start) or rows(start, end))
        service.get = AsyncMock(return_value=dict(status='loading', models=[]))
        original = service.live_candles._refresh
        async def delayed(current, force):
            await gate.wait()
            await original(current, force)
        service.live_candles._refresh = delayed
        tasks = [asyncio.create_task(service.chart(SimpleNamespace(label=name), live=True, force=True))
                 for name in ('Main', 'Vinay', 'Madhu')]
        await asyncio.sleep(0); await asyncio.sleep(0)
        shared = service.live_candles.task
        tasks[0].cancel()
        with self.assertRaises(asyncio.CancelledError): await tasks[0]
        self.assertFalse(shared.cancelled())
        gate.set()
        results = await asyncio.gather(*tasks[1:])
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(len(v['candles']) == 1023 for v in results))

    async def test_force_refreshes_the_last_public_closed_input_without_reseeding(self):
        from test_indicators import row, TARGET
        calls = []
        def fetch(start, end):
            calls.append(start)
            return [row(t, 80000 + (1 if len(calls) > 25 else 0))
                    for t in range(start, min(end // INTERVAL * INTERVAL, start + 999 * INTERVAL) + 1, INTERVAL)]
        service = Indicators(lambda: NOW, fetch)
        instance = SimpleNamespace(label='Main')
        await service.get(instance); await service.task
        previous = copy.deepcopy(service.models)
        await service.get(instance, force=True); await service.task
        self.assertEqual(len(calls), 26)
        self.assertEqual(calls[-1], TARGET)
        self.assertNotEqual(previous, service.models)
