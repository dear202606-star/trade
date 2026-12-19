#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""展示输出对账（净值/预览落后自动重算）回归测试。"""
from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import reconcile_outputs as ro

NOW = dt.datetime.fromisoformat("2026-11-10T22:00:00+00:00")


class EvaluateTests(unittest.TestCase):
    close = {"session": "2026-11-10", "version": "current", "intraday": False}
    live = {**close, "intraday": True, "ts": "2026-11-10T21:55:00Z",
            "fresh_until": "2026-11-10T22:15:00Z"}
    current = {key: {"quote_version": "current"} for key in ro.OUTPUT_KEYS[1:]}

    def test_any_variant_or_kind_lagging_requires_recompute(self):
        for key in self.current:
            with self.subTest(key=key):
                got = ro.evaluate(self.close, {**self.current, key: {"quote_version": "old"}}, NOW)
                self.assertTrue(got["need_recompute"])
                self.assertIn(key, got["reason"])

    def test_matching_results_are_clean(self):
        for quote in [self.close, self.live]:
            self.assertFalse(ro.evaluate(quote, self.current, NOW)["need_recompute"])

    def test_intraday_quote_never_recomputes_results(self):
        self.assertFalse(ro.evaluate(self.live, {}, NOW)["need_recompute"])
        self.assertFalse(ro.evaluate(self.live, {}, NOW + dt.timedelta(minutes=15))["need_recompute"])

    def test_intraday_quote_of_closed_session_requires_recompute(self):
        stuck = {**self.live, "ts": "2026-11-10T20:55:00Z"}
        after = NOW + dt.timedelta(minutes=31)
        with patch.object(ro, "closed_session_passed", return_value=True):
            self.assertTrue(ro.evaluate(stuck, {}, after)["need_recompute"])

    def test_intraday_quote_of_live_session_still_waits(self):
        with patch.object(ro, "closed_session_passed", return_value=False):
            self.assertFalse(ro.evaluate(self.live, {}, NOW + dt.timedelta(hours=5))["need_recompute"])

    def test_closed_session_needs_settlement_grace_and_matching_session(self):
        tuesday = {"session": "2026-11-10"}
        self.assertFalse(ro.closed_session_passed(tuesday, dt.datetime.fromisoformat("2026-11-10T22:29:00+00:00")))
        self.assertTrue(ro.closed_session_passed(tuesday, dt.datetime.fromisoformat("2026-11-10T22:30:00+00:00")))
        self.assertFalse(ro.closed_session_passed({"session": "2026-11-11"},
                                                  dt.datetime.fromisoformat("2026-11-11T15:00:00+00:00")))
        self.assertFalse(ro.closed_session_passed({}, NOW))
        with patch("trading_window.load_calendar", side_effect=OSError("no calendar")):
            self.assertFalse(ro.closed_session_passed(tuesday, dt.datetime.fromisoformat("2026-11-10T23:00:00+00:00")))

    def test_missing_quotes_session_never_recomputes(self):
        self.assertFalse(ro.evaluate({}, self.current, NOW)["need_recompute"])


class DispatchGuardTests(unittest.TestCase):
    def test_in_flight_blocks(self):
        allowed, why = ro.dispatch_allowed([{"status": "in_progress"}], NOW)
        self.assertFalse(allowed)
        self.assertIn("在途", why)

    def test_cooldown_blocks(self):
        runs = [{"status": "completed", "createdAt": "2026-11-10T21:50:00Z"}]
        self.assertIn("冷却", ro.dispatch_allowed(runs, NOW)[1])

    def test_daily_cap_blocks_endless_retry(self):
        runs = [{"status": "completed", "createdAt": "2026-11-10T%02d:00:00Z" % h}
                for h in (1, 3, 5, 7, 9, 11, 13)]
        self.assertIn("上限", ro.dispatch_allowed(runs, NOW)[1])

    def test_yesterday_runs_do_not_consume_todays_cap(self):
        runs = [{"status": "completed", "createdAt": "2026-11-09T%02d:00:00Z" % h}
                for h in (1, 3, 5, 7, 9, 11, 13)]
        self.assertTrue(ro.dispatch_allowed(runs, NOW)[0])

    def test_clean_history_allows(self):
        self.assertTrue(ro.dispatch_allowed([], NOW)[0])

    def test_relayed_runs_do_not_consume_cooldown_or_cap(self):
        relayed = {"status": "completed", "createdAt": "2026-11-10T21:50:00Z",
                   "displayTitle": "在线净值与动态排名 · quotes"}
        self.assertTrue(ro.dispatch_allowed([relayed], NOW)[0])
        cap = [{**relayed, "createdAt": "2026-11-10T%02d:00:00Z" % h}
               for h in (1, 3, 5, 7, 9, 11, 13)]
        self.assertTrue(ro.dispatch_allowed(cap, NOW)[0])
        self.assertFalse(ro.dispatch_allowed(
            [{**relayed, "status": "in_progress"}], NOW)[0])

    def test_unmarked_runs_still_consume_cooldown(self):
        self.assertFalse(ro.dispatch_allowed(
            [{"status": "completed", "createdAt": "2026-11-10T21:50:00Z"}], NOW)[0])

    def test_missing_history_defaults_to_allow(self):
        self.assertTrue(ro.dispatch_allowed(None, NOW)[0])


