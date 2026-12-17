"""Ex-dividend sessions on a vendor that publishes bars before rebasing (2026-12-14).

Eastmoney was unreachable for the whole evening, so every daily series came from
Yahoo. Five constituents went ex-dividend that day (META $0.525, FIS, REG, WRB,
ES): Sina's previous close was already reduced while Yahoo's adjusted close was
not. With the strict previous-close check all five failed, joined the two
securities that had stopped trading (TECH, AES), passed the quarantine cap and
froze the ranking and the next-year preview for the session.
"""
import copy
import unittest

from live_ranking import calculate
from live_strategy import apply_quote_dividend, calculate_equity
from prepare_live_ranking import (settled_previous_close, traded_this_session,
                                  ranking_input_outcome, MAX_QUARANTINED_RANKING_INPUTS)
from test_cross_session_dividend import ReviewedCalendar, sealed
from prepare_live_ranking import factor_rebase_evidence

SESSION, PREVIOUS, EARLIER = '2026-12-14', '2026-12-11', '2026-12-10'
META = {'raw': {EARLIER: 649.34, PREVIOUS: 687.34, SESSION: 659.14},
        'adjusted': {EARLIER: 649.34, PREVIOUS: 687.34, SESSION: 659.14}}


def meta():
    return copy.deepcopy(META)


def settled(data, pc=686.815, p=659.14, phase='close', symbol='META'):
    quote = {'pc': pc, 'p': p}
    return settled_previous_close(data, quote, PREVIOUS, SESSION, phase, symbol)


class QuoteDividendTests(unittest.TestCase):
    def test_lagged_vendor_is_rebased_by_the_sealed_quote(self):
        data = meta()
        self.assertEqual(settled(data), (687.34, 686.815))
        # Every bar before the ex-date drops by the same cash amount; the
        # session itself and the raw series are the vendor's own numbers.
        self.assertAlmostEqual(data['adjusted'][PREVIOUS], 686.815)
        self.assertAlmostEqual(data['adjusted'][EARLIER], 649.34 - .525)
        self.assertEqual(data['raw'], META['raw'])
        self.assertEqual(data['adjusted'][SESSION], 659.14)
        proof = data['evidence']['quote_dividend']
        self.assertEqual(proof['ex_date'], SESSION)
        self.assertAlmostEqual(proof['amount'], .525)
        self.assertEqual(proof['verified_by'], 'sealed_quote_snapshot_pc')

    def test_ordinary_day_and_already_rebased_vendor_are_left_alone(self):
        for data, pc in ((meta(), 687.34),
                         (dict(meta(), adjusted={EARLIER: 648.815, PREVIOUS: 686.815, SESSION: 659.14}), 686.815)):
            before = copy.deepcopy(data)
            self.assertEqual(settled(data, pc), (687.34, data['adjusted'][PREVIOUS]))
            self.assertEqual(data, before)

    def test_nothing_but_an_ordinary_distribution_is_inferred(self):
        for pc in (687.5, 687.34 - .004, 500.0, 0, None):
            data = meta()
            with self.subTest(pc=pc), self.assertRaises(ValueError):
                settled(data, pc)
            self.assertEqual(data, META)

    def test_closing_bar_check_stays_strict(self):
        with self.assertRaisesRegex(ValueError, 'Closing bar not settled'):
            settled(meta(), p=659.2)
        settled(meta(), p=659.2, phase='intraday')

    def test_rebased_series_passes_the_incremental_splice_evidence(self):
        # WRB $1.10 is large enough to be a recorded re-base; META's 0.08% gap
        # stays below the splice noise threshold and needs no evidence at all.
        data = {'raw': {EARLIER: 75.64, PREVIOUS: 73.28, SESSION: 72.78},
                'adjusted': {EARLIER: 75.64, PREVIOUS: 73.28, SESSION: 72.78}}
        self.assertAlmostEqual(settled(data, pc=72.18, p=72.78, symbol='WRB')[1], 72.18)
        evidence = factor_rebase_evidence('WRB', sealed(75.64, EARLIER), data, EARLIER,
                                          {'pc': 72.18, 'p': 72.78}, 73.28, 72.18,
                                          SESSION, ReviewedCalendar())
        self.assertEqual(evidence['kind'], 'dividend')
        self.assertEqual(evidence['ex_date'], SESSION)
        self.assertAlmostEqual(evidence['cash_amount'], 1.10)

    def test_missing_previous_bar_is_still_rejected(self):
        data = meta()
        del data['raw'][PREVIOUS]
        del data['adjusted'][PREVIOUS]
        with self.assertRaisesRegex(ValueError, 'Previous close not settled'):
            settled(data)

    def test_helper_refuses_malformed_input(self):
        for source in ({'raw': {}, 'adjusted': {}}, {'raw': {PREVIOUS: 'x'}, 'adjusted': {PREVIOUS: 1}}):
            self.assertFalse(apply_quote_dividend(source, PREVIOUS, SESSION, 686.815))


