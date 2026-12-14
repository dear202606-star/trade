import copy
import datetime as dt
import json
import unittest
from unittest.mock import MagicMock,patch

from live_strategy import (calculate_equity,parse_daily,validate_anchor,store,online_prices,sha,
                           fetch_daily,parse_daily_yahoo,fetch_daily_yahoo,yahoo_code,
                           fetch_daily_resilient,reconcile_unreviewed_adjustments)
import requests
from market_calendar import Calendar,fingerprint
from research.install_exchange_calendar import CALENDAR


class IndependentEquityTests(unittest.TestCase):
    def setUp(self):
        self.calendar=Calendar(CALENDAR,fingerprint(CALENDAR))
        self.anchor={'equity':{'base_date':'20251231','last_session':'20261102',
            'position':[{'ticker':'X','weight':1.,'entry':50.,'entry_raw':100.,
                         'last':60.,'last_raw':120.,'last_date':'20261102'}],
            'stats':{'strategy':.2,'benchmark':.1},'points':[{'d':'20261102','s':1.2,'b':1.1}]},
            'signal':{'official':[{'ticker':'X','weight':1.}]}}
        self.quotes={'session':'2026-11-04','previous_session':'2026-11-03','intraday':False,
            'fresh_until':'2026-11-05T14:50:00Z',
            'ts_local':'2026-11-05 05:00','ts':'2026-11-04T21:00:00Z','version':'v',
            'quotes':{'X':{'p':144.,'pc':132.},'SPY':{'p':110.,'pc':105.}}}
        self.prices={s:{'raw':dict(zip(['2026-11-02','2026-11-03','2026-11-04'],v)),
                        'adjusted':dict(zip(['2026-11-02','2026-11-03','2026-11-04'],v))}
            for s,v in [('X',[120.,132.,144.]),('SPY',[100.,105.,110.])]}

    def test_multi_day_catchup_and_repeat_never_double_count(self):
        original=copy.deepcopy(self.anchor)
        result=calculate_equity(self.anchor,self.quotes,self.prices,self.calendar)
        self.assertAlmostEqual(result['stats']['strategy'],.44)
        self.assertAlmostEqual(result['today']['pct'],144/132-1)
        self.assertAlmostEqual(result['today']['per_dollar'],.12)
        self.assertEqual(result['position'][0]['last_raw'],144)
        self.assertEqual(result['last_session'],'20261104')
        repeated=calculate_equity({**self.anchor,'equity':result},self.quotes,self.prices,self.calendar)
        self.assertAlmostEqual(repeated['stats']['strategy'],.44)
        self.assertEqual(len(repeated['points']),3)
        self.assertEqual(self.anchor,original)

    def test_source_gap_wrong_units_or_previous_close_refuse_publication(self):
        for kind in ('missing','pc','anchor','adjustment'):
            prices=copy.deepcopy(self.prices);quotes=copy.deepcopy(self.quotes)
            if kind=='missing':del prices['X']['raw']['2026-11-03']
            if kind=='pc':quotes['quotes']['X']['pc']=131
            if kind=='anchor':prices['X']['raw']['2026-11-02']=121
            if kind=='adjustment':prices['X']['adjusted']['2026-11-04']=72
            with self.subTest(kind=kind),self.assertRaises((ValueError,KeyError)):
                calculate_equity(self.anchor,quotes,prices,self.calendar)

    def test_intraday_result_retains_settled_anchor_and_uses_current_quote_once(self):
        self.quotes['intraday']=True
        result=calculate_equity(self.anchor,self.quotes,self.prices,self.calendar)
        self.assertEqual(result['last_session'],'20261103')
        self.assertAlmostEqual(result['stats']['strategy'],.32)
        self.assertAlmostEqual(result['today']['pct'],144/132-1)

    def test_vendor_close_drift_bridges_the_anchor_but_a_unit_change_does_not(self):
        anchor=copy.deepcopy(self.anchor);anchor['equity']['position'][0]['last_raw']=120.02
        result=calculate_equity(anchor,self.quotes,self.prices,self.calendar)
        self.assertAlmostEqual(result['stats']['strategy'],.44)
        anchor['equity']['position'][0]['last_raw']=121.2
        with self.assertRaisesRegex(ValueError,'cannot bridge stored anchor: X'):
            calculate_equity(anchor,self.quotes,self.prices,self.calendar)

    def test_previous_close_drift_without_distribution_needs_no_proof_but_a_declared_one_does(self):
        self.quotes['quotes']['X']['pc']=131.98
        result=calculate_equity(self.anchor,self.quotes,self.prices,self.calendar)
        self.assertAlmostEqual(result['stats']['strategy'],.44)
        with self.assertRaisesRegex(ValueError,'disagrees with declared cash'):
            calculate_equity(self.anchor,self.quotes,self.prices,self.calendar,
                             {'X':{'2026-11-04':{'amount':1.}}})

    def test_mismatched_official_or_curve_cannot_seed_anchor(self):
        invalid=copy.deepcopy(self.anchor);invalid['equity']['stats']['strategy']=float('nan')
        with self.assertRaises(ValueError):validate_anchor(invalid)
        self.anchor['signal']['official'][0]['weight']=.9
        with self.assertRaises(ValueError):validate_anchor(self.anchor)

    def test_verified_cash_distribution_updates_intraday_asset_units(self):
        self.quotes['intraday']=True
        self.prices['X']['adjusted'].update({'2026-11-02':120*131/132,'2026-11-03':131})
        self.quotes['quotes']['X']['pc']=131.
        with self.assertRaisesRegex(ValueError, 'Unreviewed distribution'):
            calculate_equity(self.anchor,self.quotes,self.prices,self.calendar)
        proofs={'X':{'2026-11-04':{'amount':1.}}}
        result=calculate_equity(self.anchor,self.quotes,self.prices,self.calendar,proofs)
        expected=1.2*144/(120*131/132)
        self.assertAlmostEqual(result['today']['per_dollar'],expected-1.32)
        live=result['live_position'][0]
        self.assertAlmostEqual(live['last']/live['entry'],expected)
        self.assertEqual(result['last_session'],'20261103')

    def test_normalized_adjusted_prices_require_reviewed_cash_and_native_previous_close(self):
        self.quotes['quotes']['X']['pc']=131.
        self.prices['X']['adjusted']={'2026-11-02':1.2*131/132,'2026-11-03':1.31,'2026-11-04':1.44}
        with self.assertRaisesRegex(ValueError,'Unreviewed distribution'):
            calculate_equity(self.anchor,self.quotes,self.prices,self.calendar)
        proofs={'X':{'2026-11-04':{'amount':1.}}}
        result=calculate_equity(self.anchor,self.quotes,self.prices,self.calendar,proofs)
        self.assertAlmostEqual(result['today']['pct'],144/131-1)
        self.quotes['quotes']['X']['pc']=130.5
        with self.assertRaisesRegex(ValueError,'Previous close disagrees: X'):
            calculate_equity(self.anchor,self.quotes,self.prices,self.calendar,proofs)

    def test_rebuilt_current_year_accounts_include_ordinary_dividends_without_mutating_old_version(self):
        from research.install_live_account_basis import rebuild
        old=copy.deepcopy(self.anchor)
        old['equity']['base_date']='20261102'
        old['equity']['position'][0].update(entry=120.,entry_raw=120.)
        self.prices['X']['adjusted']['2026-11-02']=119.
        result=rebuild(old,self.prices,self.calendar,'2026-11-04')
        self.assertAlmostEqual(result['equity']['stats']['strategy'],144/119-1)
        self.assertEqual(old['equity']['position'][0]['entry'],120)

    def test_source_identity_and_duplicate_dates(self):
        body={'rc':0,'data':{'code':'X','market':105,'klines':['2026-11-04,1,2,3,1,1,1,1,1,1,1']}}
        self.assertEqual(parse_daily(body,'X',105),{'2026-11-04':2})
        with self.assertRaises(ValueError):parse_daily(body,'Y',105)
        body['data']['klines']*=2
        with self.assertRaises(ValueError):parse_daily(body,'X',105)

    def test_yahoo_warrant_alias_uses_canonical_symbol_and_rejects_underlying(self):
        self.assertEqual(yahoo_code('SKYD_WS'),'SKYD-WT')
        self.assertEqual(yahoo_code('BRK.B'),'BRK-B')
        stamp=int(dt.datetime(2026,12,4,21,tzinfo=dt.timezone.utc).timestamp())
        payload={'chart':{'result':[{'meta':{'symbol':'SKYD-WT'},'timestamp':[stamp],
            'indicators':{'quote':[{'close':[2.2]}],
                          'adjclose':[{'adjclose':[2.2]}]}}]}}
        raw,adjusted=parse_daily_yahoo(payload,'SKYD_WS','2026-12-04','2026-12-04')
        self.assertEqual(raw,{'2026-12-04':2.2})
        self.assertEqual(adjusted,raw)
        payload['chart']['result'][0]['meta']['symbol']='SKYD'
        with self.assertRaisesRegex(ValueError,'Yahoo source identity mismatch'):
            parse_daily_yahoo(payload,'SKYD_WS','2026-12-04','2026-12-04')

    def test_yahoo_fetch_requests_warrant_with_real_vendor_symbol(self):
        stamp=int(dt.datetime(2026,12,4,21,tzinfo=dt.timezone.utc).timestamp())
        payload={'chart':{'result':[{'meta':{'symbol':'SKYD-WT'},'timestamp':[stamp],
            'indicators':{'quote':[{'close':[2.2]}],
                          'adjclose':[{'adjclose':[2.2]}]}}]}}
        response=MagicMock();response.json.return_value=payload;response.url='https://example/SKYD-WT'
        with patch('live_strategy.requests.get',return_value=response) as get:
            result=fetch_daily_yahoo('SKYD_WS','2026-12-04','2026-12-04')
        self.assertIn('/SKYD-WT?',get.call_args.args[0])
        self.assertNotIn('SKYD_WS',get.call_args.args[0])
        self.assertEqual(result['raw'],{'2026-12-04':2.2})

    def test_yahoo_jina_channel_unwraps_markdown_json(self):
        stamp=int(dt.datetime(2026,12,4,21,tzinfo=dt.timezone.utc).timestamp())
        payload={'chart':{'result':[{'meta':{'symbol':'SPY'},'timestamp':[stamp],
            'indicators':{'quote':[{'close':[500.]}],
                          'adjclose':[{'adjclose':[499.]}]}}]}}
        response=MagicMock();response.json.side_effect=ValueError('not json')
        response.text='Title: test\n\nMarkdown Content:\n'+json.dumps(payload)
        response.url='https://r.jina.ai/https://query1.finance.yahoo.com/v8/finance/chart/SPY'
        channels=(('jina','https://r.jina.ai/https://query1.finance.yahoo.com/v8/finance/chart/%s'),)
        with patch('live_strategy.YAHOO_CHANNELS',channels),patch('live_strategy.requests.get',return_value=response):
            result=fetch_daily_yahoo('SPY','2026-12-04','2026-12-04')
        self.assertEqual(result['adjusted'],{'2026-12-04':499.})

    def test_resilient_fetch_uses_yahoo_after_primary_failure(self):
        data={'raw':{'2026-12-04':1.},'adjusted':{'2026-12-04':1.},'provider':'yahoo'}
        with patch('live_strategy.fetch_daily',side_effect=requests.ConnectionError('down')), \
             patch('live_strategy.fetch_daily_yahoo',return_value=data) as yahoo:
            result=fetch_daily_resilient('SPY',106,'2026-12-04','2026-12-04')
        self.assertIs(result,data);yahoo.assert_called_once()
        self.assertIn('eastmoney',result['fallback_reason'])

    def test_all_daily_sources_failing_remains_fail_closed(self):
        with patch('live_strategy.fetch_daily',side_effect=requests.ConnectionError('down')), \
             patch('live_strategy.fetch_daily_yahoo',side_effect=RuntimeError('down')), \
             self.assertRaisesRegex(RuntimeError,'All daily sources unavailable'):
            fetch_daily_resilient('SPY',106,'2026-12-04','2026-12-04')

    def test_resilient_fetch_does_not_hide_schema_corruption(self):
        with patch('live_strategy.fetch_daily',side_effect=ValueError('Unexpected daily source schema')), \
             patch('live_strategy.fetch_daily_yahoo') as yahoo:
            with self.assertRaisesRegex(ValueError,'Unexpected daily source schema'):
                fetch_daily_resilient('SPY',106,'2026-12-04','2026-12-04')
        yahoo.assert_not_called()