class FailOpenTests(unittest.TestCase):
    def test_unreachable_turso_never_fails_pipeline(self):
        with patch.object(ro, "read_outputs", side_effect=RuntimeError("503")), \
             tempfile.TemporaryDirectory() as d:
            out = Path(d) / "out.txt"
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(out)}), \
                 patch("sys.argv", ["reconcile_outputs.py", "--gate"]):
                self.assertEqual(ro.main(), 0)
            text = out.read_text(encoding="utf-8")
            self.assertIn("need_recompute=False", text)
            self.assertIn("dispatch_allowed=False", text)
            self.assertIn("source=unavailable", text)

    def test_gate_writes_actionable_outputs(self):
        with tempfile.TemporaryDirectory() as d:
            q, p = Path(d) / "q.json", Path(d) / "p.json"
            q.write_text(json.dumps(EvaluateTests.close),
                         encoding="utf-8")
            p.write_text(json.dumps({"session": "2026-11-06"}), encoding="utf-8")
            out = Path(d) / "out.txt"
            with patch.object(ro, "_recent_runs", return_value=[]), \
                 patch.dict(os.environ, {"GITHUB_OUTPUT": str(out)}), \
                 patch("sys.argv", ["reconcile_outputs.py", "--gate",
                                    "--quotes-json", str(q), "--preview-json", str(p)]):
                self.assertEqual(ro.main(), 0)
            text = out.read_text(encoding="utf-8")
            self.assertIn("need_recompute=True", text)
            self.assertIn("dispatch_allowed=True", text)
            self.assertIn("target_session=2026-11-10", text)


class WorkflowContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parent / ".github" / "workflows"
        cls.reconcile = (root / "reconcile.yml").read_text(encoding="utf-8")
        cls.strategy = (root / "live-strategy.yml").read_text(encoding="utf-8")

    def test_reconcile_runs_output_check_and_dispatches_recompute(self):
        self.assertIn("reconcile_outputs.py --gate", self.reconcile)
        self.assertIn("derived.outputs.dispatch_allowed == 'true'", self.reconcile)
        self.assertIn("gh workflow run live-strategy.yml", self.reconcile)

    def test_recompute_never_runs_in_parallel_with_backfill(self):
        """本轮已派发补采时不再重算，避免两写主库。"""
        self.assertIn("steps.check.outputs.dispatch_allowed != 'true'", self.reconcile)

    def test_strategy_publishes_once_after_both_calculations(self):
        self.assertEqual(self.strategy.count("db-sync.yml"), 2)  # comment and command
        self.assertIn("needs: [equity, ranking]", self.strategy)
        self.assertIn("needs.equity.result == 'success' && needs.ranking.result == 'success'", self.strategy)

    def test_dispatched_snapshot_relays_to_strategy(self):
        root = Path(__file__).resolve().parent / ".github" / "workflows"
        quotes = (root / "quotes.yml").read_text(encoding="utf-8")
        self.assertIn('gh workflow run live-strategy.yml -f source=quotes', quotes)
        self.assertIn('github.event_name == \'workflow_dispatch\'', quotes)
        self.assertIn("inputs.source == 'quotes'", self.strategy)

    def test_site_review_failure_survives_errexit(self):
        self.assertIn('RC=0; OUT=$(python3 watchdog_site_check.py 2>&1) || RC=$?', self.reconcile)

    def test_settlement_review_is_bounded_to_exchange_close(self):
        self.assertIn("收盘结算复核（结果持续落后时按节奏重采收盘快照）", self.reconcile)
        self.assertIn("steps.derived.outputs.recollect != ''", self.reconcile)
        self.assertIn('AS_OF: ${{ steps.derived.outputs.recollect }}', self.reconcile)
        self.assertIn("-f critical=true", self.reconcile)
        # 已派发收盘重采的这一拍不再直接重算：采集成功会接力重算，避免两条链同时写。
        self.assertIn("steps.derived.outputs.recollect == ''", self.reconcile)


if __name__ == "__main__":
    unittest.main()
