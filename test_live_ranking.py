import copy
import datetime as dt
import unittest

from live_ranking import (select,joined_interval,continuous_member,calculate,
                          independent_close_ok)
from prepare_live_ranking import (normalized, ranking_input_outcome,
                                 REQUIRED_RANKING_INPUTS, DERIVED_RANKING_INPUTS,
                                 MAX_QUARANTINED_RANKING_INPUTS)


class IndependentRankingTests(unittest.TestCase):
    def test_sector_cap_and_deterministic_ties(self):
        rows=[{'ticker':s,'sector':sector,'ytd':v} for s,sector,v in
              [('A','IT',9),('B','IT',8),('C','IT',7),('D','Health',6)]]
        picks=select(rows)
        self.assertEqual([r['ticker'] for r in picks],['A','B','D'])
        self.assertEqual([r['weight'] for r in picks],[.3,.3,.4])
        self.assertEqual([r['ticker'] for r in select(list(reversed(rows)))],['A','B','D'])

    def test_reused_bny_fund_history_cannot_set_bank_cost(self):
        initial={'raw':{'2025-12-31':10,'2026-05-21':140,'2026-11-04':150},
                 'adjusted':{'2025-12-31':10,'2026-05-21':140,'2026-11-04':150}}
        review={'raw':{'2025-12-31':116,'2026-05-20':137},
                'effective_date':'2026-05-21','pre_boundary_cash_distributions':[.53,.53]}
        lower,upper=joined_interval(review,initial,initial,150)
        self.assertAlmostEqual(lower,150/116)
        self.assertLess(upper,1.31)

    def test_year_to_date_continuity_merges_verified_alias_but_not_prior_gaps(self):
        members=[('OLD',dt.date(2025,1,1),dt.date(2026,5,21)),
                 ('NEW',dt.date(2026,5,21),dt.date(2099,1,1))]
        reviews={'NEW':{'old_symbol':'OLD','effective_date':'2026-05-21'}}
        self.assertTrue(continuous_member('NEW','2026-11-04',members,reviews))
        members[0]=('OLD',dt.date(2026,3,1),dt.date(2026,5,21))
        self.assertFalse(continuous_member('NEW','2026-11-04',members,reviews))
        self.assertTrue(continuous_member('FITB','2026-11-04',
            [('FITB',dt.date(2000,1,1),dt.date(2099,1,1))],
            {'FITB':{'old_symbol':'FITB','effective_date':'2026-06-12'}}))

    def fixture(self):
        pool={'A','B','C','D'};sectors={'A':'IT','B':'IT','C':'Health','D':'Energy'}
        bodies={s:{'raw':{'2025-12-31':10.,'2026-11-04':v},
                   'adjusted':{'2025-12-31':10.,'2026-11-04':v}} for s,v in [('A',80.),('B',40.),('C',30.),('D',20.)]}
        q={'session':'2026-11-04','previous_session':'2026-11-03','intraday':False,
           'fresh_until':'2026-11-05T14:50:00Z',
           'ts_local':'2026-11-05 05:00','ts':'2026-11-04T21:00:00Z','version':'v',
           'quotes':{s:{'p':b['raw']['2026-11-04']} for s,b in bodies.items()}}
        return q,pool,sectors,bodies

    def test_complete_pool_and_independent_quote_check(self):
        q,pool,sectors,bodies=self.fixture()
        payload,evidence=calculate('A',q,pool,sectors,[],{},bodies,bodies,{},'ref')
        self.assertEqual([r['ticker'] for r in payload['top']],['A','B','C'])
        self.assertEqual(len(evidence['candidate_intervals']),len(pool))
        broken=copy.deepcopy(bodies);del broken['D']['raw']['2025-12-31']
        with self.assertRaises(ValueError):calculate('A',q,pool,sectors,[],{},broken,broken,{},'ref')
        q['quotes']['D']['p']=21
        with self.assertRaises(ValueError):calculate('A',q,pool,sectors,[],{},bodies,bodies,{},'ref')

    def test_closing_candidate_missing_from_the_snapshot_is_valued_by_its_daily_close(self):
        q,pool,sectors,bodies=self.fixture()
        complete,_=calculate('A',q,pool,sectors,[],{},bodies,bodies,{},'ref')
        q['quotes'].pop('D')
        payload,_=calculate('A',q,pool,sectors,[],{},bodies,bodies,{},'ref')
        self.assertEqual(payload['valued_by_daily_close'],['D'])
        self.assertEqual(payload['ranked'],complete['ranked'])
        self.assertEqual(payload['top'],complete['top'])
        self.assertEqual([r['ticker'] for r in payload['near']],['D'])
        with self.assertRaisesRegex(ValueError,'Missing candidate quote: D'):
            calculate('A',dict(q,intraday=True),pool,sectors,[],{},bodies,bodies,{},'ref')
        thin=copy.deepcopy(bodies);del thin['D']['raw']['2026-11-04']
        with self.assertRaisesRegex(ValueError,'Missing candidate quote: D'):
            calculate('A',q,pool,sectors,[],{},thin,thin,{},'ref')

    def test_new_close_updates_ytd_even_when_rank_order_is_unchanged(self):
        q, pool, sectors, bodies = self.fixture()
        earlier, _ = calculate('A', q, pool, sectors, [], {}, bodies, bodies, {}, 'ref')
        session = '2026-11-05'
        q.update(session=session, previous_session='2026-11-04', version='next',
                 ts='2026-11-05T21:00:00Z', ts_local='2026-11-06 05:00')
        for symbol, body in bodies.items():
            price = body['raw']['2026-11-04'] + 1
            body['raw'][session] = body['adjusted'][session] = price
            q['quotes'][symbol]['p'] = price
        later, _ = calculate('A', q, pool, sectors, [], {}, bodies, bodies, {}, 'ref')
        self.assertEqual([r['ticker'] for r in earlier['top']], [r['ticker'] for r in later['top']])
        for previous, current in zip(earlier['top'], later['top']):
            self.assertAlmostEqual(current['ytd'] - previous['ytd'], 0.1)
        self.assertEqual(later['quote_version'], 'next')

    def test_small_cross_source_close_drift_does_not_block_ranking(self):
        q,pool,sectors,bodies=self.fixture()
        for symbol,body in bodies.items():
            q['quotes'][symbol]['p']=round(float(body['raw']['2026-11-04'])*1.0002,4)
        payload,_=calculate('A',q,pool,sectors,[],{},bodies,bodies,{},'ref')
        self.assertTrue(payload['top'])

    def test_incremental_normalization_uses_sealed_scalar_instead_of_replaying_year(self):
        body={'raw':{'2026-11-03':100.,'2026-11-04':110.},
              'adjusted':{'2026-11-03':100.,'2026-11-04':110.},
              'normalized':{'2026-11-03':2.,'2026-11-04':2.2}}
        self.assertEqual(normalized(body)['2026-11-04'],2.2)

    def test_prior_year_renames_listings_and_distributions_are_not_applied_again(self):
        q,pool,sectors,bodies=self.fixture()
        for body in bodies.values():
            value=body['raw']['2026-11-04']
            body['raw']={'2026-12-31':10.,'2027-11-04':value};body['adjusted']=dict(body['raw'])
        q.update(session='2027-11-04',previous_session='2027-11-03')
        reviews={'A':{'effective_date':'2026-05-21','raw':{'2025-12-31':5.,'2026-05-20':8.},
                       'pre_boundary_cash_distributions':[]},
                 'D':{'kind':'new_listing','first_regular_way_date':'2026-06-01','sources':['issuer']}}
        terms={'D':{'event_date':'2026-06-01','kind':'spinoff','distributed_symbol':'OLD_CHILD'}}
        payload,_=calculate('A',q,pool,sectors,[],reviews,bodies,bodies,terms,'ref')
        self.assertEqual(payload['ranked'],4)
        self.assertEqual(payload['top'][0]['ytd'],7)


