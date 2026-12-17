import contextlib
import datetime as dt
import io
import json
import os
import sqlite3
import unittest
from unittest.mock import patch

import live_quotes as live
import e2e_check
from market_calendar import Calendar, fingerprint
from research.install_exchange_calendar import CALENDAR


def fields(date='Nov 02 04:00PM EST',year='2026'):
    result = ['name','110','10','unused','10','0','0','0','0','0','10']+['']*19
    result[25] = date; result[26] = '100'; result[29] = year
    return result


class LiveQuoteTests(unittest.TestCase):
    now = dt.datetime(2026,11,3,12,tzinfo=dt.timezone.utc)

    def test_old_component_cannot_hide_behind_a_fresh_benchmark_after_close(self):
        with self.assertRaisesRegex(ValueError,'Incomplete same-session quote coverage'):
            live.build_snapshot(['SPY','A'],{'gb_spy':fields(),'gb_a':fields('Nov 02 03:00PM EST')},7,self.now)

    def test_intraday_deadline_uses_the_oldest_valid_component(self):
        now=dt.datetime(2026,11,3,16,tzinfo=dt.timezone.utc)
        payload,_=live.build_snapshot(['SPY','A'],
            {'gb_spy':fields('Nov 03 10:59AM EST'),'gb_a':fields('Nov 03 10:45AM EST')},7,now)
        self.assertEqual(payload['fresh_until'],'2026-11-03T16:05:00+00:00')

    def setUp(self):
        loader=patch.object(live.market_calendar,'load',return_value=Calendar(CALENDAR,fingerprint(CALENDAR)))
        loader.start();self.addCleanup(loader.stop)

    def test_online_probe_checks_database_quotes_instead_of_deployment_files(self):
        cfg = '{"url":"https://example.supabase.co","key":"public-test-key"}'
        payload = {'ok':True,'quotes':{'SPY':{'p':100}}}
        from unittest.mock import MagicMock
        response = MagicMock();response.json.return_value=[{'payload':payload}]
        with patch.object(e2e_check,'get',return_value=(200,cfg)) as static, \
             patch.object(e2e_check.requests,'get',return_value=response) as online:
            self.assertEqual(e2e_check.data('quotes.json'),payload)
        static.assert_called_once_with('data/cloud.json')
        self.assertIn('/rest/v1/live_quote_snapshot',online.call_args.args[0])

    def test_online_probe_cannot_pass_when_database_is_unavailable(self):
        cfg = '{"url":"https://example.supabase.co","key":"public-test-key"}'
        with patch.object(e2e_check,'get',return_value=(200,cfg)) as static, \
             patch.object(e2e_check.requests,'get',side_effect=RuntimeError('offline')), \
             patch.object(e2e_check,'fails',[]) as failures:
            self.assertIsNone(e2e_check.data('quotes.json'))
            self.assertEqual(len(failures),1)
        static.assert_called_once_with('data/cloud.json')

    def test_automated_publication_uses_the_existing_secret_without_a_local_password_file(self):
        expected = object()
        with patch.dict(os.environ,{'SUPABASE_DB_PASSWORD':'test-environment-secret'}), \
             patch.object(live.db_sources.io,'open',side_effect=AssertionError('No local credential file in Actions')), \
             patch.object(live.db_sources.psycopg2,'connect',return_value=expected) as connect:
            self.assertIs(live.db_sources.db(),expected)
        self.assertEqual(connect.call_args.kwargs['password'],'test-environment-secret')

    def test_collect_reports_each_stage_before_it_can_hang(self):
        # 2026-12-10：一次采集卡死 14 分钟，日志里没有任何进度，查不出卡在哪。
        expected=object();log=io.StringIO()
        with patch.object(live,'universe',return_value=(['SPY','A'],{})) as universe, \
             patch.object(live.quotes,'sina_batch',return_value={'gb_spy':fields()}), \
             patch.object(live.quotes,'fetch_fx',return_value=7), \
             patch.object(live,'repair_quotes',return_value={}) as repair, \
             patch.object(live,'build_snapshot',return_value=expected) as build, \
             contextlib.redirect_stderr(log):
            self.assertIs(live.collect(self.now),expected)
        universe.assert_called_once_with(self.now)
        self.assertEqual(build.call_args.args[0],['SPY','A'])
        stages=[json.loads(line)['stage'] for line in log.getvalue().splitlines()]
        self.assertEqual(stages,['universe','source_quotes','repair'])
        self.assertTrue(all('elapsed_seconds' in json.loads(line) for line in log.getvalue().splitlines()))

    def test_source_time_controls_snapshot_not_fetch_time(self):
        payload,sha = live.build_snapshot(['SPY','A'],{'gb_spy':fields(),'gb_a':fields()},7,self.now)
        self.assertEqual(payload['ts'],'2026-11-02T21:00:00Z')
        self.assertEqual(payload['ts_local'],'2026-11-03 05:00')
        self.assertEqual(payload['session'],'2026-11-02')
        self.assertEqual(payload['fresh_until'],'2026-11-03T14:50:00+00:00')
        self.assertFalse(payload['intraday'])
        self.assertEqual(payload['version'],sha)

    def test_rejects_wrong_dst_future_and_missing_source_time(self):
        for row in (fields('Nov 02 04:00PM EDT'),fields('Nov 03 04:00PM EST'),
                    fields(''),fields(year='2025')):
            with self.subTest(row=row[25]),self.assertRaises(ValueError):
                live.build_snapshot(['SPY'],{'gb_spy':row},7,self.now)

    def test_partial_cross_session_and_missing_fx_cannot_publish(self):
        for raw,fx in (({'gb_spy':fields()},7),
                       ({'gb_spy':fields(),'gb_a':fields('Oct 30 04:00PM EDT')},7),
                       ({'gb_spy':fields(),'gb_a':fields()},None)):
            with self.subTest(fx=fx),self.assertRaises(ValueError):
                live.build_snapshot(['SPY','A'],raw,fx,self.now)

    def test_intraday_benchmark_must_be_current_and_within_delay_limit(self):
        now = self.now.replace(hour=16)
        for row in (fields(),fields('Nov 03 10:00AM EST')):
            with self.assertRaises(ValueError):
                live.build_snapshot(['SPY'],{'gb_spy':row},7,now)
        payload,sha = live.build_snapshot(['SPY'],{'gb_spy':fields('Nov 03 10:50AM EST')},7,now)
        self.assertTrue(payload['intraday'])

    def test_online_universe_does_not_read_local_files_or_use_inactive_members(self):
        members = {str(i) for i in range(500)}
        with patch.object(live.db_ref,'load_market_reference',return_value=(members,{},'verified-reference')) as reader, \
                patch.object(live,'held_symbols',return_value={'STILL_HELD'}):
            actual,reference = live.universe(self.now)
        reader.assert_called_once_with('2026-11-03')
        self.assertEqual(reference,{'as_of':'2026-11-03','version':'verified-reference'})
        self.assertNotIn('OLD',actual)
        self.assertIn('SPY',actual)
        self.assertIn('STILL_HELD',actual)
        with patch.object(live.db_ref,'load_market_reference',side_effect=RuntimeError('offline')):
            with self.assertRaisesRegex(RuntimeError,'offline'):
                live.universe(self.now)