class AdjustmentCrossCheckTests(unittest.TestCase):
    def setUp(self):
        self.raw={'2026-11-02':120.,'2026-11-03':132.,'2026-11-04':144.}
        self.source={'raw':dict(self.raw),
                     'adjusted':{'2026-11-02':120.,'2026-11-03':131.773,'2026-11-04':143.752}}
        self.alt={'raw':dict(self.raw),'adjusted':dict(self.raw),
                  'evidence':{'yahoo':{'payload':{'chart':{'result':[{'events':{}}]}}}}}

    def test_independent_source_clears_a_normalization_jump_without_corporate_action(self):
        with patch('live_strategy.fetch_daily_yahoo',return_value=self.alt):
            reconcile_unreviewed_adjustments({'X':self.source},{'intraday':False},['X'],{})
        self.assertEqual(self.source['adjusted'],self.raw)
        self.assertEqual(self.source['evidence']['adjustment_cross_check']['repaired_dates'],
                         ['2026-11-03'])

    def test_corporate_event_or_raw_mismatch_keeps_fail_closed_behavior(self):
        for kind in ('event','raw'):
            source=copy.deepcopy(self.source);alt=copy.deepcopy(self.alt)
            if kind=='event':
                alt['evidence']['yahoo']['payload']['chart']['result'][0]['events']={
                    'dividends':{'2026-11-03':{'amount':1.}}}
            else:alt['raw']['2026-11-03']=140.
            with self.subTest(kind=kind),patch('live_strategy.fetch_daily_yahoo',return_value=alt):
                reconcile_unreviewed_adjustments({'X':source},{'intraday':False},['X'],{})
            self.assertNotIn('adjustment_cross_check',source.get('evidence',{}))


