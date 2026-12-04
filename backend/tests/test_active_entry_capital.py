"""Entry-capital returns require open trades, never a fresh flat-wallet balance."""
from dataclasses import replace
import unittest

from dashboard_backend.config import Config
import test_backend as fixtures


class ActiveEntryCapitalCase(unittest.TestCase):
    state = fixtures.BackendCase.state
    history = fixtures.BackendCase.history
    open_trade = fixtures.BackendCase.open_trade
    request = fixtures.BackendCase.request
    scope = fixtures.BackendCase.scope

    def setUp(self):
        fixtures.BackendCase.setUp(self)
        base = self.accounts[0]
        self.accounts = tuple(replace(base, id=f'{model}-{side}', strategy=model, wallet=side,
            state_path=str(self.path/f'{model}-{side}.json'),
            history_path=str(self.path/f'{model}-{side}.csv'))
            for model in ('M1','M2','M3') for side in ('A','B'))
        self.main = replace(self.main, accounts=self.accounts)
        self.app.config = Config((self.main,))
        for account in self.accounts:
            self.state(account)
            self.history(account)

    def activate(self, models, side='LONG'):
        for account in self.accounts:
            trade = dict(self.open_trade(side), entry_capital=1000 if account.wallet == 'A' else 2000,
                         entry_margin_usd=100)
            self.state(account, trade if account.strategy in models else None)

    def performance(self):
        status, body, _ = self.request('/v2/dashboard', 'period=All&model=all')
        self.assertEqual(200, status)
        return body['openPerformance']

    def test_any_single_or_multiple_models_have_entry_returns_with_other_models_flat(self):
        for models in (('M1',), ('M2',), ('M3',), ('M1','M3'), ('M1','M2','M3')):
            with self.subTest(models=models):
                self.activate(models)
                value = self.performance()
                self.assertEqual(3000*len(models), value['entryEquityUsd'])
                self.assertAlmostEqual(40/3000*100, value['entryEquityReturnPct'])
                self.assertFalse(value['usesIdleBalances'])  # Installed APK's display guard.
                self.assertIsNone(value['idleBalanceSampledAt'])
                self.assertEqual({}, self.app.balances.tasks)

    def test_idle_balance_failure_or_large_current_cash_cannot_hide_or_dilute_entry_returns(self):
        self.activate(('M1',))
        expected = self.performance()
        for samples in (None, {'attemptedAt':fixtures.NOW, 'accounts':{
                account.id:dict(status='ok', equity=900000, sampledAt=fixtures.NOW)
                for account in self.accounts}}, {'attemptedAt':fixtures.NOW, 'accounts':{
                account.id:dict(status='failed', equity=None, sampledAt=None)
                for account in self.accounts}}):
            value = self.files.build(self.main, 'All', 'all', self.prices, fixtures.NOW,
                version=2, idle_balances=samples)['openPerformance']
            self.assertEqual(expected, value)

    def test_one_wallet_open_does_not_require_other_wallet_or_model_entry_capital(self):
        account = self.accounts[0]
        self.state(account, dict(self.open_trade(), entry_capital=1000, entry_margin_usd=100))
        value = self.performance()
        self.assertEqual(1000, value['entryEquityUsd'])
        self.assertAlmostEqual(2, value['entryEquityReturnPct'])
        self.assertFalse(value['usesIdleBalances'])

    def test_unknown_active_entry_still_cannot_supply_a_partial_denominator(self):
        self.activate(('M1',))
        self.state(self.accounts[1], self.open_trade())
        value = self.performance()
        self.assertIsNone(value['entryEquityUsd'])
        self.assertIsNone(value['entryEquityReturnPct'])

    def test_missing_history_for_a_confirmed_flat_model_does_not_hide_open_capital(self):
        from pathlib import Path
        self.activate(('M1',))
        Path(self.accounts[2].history_path).unlink()
        self.assertEqual(3000, self.performance()['entryEquityUsd'])

    def test_losses_zero_pnl_and_no_open_positions_have_honest_returns(self):
        self.activate(('M1',), side='SHORT')
        self.assertAlmostEqual(-40/3000*100, self.performance()['entryEquityReturnPct'])
        self.state(self.accounts[0], dict(self.open_trade(), entry_capital=1000, entry_margin_usd=100))
        self.assertEqual(0, self.performance()['entryEquityReturnPct'])
        self.activate(())
        value = self.performance()
        self.assertEqual(0, value['entryEquityUsd'])
        self.assertIsNone(value['entryEquityReturnPct'])
