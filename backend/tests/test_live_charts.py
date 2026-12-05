import asyncio
import copy
import math
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from dashboard_backend.candles import LiveCandleSeries
from dashboard_backend.chart_indicators import extend_chart
from dashboard_backend.indicators import (HISTORY, Indicators, INTERVAL, SPANS, LIVE_CHART_QUERY,
                                          COMPAT_LIVE_CHART_QUERY, LEGACY_LIVE_CHART_QUERY, chart_time)
import test_backend as fixtures

NOW = 1800000000000
CURRENT = NOW // INTERVAL * INTERVAL


def rows(start, end):
    return [[start+i*INTERVAL,'80000','80100','79900','80050','1',
             start+(i+1)*INTERVAL-1,'1',1,'1','1','0'] for i in range(min(1000, (end-start)//INTERVAL+1))]


def reference(corrections=None):
    # Independent full forward EMA reference, including its final partial sample.
    closes = [80000 + 300*math.sin(i/23) + i/20 for i in range(3000)]
    stamps = [CURRENT-(len(closes)-1-i)*INTERVAL for i in range(len(closes))]
    models = []
    for key, fast, slow, sig in SPANS:
        inputs = [c + (corrections or {}).get(key, {}).get(i, 0) for i, c in enumerate(closes)]
        f = s = closes[0]; signal = 0.; points = []
        for i,(stamp,close) in enumerate(zip(stamps,inputs)):
            if i:
                f += (close-f)*2/(fast+1); s += (close-s)*2/(slow+1)
            m = f-s
            if i: signal += (m-signal)*2/(sig+1)
            points.append(dict(timestamp=stamp,macd=m,signal=signal,histogram=m-signal))
        models.append(dict(id=key,fastPeriod=fast,slowPeriod=slow,signalPeriod=sig,points=points))
    candles = [dict(timestamp=t,open=c,high=c+1,low=c-1,close=c) for t,c in zip(stamps[-512:],closes[-512:])]
    value = dict(models=[dict(m,points=copy.deepcopy(m['points'][-97:-1])) for m in models],
                 candles=candles[:-1],formingCandle=candles[-1],candleStatus='ok',status='ok')
    return value,models


class LiveChartsCase(unittest.IsolatedAsyncioTestCase):
    async def test_failed_bot_reconstruction_fills_both_chart_windows_with_warmed_spot_macd(self):
        value, _ = reference()
        capture = {key: value[key] for key in ('models', 'status')}
        capture['source'] = 'bot_spot_closed'
        calls = []
        def seed(start, end):
            calls.append(start)
            return [[stamp, '80000', '80100', '79900', '80050', '1',
                     stamp + INTERVAL - 1, '1', 1, '1', '1', '0']
                    for stamp in range(start, min(start + 1000 * INTERVAL, end + 1), INTERVAL)]
        # Constant public prices cannot reproduce the nonconstant bot input.
        service = Indicators(lambda: NOW, fetch=seed, candle_fetch=rows)
        service.get = AsyncMock(side_effect=lambda *args: copy.deepcopy(capture))
        instance = SimpleNamespace(label='Main')
        cold = await service.chart(instance, live=True)
        self.assertEqual(cold['chartMacdStatus'], 'loading')
        self.assertEqual(cold['chartModels'], [])
        await service.task
        for history in (1024, 512, 256):
            chart = await service.chart(instance, live=True, history=history)
            self.assertEqual(chart['chartMacdSource'], 'binance_spot_closed')
            self.assertEqual(chart['chartMacdStatus'], 'ok')
            self.assertEqual(chart['models'], capture['models'])
            self.assertEqual(len(chart['chartModels']), 3)
            for model, partial in zip(chart['chartModels'], chart['formingModels'], strict=True):
                self.assertEqual(len(model['points']), history - 1)
                self.assertEqual([p['timestamp'] for p in model['points']], [c['timestamp'] for c in chart['candles']])
                self.assertEqual(partial['points'][0]['timestamp'], chart['formingCandle']['timestamp'])
                self.assertTrue(all(abs(p['histogram']) < 0.00001 for p in model['points'] + partial['points']))
            chart['chartModels'][0]['points'][-1]['macd'] = 123
        self.assertEqual(len(calls), (HISTORY + 999) // 1000)
        self.assertAlmostEqual((await service.chart(instance, live=True))['chartModels'][0]['points'][-1]['macd'], 0, places=8)

    async def test_all_three_windows_share_one_cache_and_keep_their_exact_sizes(self):
        calls=[]
        def fetch(start,end):
            calls.append((start,end))
            return rows(start,end)
        service=Indicators(lambda:NOW,candle_fetch=fetch)
        service.get=AsyncMock(side_effect=lambda *_: dict(status='loading',models=[]))
        full=await service.chart(SimpleNamespace(label='Main'),live=True)
        legacy=await service.chart(SimpleNamespace(label='Main'),live=True,history=256)
        compatible=await service.chart(SimpleNamespace(label='Main'),live=True,history=512)
        self.assertEqual(full['chartWindow'],1024)
        self.assertEqual(len(full['candles']),1023)
        self.assertEqual(compatible['candles'],full['candles'][-511:])
        self.assertEqual(legacy['chartWindow'],256)
        self.assertEqual(legacy['candles'],full['candles'][-255:])
        self.assertEqual(legacy['formingCandle'],full['formingCandle'])
        self.assertEqual(len(calls),2)
        full['candles'][0]['close']=1
        self.assertNotEqual(service.live_candles.get()['candles'][0]['close'],1)

    async def test_shared_window_pages_on_first_load_and_fetches_only_the_tail_afterwards(self):
        now,calls=[NOW],[]
        def fetch(start,end):calls.append((start,end));return rows(start,end)
        service=LiveCandleSeries(lambda:now[0],fetch)
        self.assertEqual(calls,[])
        service.get();task=service.task;service.get();self.assertIs(task,service.task)
        await task
        value=service.get()
        self.assertEqual(len(value['candles']),1023)
        self.assertEqual(value['formingCandle']['timestamp'],CURRENT)
        self.assertEqual(calls,[(CURRENT-1023*INTERVAL,CURRENT-23*INTERVAL-1),
                                (CURRENT-23*INTERVAL,CURRENT+INTERVAL-1)])
        value['formingCandle']['close']=1
        self.assertEqual(service.get()['formingCandle']['close'],80050)
        now[0]+=5000;await asyncio.sleep(0);self.assertEqual(len(calls),2)
        self.assertIsNone(service.get()['formingCandle']);await service.task
        self.assertEqual(calls[-1],(CURRENT,CURRENT+INTERVAL-1))
        now[0]+=INTERVAL;service.get();await service.task
        self.assertEqual(service.get()['candles'][-1]['timestamp'],CURRENT)
        self.assertEqual(calls[-1],(CURRENT,CURRENT+2*INTERVAL-1))
        service.get(force=True);await service.task
        self.assertEqual(calls[-1],(CURRENT,CURRENT+2*INTERVAL-1))

    async def test_failure_rollover_and_clock_rollback_never_finalize_partial_samples(self):
        now=[NOW];service=LiveCandleSeries(lambda:now[0],rows)
        service.get();await service.task
        closed=service.get()['candles']
        now[0]=CURRENT+INTERVAL
        service.fetch=lambda *_:[]
        self.assertIsNone(service.get()['formingCandle']);await service.task
        value=service.get();self.assertEqual(value['candles'],closed)
        self.assertEqual(value['candleStatus'],'stale');self.assertIsNone(value['formingCandle'])
        task=service.task;now[0]+=5000;service.get();self.assertIs(task,service.task)
        now[0]=NOW-1
        self.assertEqual(service.get()['candles'],[])

    async def test_slow_response_crossing_boundary_is_not_published(self):
        now=[CURRENT+INTERVAL-1]
        def fetch(start,end):now[0]+=2;return rows(start,end)
        service=LiveCandleSeries(lambda:now[0],fetch)
        service.get();await service.task
        self.assertEqual(service.get()['candles'],[])
        self.assertIsNone(service.get()['formingCandle'])

    async def test_chart_awaits_shared_live_refresh_and_cancellation_does_not_cancel_it(self):
        gate=asyncio.Event()
        service=Indicators(lambda:NOW,candle_fetch=rows)
        service.get=AsyncMock(return_value=dict(status='loading',models=[]))
        original=service.live_candles._refresh
        async def paused(current, force):await gate.wait();await original(current, force)
        service.live_candles._refresh=paused
        request=asyncio.create_task(service.chart(SimpleNamespace(label='Main'),live=True))
        await asyncio.sleep(0);await asyncio.sleep(0)
        task=service.live_candles.task;request.cancel()
        with self.assertRaises(asyncio.CancelledError):await request
        self.assertFalse(task.cancelled());gate.set();await task
        value=await service.chart(SimpleNamespace(label='Main'),live=True)
        self.assertEqual(len(value['candles']),1023)
        self.assertEqual(value['chartMacdStatus'],'loading')
        self.assertIsNotNone(value['formingCandle'])

    def test_extended_and_live_macd_match_full_forward_ema_and_preserve_captured_points(self):
        value,expected=reference();original=copy.deepcopy(value['models'])
        extend_chart(value)
        self.assertEqual(value['chartMacdStatus'],'ok')
        self.assertEqual(value['models'],original)
        for actual,truth in zip(value['chartModels'],expected):
            self.assertEqual(len(actual['points']),511)
            self.assertEqual(actual['points'][-96:],original[expected.index(truth)]['points'])
            for point,correct in zip(actual['points'],truth['points'][-512:-1]):
                for field in ('macd','signal','histogram'):self.assertAlmostEqual(point[field],correct[field],delta=0.00001)
        for actual,truth in zip(value['formingModels'],expected):
            for field in ('macd','signal','histogram'):self.assertAlmostEqual(actual['points'][0][field],truth['points'][-1][field],delta=0.00001)
        # Repeated live-price updates must start from the same closed seed, not compound a new EMA step per tick.
        repeated=copy.deepcopy(value);extend_chart(repeated)
        self.assertEqual(repeated['formingModels'],value['formingModels'])
        changed=copy.deepcopy(value);changed['formingCandle']['close']+=100;extend_chart(changed)
        for first,updated,(_,fast,slow,sig) in zip(value['formingModels'],changed['formingModels'],SPANS):
            delta=(2/(fast+1)-2/(slow+1))*100
            self.assertAlmostEqual(updated['points'][0]['macd']-first['points'][0]['macd'],delta,delta=0.00001)
            self.assertAlmostEqual(updated['points'][0]['signal']-first['points'][0]['signal'],delta*2/(sig+1),delta=0.00001)

    def test_bot_evaluation_delay_bridges_one_closed_bar_and_rejects_mismatched_sources(self):
        value,truth=reference()
        value['models']=[dict(m,points=copy.deepcopy(m['points'][-98:-2])) for m in truth]
        extend_chart(value);self.assertEqual(value['chartMacdStatus'],'ok')
        for m,t in zip(value['chartModels'],truth):self.assertAlmostEqual(m['points'][-1]['macd'],t['points'][-2]['macd'],delta=0.00001)
        value,_=reference()
        for i,candle in enumerate(value['candles'][-96:]):
            candle['close']+=100+i  # No independently matching price consensus remains.
        extend_chart(value);self.assertEqual(value['chartMacdStatus'],'failed')
        self.assertEqual(value['chartModels'],[]);self.assertEqual(value['formingModels'],[])
        value,_=reference();value['models'][0]['points'][-1]['timestamp']-=2*INTERVAL
        extend_chart(value);self.assertEqual(value['chartMacdStatus'],'failed')

    def test_finalized_close_corrections_do_not_erase_bot_anchored_history(self):
        # Bot minute samples can differ from later finalized exchange klines.
        # Include the newest captured close: its public value cannot be the sole anchor.
        corrections={key:{2912:14.01,2942:9.68,2998:0.25} for key,*_ in SPANS}
        value,truth=reference(corrections)
        original=copy.deepcopy(value['models'])
        extend_chart(value)
        self.assertEqual(value['chartMacdStatus'],'ok')
        self.assertEqual(value['models'],original)
        for model,partial,expected in zip(value['chartModels'],value['formingModels'],truth):
            self.assertEqual(len(model['points']),511)
            self.assertEqual(len(partial['points']),1)
            self.assertEqual(model['points'][-96:],original[truth.index(expected)]['points'])
            for point,correct in zip(model['points']+partial['points'],expected['points'][-512:]):
                for field in ('macd','signal','histogram'):
                    self.assertAlmostEqual(point[field],correct[field],delta=0.00001)

    def test_price_consensus_requires_a_strict_majority_of_captured_deltas(self):
        for count,expected in ((47,'ok'),(48,'failed')):
            corrections={key:{i:10.0+i/100 for i in range(2910,2910+count)} for key,*_ in SPANS}
            value,_=reference(corrections)
            extend_chart(value)
            self.assertEqual(value['chartMacdStatus'],expected)
            if expected=='failed':
                self.assertEqual(value['chartModels'],[])
                self.assertEqual(value['formingModels'],[])

    def test_individually_consistent_models_must_recover_the_same_input_closes(self):
        value,_=reference({'M2':{2942:9.68}})
        original=copy.deepcopy(value['models'])
        extend_chart(value)
        self.assertEqual(value['chartMacdStatus'],'failed')
        self.assertEqual(value['chartModels'],[])
        self.assertEqual(value['formingModels'],[])
        self.assertEqual(value['models'],original)

    def test_inconsistent_signal_or_gapped_capture_cannot_seed_an_extended_chart(self):
        for corruption in ('signal','gap'):
            value,_=reference()
            point=value['models'][0]['points'][-5]
            if corruption=='signal':
                point['signal']+=0.1
                point['histogram']=point['macd']-point['signal']
            else:
                point['timestamp']-=INTERVAL
            extend_chart(value)
            self.assertEqual(value['chartMacdStatus'],'failed')
            self.assertEqual(value['chartModels'],[])
            self.assertEqual(value['formingModels'],[])

    def test_final_timestamp_recheck_removes_expired_partial_without_corrupting_loading_metadata(self):
        value,_=reference();value.update(generatedAt=NOW,candleSampledAt=NOW)
        extend_chart(value);chart_time(value,CURRENT+INTERVAL)
        self.assertIsNone(value['formingCandle']);self.assertEqual(value['formingModels'],[])
        self.assertEqual(value['chartMacdStatus'],'stale')
        value,_=reference();value.update(models=[],candleSampledAt=NOW,status='loading')
        extend_chart(value);chart_time(value,CURRENT+INTERVAL)
        self.assertEqual(value['chartMacdStatus'],'loading')


class LiveChartApiCase(unittest.TestCase):
    state=fixtures.BackendCase.state
    history=fixtures.BackendCase.history
    request=fixtures.BackendCase.request
    scope=fixtures.BackendCase.scope

    def setUp(self):fixtures.BackendCase.setUp(self)

    def test_new_window_is_authenticated_exact_opt_in_with_legacy_compatibility(self):
        self.app.indicators.chart=AsyncMock(return_value={'status':'loading','models':[]})
        query=LIVE_CHART_QUERY.decode()
        self.assertEqual(self.request('/v2/dashboard',query,token=None)[0],401)
        self.app.indicators.chart.assert_not_called()
        self.assertEqual(self.request('/v2/dashboard',query)[0],200)
        self.app.indicators.chart.assert_awaited_once_with(self.main,live=True,history=1024)
        self.app.indicators.chart.reset_mock()
        self.assertEqual(self.request('/v2/dashboard',COMPAT_LIVE_CHART_QUERY.decode())[0],200)
        self.app.indicators.chart.assert_awaited_once_with(self.main,live=True,history=512)
        self.app.indicators.chart.reset_mock()
        self.assertEqual(self.request('/v2/dashboard',LEGACY_LIVE_CHART_QUERY.decode())[0],200)
        self.app.indicators.chart.assert_awaited_once_with(self.main,live=True,history=256)
        self.assertEqual(self.request('/v2/dashboard','view=chart')[0],200)
        self.assertEqual(self.prices.acquisitions,0)
        self.assertEqual(self.app.balances.tasks,{})
        for bad in ('view=chart&history=512','view=chart&history=257&live=1',query+'&mode=real',query+'&live=1'):
            self.assertEqual(self.request('/v2/dashboard',bad)[0],400)