class IndependentCloseToleranceTests(unittest.TestCase):
    """2026-11-07: 278/504 symbols had two independent readings of the same
    2026-11-06 close differing by a few cents; the fixed 0.0011 absolute
    tolerance rejected all of them and froze the next-year preview."""

    def test_measured_cross_source_drifts_are_accepted(self):
        measured=[(174.76,174.755),(291.31,291.235),(109.93,109.95),
                  (260.5,260.475),(501.49,501.63),(14.87,14.885),
                  (304.84,304.775),(69.97,69.98),(99.25,99.245),
                  # CI 诊断中四只超过 0.1% 的相对容差边界（max 0.1775%）
                  (99.44,99.54),(20.26,20.285),(433.74,432.97),(272.13,271.81)]
        for quote,context in measured:
            with self.subTest(quote=quote,context=context):
                self.assertTrue(independent_close_ok(quote,context))

    def test_wrong_symbol_stale_session_or_basis_shift_still_rejected(self):
        self.assertFalse(independent_close_ok(21.,20.))      # 5% (existing fixture)
        self.assertFalse(independent_close_ok(110.,100.))    # 10%
        self.assertFalse(independent_close_ok(100.5,100.))   # 0.5%
        self.assertFalse(independent_close_ok(100.4,100.))   # 0.4%

    def test_sub_cent_floor_is_preserved(self):
        self.assertTrue(independent_close_ok(20.,20.))
        self.assertTrue(independent_close_ok(20.0005,20.))
        self.assertFalse(independent_close_ok(20.08,20.))  # 0.4%

    def test_tolerance_scales_with_price(self):
        self.assertTrue(independent_close_ok(500.4,500.))    # 0.08%
        self.assertFalse(independent_close_ok(502.0,500.))  # 0.4%