class EquityOnALaggedVendorTests(unittest.TestCase):
    def setUp(self):
        from market_calendar import Calendar, fingerprint
        from research.install_exchange_calendar import CALENDAR
        self.calendar = Calendar(CALENDAR, fingerprint(CALENDAR))
        self.anchor = {'equity': {'base_date': '20251231', 'last_session': '20261102',
            'position': [{'ticker': 'X', 'weight': 1., 'entry': 50., 'entry_raw': 100.,
                          'last': 60., 'last_raw': 120., 'last_date': '20261102'}],
            'stats': {'strategy': .2, 'benchmark': .1}, 'points': [{'d': '20261102', 's': 1.2, 'b': 1.1}]},
            'signal': {'official': [{'ticker': 'X', 'weight': 1.}]}}
        self.quotes = {'session': '2026-11-04', 'previous_session': '2026-11-03', 'intraday': False,
            'fresh_until': '2026-11-05T14:50:00Z',
            'ts_local': '2026-11-05 05:00', 'ts': '2026-11-04T21:00:00Z', 'version': 'v',
            'quotes': {'X': {'p': 144., 'pc': 131.}, 'SPY': {'p': 110., 'pc': 105.}}}
        self.prices = {s: {'raw': dict(zip(['2026-11-02', '2026-11-03', '2026-11-04'], v)),
                           'adjusted': dict(zip(['2026-11-02', '2026-11-03', '2026-11-04'], v))}
                       for s, v in [('X', [120., 132., 144.]), ('SPY', [100., 105., 110.])]}

    def test_declared_distribution_computes_like_a_rebased_vendor(self):
        proofs = {'X': {'2026-11-04': {'amount': 1.}}}
        result = calculate_equity(self.anchor, self.quotes, self.prices, self.calendar, proofs)
        self.assertAlmostEqual(result['stats']['strategy'], 1.2 * 144 / (120 - 1) - 1)

    def test_undeclared_distribution_is_still_refused(self):
        with self.assertRaisesRegex(ValueError, 'Unreviewed distribution'):
            calculate_equity(self.anchor, self.quotes, self.prices, self.calendar)


class NotTradedTests(unittest.TestCase):
    def test_only_a_double_silence_is_evidence_of_no_trade(self):
        self.assertFalse(traded_this_session(None, 'TECH', 'Yahoo source dates outside requested window: TECH'))
        self.assertFalse(traded_this_session(None, 'AES', 'Empty daily source: AES'))
        self.assertTrue(traded_this_session({'p': 1.}, 'TECH', 'Empty daily source: TECH'))
        self.assertTrue(traded_this_session(None, 'SPY', 'Empty daily source: SPY'))
        self.assertTrue(traded_this_session(None, 'TECH', 'Yahoo source identity mismatch: TECH'))

    def entry(self, symbol, **extra):
        return dict({'symbol': symbol, 'error': 'no bar'}, **extra)

    def test_securities_that_did_not_trade_do_not_consume_the_quarantine_cap(self):
        halted = [self.entry(s, not_trading=True) for s in ('TECH', 'AES', 'ABC', 'XYZ')]
        ok, hard, soft = ranking_input_outcome([], halted[:MAX_QUARANTINED_RANKING_INPUTS] + self.soft(1))
        self.assertTrue(ok)
        self.assertEqual(len(soft), MAX_QUARANTINED_RANKING_INPUTS + 1)
        ok, hard, soft = ranking_input_outcome([], halted + self.soft(MAX_QUARANTINED_RANKING_INPUTS + 1))
        self.assertFalse(ok)
        self.assertEqual(soft, [])
        self.assertEqual(len(hard), len(halted) + MAX_QUARANTINED_RANKING_INPUTS + 1)

    def soft(self, count):
        return [self.entry('C%d' % i) for i in range(count)]

    def test_a_security_out_for_the_session_is_ledgered_with_its_reason(self):
        q, pool, sectors, bodies = (lambda t: (t[0], t[1], t[2], t[3]))(self.fixture())
        contexts = copy.deepcopy(bodies)
        del contexts['A']
        payload, _ = calculate('A', q, pool, sectors, [], {}, contexts, bodies, {}, 'ref', {'A'}, {'A'})
        self.assertEqual([r['ticker'] for r in payload['top']], ['B', 'C', 'D'])
        self.assertIn({'ticker': 'A', 'reason': 'not_trading_this_session'}, payload['excluded'])
        payload, _ = calculate('A', q, pool, sectors, [], {}, contexts, bodies, {}, 'ref', {'A'})
        self.assertIn({'ticker': 'A', 'reason': 'ranking_input_collection_failed'}, payload['excluded'])

    def fixture(self):
        pool = {'A', 'B', 'C', 'D'}
        sectors = {'A': 'IT', 'B': 'IT', 'C': 'Health', 'D': 'Energy'}
        bodies = {s: {'raw': {'2025-12-31': 10., '2026-11-04': v},
                      'adjusted': {'2025-12-31': 10., '2026-11-04': v}}
                  for s, v in [('A', 80.), ('B', 40.), ('C', 30.), ('D', 20.)]}
        q = {'session': '2026-11-04', 'previous_session': '2026-11-03', 'intraday': False,
             'fresh_until': '2026-11-05T14:50:00Z',
             'ts_local': '2026-11-05 05:00', 'ts': '2026-11-04T21:00:00Z', 'version': 'v',
             'quotes': {s: {'p': b['raw']['2026-11-04']} for s, b in bodies.items()}}
        return q, pool, sectors, bodies


if __name__ == '__main__':
    unittest.main()