class FakeCursor:
    def __init__(self,fetch=(),rowcount=0,results=None):
        self.queue=list(fetch);self.rowcount=rowcount;self.results=results or {};self.statements=[]
    def __enter__(self):return self
    def __exit__(self,*args):return None
    def execute(self,statement,params=()):
        self.statements.append((statement,params));self.result=self.results.get(statement)
    def fetchone(self):return self.queue.pop(0) if self.queue else self.result


class FakeConnection:
    def __init__(self,cursor):self.cursor=lambda:cursor
    def close(self):pass
    def __enter__(self):return self
    def __exit__(self,*args):return None


class SealedClosingSnapshotTests(unittest.TestCase):
    """A late-delivered closing cron (2026-12-16 ran at 01:47 UTC) must not
    replace a close that every strategy result was already computed on."""
    def database(self,results,session='2026-12-16',intraday='false'):
        db=sqlite3.connect(':memory:')
        db.execute('create table live_quote_snapshot(singleton,evidence_sha256,payload)')
        db.execute('create table live_strategy_current(quote_version)')
        db.execute('insert into live_quote_snapshot values(1,?,?)',
                   ('v1',json.dumps({'session':session,'intraday':intraday})))
        db.executemany('insert into live_strategy_current values(?)',[(v,) for v in results])
        return db

    def sealed(self,db,session='2026-12-16'):
        row=db.execute('select ('+live.sealed_closing_clause('?')+') is true'
                       ' from live_quote_snapshot where singleton',(session,)).fetchone()
        return bool(row and row[0])

    def test_only_a_fully_accepted_close_of_the_same_session_is_final(self):
        for results,stored,intraday,requested,expected in (
                (['v1','v1','v1','v1'],'2026-12-16','false','2026-12-16',True),
                (['v1'],'2026-12-16','false','2026-12-16',True),
                # 2026-12-17: equity still refused the after-hours snapshot while
                # the preview had been computed on it; the morning recovery must
                # still be allowed to replace it.
                (['v1','v1','v0','v0'],'2026-12-16','false','2026-12-16',False),
                (['v1','v1','v1','v0'],'2026-12-16','false','2026-12-16',False),
                ([],'2026-12-16','false','2026-12-16',False),
                (['v1','v1','v1','v1'],'2026-12-16','false','2026-12-17',False),
                (['v1','v1','v1','v1'],'2026-12-16','true','2026-12-16',False)):
            with self.subTest(results=results,stored=stored,intraday=intraday,requested=requested):
                self.assertEqual(self.sealed(self.database(results,stored,intraday),requested),expected)

    def test_closing_only_collection_skips_a_sealed_session(self):
        for value,expected in (((True,),True),((False,),False),((None,),False),(None,False)):
            with self.subTest(value=value):
                cursor=FakeCursor(fetch=[value])
                with patch.object(live.db_sources,'db',return_value=FakeConnection(cursor)) as connect:
                    self.assertEqual(live.close_already_calculated('2026-12-16'),expected)
                self.assertEqual(connect.call_count,1)

    def publish_with(self,changed):
        cursor=FakeCursor(rowcount=changed,results={
            'select evidence_sha256 from v_market_calendar':('cal',),
            'select source_as_of,evidence_sha256 from live_quote_snapshot where singleton':
                (dt.datetime(2026,12,16,21,17,tzinfo=dt.timezone.utc),'sealed' if not changed else 'new')})
        payload={'ts':'2026-12-16T21:17:00Z','calendar_sha256':'cal','session':'2026-12-16','count':1}
        output=io.StringIO()
        with patch.object(live.db_sources,'db',return_value=FakeConnection(cursor)), \
             patch('sys.stdout',new=output):
            result=live.publish(payload,'new',dt.datetime.now(dt.timezone.utc))
        return result,cursor.statements,output.getvalue()

    def test_every_write_path_carries_the_seal_and_reports_a_refused_overwrite(self):
        for changed in (0,1):
            with self.subTest(changed=changed):
                result,statements,log=self.publish_with(changed)
                self.assertEqual(result,bool(changed))
                upsert=[s for s in statements if 'insert into live_quote_snapshot' in s[0]]
                self.assertEqual(len(upsert),1)
                self.assertIn('and not ('+live.sealed_closing_clause('%s')+')',upsert[0][0])
                self.assertEqual(upsert[0][1][-1],'2026-12-16')
                self.assertEqual('closing_snapshot_sealed' in log,not changed)


if __name__=='__main__':
    unittest.main()