class ResultPublicationTests(unittest.TestCase):
    def test_existing_online_paired_prices_need_no_external_fetch(self):
        body={'raw':{'2026-11-02':120.,'2026-11-03':132.,'2026-11-04':144.},
              'adjusted':{'2026-11-02':120.,'2026-11-03':132.,'2026-11-04':144.}}
        connection=MagicMock();cursor=connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value=[('X',body,sha(body))]
        q={'session':'2026-11-04','previous_session':'2026-11-03','intraday':False}
        with patch('live_strategy.db_sources.db',return_value=connection),patch('live_strategy.requests.get') as get:
            result=online_prices(['X'],'2026-11-02',q)
        self.assertEqual(result['X']['raw']['2026-11-04'],144)
        self.assertAlmostEqual(result['X']['adjusted']['2026-11-04'],1.2)
        get.assert_not_called()

    def test_overlapping_online_contexts_allow_small_cross_source_price_drift(self):
        first={'raw':{'2026-11-02':120.,'2026-11-03':132.,'2026-11-04':144.},
               'adjusted':{'2026-11-02':120.,'2026-11-03':132.,'2026-11-04':144.},
               'normalized':{'2026-11-02':1.,'2026-11-03':1.1,'2026-11-04':1.2}}
        second={'raw':{'2026-11-03':132.05,'2026-11-04':144.10},
                'adjusted':{'2026-11-03':132.05,'2026-11-04':144.10},
                'normalized':{'2026-11-03':1.1004166666666667,
                              '2026-11-04':1.2008333333333333}}
        connection=MagicMock();cursor=connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value=[('X',first,sha(first)),('X',second,sha(second))]
        q={'session':'2026-11-04','previous_session':'2026-11-03','intraday':False}
        with patch('live_strategy.db_sources.db',return_value=connection),patch('live_strategy.requests.get') as get:
            result=online_prices(['X'],'2026-11-02',q)
        self.assertEqual(result['X']['raw']['2026-11-04'],144.10)
        self.assertAlmostEqual(result['X']['adjusted']['2026-11-04'],1.2)
        self.assertEqual(result['X']['evidence']['online_context_sha256'],[sha(first),sha(second)])
        get.assert_not_called()

    def test_new_online_context_dates_inherit_the_sealed_adjustment_scale(self):
        first={'raw':{'2026-11-02':120.,'2026-11-03':132.,'2026-11-04':144.},
               'adjusted':{'2026-11-02':120.,'2026-11-03':132.,'2026-11-04':144.},
               'normalized':{'2026-11-02':1.,'2026-11-03':1.1,'2026-11-04':1.2}}
        second={'raw':{'2026-11-03':132.,'2026-11-04':144.,'2026-11-05':156.},
                'adjusted':{'2026-11-03':132.,'2026-11-04':144.,'2026-11-05':156.},
                'normalized':{'2026-11-03':2.2,'2026-11-04':2.4,'2026-11-05':2.6}}
        connection=MagicMock();cursor=connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value=[('X',first,sha(first)),('X',second,sha(second))]
        q={'session':'2026-11-05','previous_session':'2026-11-04','intraday':False}
        with patch('live_strategy.db_sources.db',return_value=connection):
            result=online_prices(['X'],'2026-11-02',q)
        self.assertEqual(result['X']['adjusted'],{'2026-11-02':1.,'2026-11-03':1.1,
                                                 '2026-11-04':1.2,'2026-11-05':1.3})

    def test_overlapping_online_contexts_still_reject_material_price_changes(self):
        first={'raw':{'2026-11-02':120.,'2026-11-03':132.,'2026-11-04':144.},
               'adjusted':{'2026-11-02':120.,'2026-11-03':132.,'2026-11-04':144.}}
        second={'raw':{'2026-11-03':140.,'2026-11-04':144.},
                'adjusted':{'2026-11-03':140.,'2026-11-04':144.}}
        connection=MagicMock();cursor=connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value=[('X',first,sha(first)),('X',second,sha(second))]
        q={'session':'2026-11-04','previous_session':'2026-11-03','intraday':False}
        with patch('live_strategy.db_sources.db',return_value=connection), \
                self.assertRaisesRegex(ValueError,'Previously sealed native price changed: X 2026-11-03'):
            online_prices(['X'],'2026-11-02',q)

    def test_transient_source_disconnect_retries_but_does_not_swallow_permanent_failure(self):
        response=MagicMock();response.json.return_value={'rc':0,'data':{'code':'X','market':105,
            'klines':['2026-11-04,1,2,3,1,1,1,1,1,1,1']}}
        with patch('live_strategy.requests.get',side_effect=[requests.ConnectionError('disconnect'),response,response]) as get, \
                patch('live_strategy.time.sleep'):
            self.assertEqual(fetch_daily('X',105,'2026-11-04','2026-11-04')['raw']['2026-11-04'],2)
            self.assertEqual(get.call_count,3)
        with patch('live_strategy.requests.get',side_effect=requests.ConnectionError('offline')), \
                patch('live_strategy.time.sleep'),self.assertRaises(requests.ConnectionError):
            fetch_daily('X',105,'2026-11-04','2026-11-04')

    def test_quote_race_cannot_commit_any_financial_result(self):
        connection=MagicMock();cursor=connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value=('newer',)
        with patch('live_strategy.db_sources.db',return_value=connection),self.assertRaises(RuntimeError):
            store('A','equity',{'version':'expected'}, {}, {})
        connection.commit.assert_not_called()
        self.assertEqual(cursor.execute.call_count,1)
        connection.close.assert_called_once()

    def test_intraday_updates_current_but_only_closing_results_are_archived(self):
        for intraday,expected_writes in ((True,1),(False,2)):
            connection=MagicMock();cursor=connection.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value=('current',)
            with patch('live_strategy.db_sources.db',return_value=connection):
                store('A','preview',{'version':'current','ts':'2026-11-04T21:00:00Z','intraday':intraday},
                      {'top':[]},{'calculator_sha256':'test'})
            self.assertEqual(cursor.execute.call_count,1+expected_writes)
            connection.commit.assert_called_once()


if __name__=='__main__':unittest.main()