class RankingInputQuarantineTests(unittest.TestCase):
    """2026-11-20: SNDK's 1:8 split made one symbol's context fail, and because
    `prepare()` returned `not errors` the whole 504-symbol batch was withheld —
    the preview froze while the SPY header kept ticking. Isolation lets a single
    symbol sit out one session instead of freezing everyone, but only while the
    failures look incidental."""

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

    def test_quarantined_symbol_sits_out_and_is_ledged_not_silent(self):
        q, pool, sectors, bodies = self.fixture()
        contexts = copy.deepcopy(bodies)
        del contexts['A']                       # the collection that just failed
        payload, evidence = calculate('A', q, pool, sectors, [], {},
                                      contexts, bodies, {}, 'ref', {'A'})
        self.assertEqual([r['ticker'] for r in payload['top']], ['B', 'C', 'D'])
        self.assertNotIn('A', evidence['context_sha256'])
        self.assertEqual(payload['universe'], 3)
        self.assertEqual([e for e in payload['excluded'] if e['ticker'] == 'A'],
                         [{'ticker': 'A', 'reason': 'ranking_input_collection_failed'}])

    def test_missing_context_without_quarantine_still_fails_loudly(self):
        # Isolation is an explicit declaration, never an inference from absence:
        # dropping a symbol from the pool silently is what makes a stale board
        # look like a healthy one.
        q, pool, sectors, bodies = self.fixture()
        contexts = copy.deepcopy(bodies)
        del contexts['A']
        with self.assertRaises(KeyError):
            calculate('A', q, pool, sectors, [], {}, contexts, bodies, {}, 'ref')

    def test_benchmark_input_failure_blocks_even_with_room_to_quarantine(self):
        # 收益基准失败必须整批阻断；派生权证点不在此列。
        for symbol in REQUIRED_RANKING_INPUTS:
            with self.subTest(symbol=symbol):
                ok, hard, soft = ranking_input_outcome([{'symbol': symbol, 'error': 'x'}], [])
                self.assertFalse(ok)
                self.assertEqual([e['symbol'] for e in hard], [symbol])
                self.assertEqual(soft, [])

    def test_derived_warrant_failure_is_quarantinable(self):
        self.assertNotIn('SKYD_WS',REQUIRED_RANKING_INPUTS)
        self.assertIn('SKYD_WS',DERIVED_RANKING_INPUTS)
        ok,hard,soft=ranking_input_outcome([],[{'symbol':'SKYD_WS','error':'unavailable'}])
        self.assertTrue(ok);self.assertEqual(hard,[])
        self.assertEqual([e['symbol'] for e in soft],['SKYD_WS'])

    def test_missing_warrant_excludes_skyd_instead_of_freezing_whole_pool(self):
        q,pool,sectors,bodies=self.fixture()
        pool={'SKYD','A','B','C'}
        sectors={**sectors,'SKYD':'Communication'}
        bodies={**bodies,'SKYD':{'raw':{'2025-12-31':10.,'2026-11-04':80.},
                                  'adjusted':{'2025-12-31':10.,'2026-11-04':80.}}}
        q['quotes']['SKYD']={'p':80.}
        reviews={'SKYD':{'effective_date':'2026-10-06',
                         'raw':{'2025-12-31':10.,'2026-10-05':8.},
                         'pre_boundary_cash_distributions':[]}}
        terms={'PSKY':{'additional_asset':{'issued_on':'2026-10-13',
              'trading_symbol':'SKYD WS','units_per_common_share':'1'}}}
        payload,_=calculate('A',q,pool,sectors,[],reviews,bodies,bodies,terms,'ref')
        self.assertEqual([r['ticker'] for r in payload['top']],['A','B','C'])
        self.assertIn({'ticker':'SKYD','reason':'warrant_input_unavailable','source':'SKYD_WS'},
                      payload['excluded'])

    def test_incidental_quarantine_publishes_but_systemic_one_does_not(self):
        entry = lambda s: [{'symbol': s, 'error': 'unstable factor shape'}]
        ok, hard, soft = ranking_input_outcome([], entry('JBHT'))
        self.assertTrue(ok)
        self.assertEqual(hard, [])
        self.assertEqual([e['symbol'] for e in soft], ['JBHT'])
        over = entry('JBHT') + entry('CMS') + entry('NSC') + entry('PFE')
        ok, hard, soft = ranking_input_outcome([], over)
        self.assertFalse(ok)
        self.assertEqual(soft, [])
        self.assertEqual(len(hard), len(over))
        self.assertGreater(len(over), MAX_QUARANTINED_RANKING_INPUTS)


if __name__=='__main__':unittest.main()
