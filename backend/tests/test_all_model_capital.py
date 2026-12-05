"""All-model capital is an explicit opt-in; existing clients retain their basis."""
import asyncio
from dataclasses import replace
import json
import unittest
from unittest.mock import Mock

from dashboard_backend.balances import Balances
from dashboard_backend.config import Config
import test_active_entry_capital as active
import test_backend as fixtures

HEADER = [(b'x-dashboard-capital', b'all_models')]


class AllModelCapitalCase(unittest.TestCase):
    setUp = active.ActiveEntryCapitalCase.setUp
    state = active.ActiveEntryCapitalCase.state
    history = active.ActiveEntryCapitalCase.history
    open_trade = active.ActiveEntryCapitalCase.open_trade
    request = active.ActiveEntryCapitalCase.request
    scope = active.ActiveEntryCapitalCase.scope
    activate = active.ActiveEntryCapitalCase.activate

    def configure_balances(self):
        self.accounts = tuple(replace(a, public_address='synthetic-'+a.id) for a in self.accounts)
        self.main = replace(self.main, accounts=self.accounts)
        self.app.config = Config((self.main,), poll_seconds=0.01)
        self.query = Mock(side_effect=lambda address: 1000 if address.endswith('A') else 2000)
        self.app.balances = Balances(self.query, clock=lambda:fixtures.NOW, monotonic=lambda:0)

    def dashboard(self, headers=HEADER, token=fixtures.TOKEN):
        auth = [] if token is None else [(b'authorization', ('Bearer '+token).encode())]
        return self.request('/v2/dashboard', 'period=All&model=all', headers=auth+headers, token=token)

    def test_two_open_models_still_include_the_flat_third_model(self):
        self.configure_balances()
        self.activate(('M1','M3'))
        status, value, _ = self.dashboard()
        self.assertEqual(200, status)
        performance = value['openPerformance']
        self.assertEqual(9000, performance['entryEquityUsd'])
        self.assertAlmostEqual(80/9000*100, performance['entryEquityReturnPct'])
        self.assertEqual('all_model_capital', performance['entryEquityBasis'])
        self.assertTrue(performance['usesIdleBalances'])
        self.assertEqual(fixtures.NOW, performance['idleBalanceSampledAt'])
        self.assertEqual(6, self.query.call_count)
        # Without the opt-in, older APKs keep the active-only display they understand.
        _, legacy, _ = self.dashboard(headers=[])
        self.assertEqual(6000, legacy['openPerformance']['entryEquityUsd'])
        self.assertNotIn('entryEquityBasis', legacy['openPerformance'])

    def test_one_two_or_three_open_models_keep_the_full_instance_denominator(self):
        self.configure_balances()
        for models in (('M1',), ('M2',), ('M3',), ('M1','M3'), ('M1','M2','M3')):
            self.activate(models)
            status, value, _ = self.dashboard()
            self.assertEqual(200, status)
            self.assertEqual(9000, value['openPerformance']['entryEquityUsd'])
            self.assertAlmostEqual(40*len(models)/9000*100, value['openPerformance']['entryEquityReturnPct'])
        self.assertEqual(6, self.query.call_count)  # Existing shared demand cache, no new poller.

    def test_missing_idle_or_active_capital_remains_unknown_instead_of_partial(self):
        self.configure_balances()
        self.activate(('M1',))
        self.query.side_effect = OSError('synthetic unavailable balance')
        status, value, _ = self.dashboard()
        self.assertEqual(200, status)
        self.assertIsNone(value['openPerformance']['entryEquityUsd'])
        self.assertIsNone(value['openPerformance']['entryEquityReturnPct'])
        self.app.balances = Balances(lambda _:1000, clock=lambda:fixtures.NOW)
        self.state(self.accounts[0], self.open_trade())
        self.assertIsNone(self.dashboard()[1]['openPerformance']['entryEquityUsd'])

    def test_zero_idle_equity_and_negative_or_zero_open_pnl_are_valid(self):
        self.configure_balances()
        self.app.balances = Balances(lambda _:0, clock=lambda:fixtures.NOW)
        self.activate(('M1',), side='SHORT')
        value = self.dashboard()[1]['openPerformance']
        self.assertEqual(3000, value['entryEquityUsd'])
        self.assertAlmostEqual(-40/3000*100, value['entryEquityReturnPct'])
        self.state(self.accounts[0], dict(self.open_trade(), entry_capital=1000, entry_margin_usd=100))
        self.assertEqual(0, self.dashboard()[1]['openPerformance']['entryEquityReturnPct'])

    def test_flat_model_entering_replaces_idle_cash_once_and_uses_each_wallet_entry_snapshot(self):
        self.configure_balances()
        self.activate(('M1','M3'))
        before = self.dashboard()[1]['openPerformance']
        self.assertEqual(9000, before['entryEquityUsd'])
        m2a, m2b = self.accounts[2:4]
        # The shared balance cache still has 1000/2000; newly open legs must
        # immediately switch to their own saved 1200/2400 entry snapshots.
        for account, capital, expected, mixed in ((m2a,1200,9200,True), (m2b,2400,9600,False)):
            self.state(account, dict(self.open_trade(), entry_price=110, entry_capital=capital,
                entry_time=fixtures.iso(fixtures.NOW-1000), entry_margin_usd=100))
            for _ in range(2):
                value = self.dashboard()[1]
                performance = value['openPerformance']
                self.assertEqual(expected, performance['entryEquityUsd'])
                self.assertAlmostEqual(80/expected*100, performance['entryEquityReturnPct'])
                self.assertEqual(mixed, performance['usesIdleBalances'])
                self.assertEqual('all_model_capital', performance['entryEquityBasis'])
                if not mixed:
                    self.assertIsNone(performance['idleBalanceSampledAt'])
                    self.assertEqual(3, len(value['positions']))
        self.assertEqual(6, self.query.call_count)

    def test_unknown_or_duplicate_opt_in_does_not_enable_the_new_basis_or_fetch_balances(self):
        self.configure_balances()
        self.activate(('M1','M3'))
        for headers in ([(b'x-dashboard-capital',b'unknown')], HEADER+HEADER):
            status, value, _ = self.dashboard(headers=headers)
            self.assertEqual(200, status)
            self.assertEqual(6000, value['openPerformance']['entryEquityUsd'])
            self.assertNotIn('entryEquityBasis', value['openPerformance'])
        self.query.assert_not_called()

    def test_live_stream_matches_http_and_checks_authentication_before_balance_work(self):
        self.configure_balances()
        self.activate(('M1','M3'))
        self.assertEqual(401, self.dashboard(token=None)[0])
        self.query.assert_not_called()
        expected = self.dashboard()[1]['openPerformance']
        async def exercise():
            incoming = asyncio.Queue()
            await incoming.put({'type':'websocket.connect'})
            values = []
            async def send(event):
                if event['type'] == 'websocket.send':
                    values.append(json.loads(event['text']))
                    await incoming.put({'type':'websocket.disconnect'})
            headers = [(b'authorization', ('Bearer '+fixtures.TOKEN).encode())]+HEADER
            await self.app(self.scope(path='/v2/live', query='period=All&model=all', headers=headers), incoming.get, send)
            self.assertEqual(expected, values[0]['openPerformance'])
        self.loop.run_until_complete(exercise())
        self.assertEqual(6, self.query.call_count)
