"""test_closing_reconcile.py — 收盘价独立源交叉复核的回归测试。

覆盖 live_strategy.reconcile_closing_prices 的安全边界：
单源污染可自愈、双源不吻合/独立源不可达/盘中一律不放宽 fail-closed。
"""
import unittest
from unittest.mock import patch

import live_strategy as ls

SESSION = "2026-11-06"
QUOTES = {
    "session": SESSION,
    "previous_session": "2026-11-05",
    "intraday": False,
    "quotes": {"NEM": {"p": 120.91}, "SPY": {"p": 735.29}},
}

YAHOO_OK = {
    "raw": {"2026-11-06": 120.91000366210938},
    "adjusted": {"2026-11-06": 120.91000366210938},
}


def prices():
    return {
        "NEM": {
            "raw": {"2026-11-05": 119.71, SESSION: 118.00},
            "adjusted": {"2026-11-05": 119.71, SESSION: 118.00},
            "evidence": {"online_context_sha256": ["sealed"]},
        },
        "SPY": {
            "raw": {SESSION: 735.29},
            "adjusted": {SESSION: 735.29},
        },
    }


class ClosingReconcileTest(unittest.TestCase):

    @patch.object(ls, "fetch_daily_yahoo", return_value=YAHOO_OK)
    def test_single_source_pollution_is_repaired_with_evidence(self, _fetch):
        p, notes = ls.reconcile_closing_prices(prices(), QUOTES, ["NEM", "SPY"])
        self.assertTrue(ls.close_enough(p["NEM"]["raw"][SESSION], 120.91))
        self.assertEqual(p["NEM"]["evidence"]["closing_cross_check"]["source"], "yahoo")
        self.assertEqual(p["NEM"]["raw"]["2026-11-05"], 119.71)   # 历史封存证据不动
        self.assertEqual(p["NEM"]["evidence"]["online_context_sha256"], ["sealed"])
        self.assertEqual(p["SPY"]["raw"][SESSION], 735.29)         # 未分歧的标的零改动
        self.assertEqual(len(notes), 1)

    @patch.object(ls, "fetch_daily_yahoo",
                  return_value={"raw": {SESSION: 999.0}, "adjusted": {}})
    def test_both_sources_disagree_keeps_original_for_fail_closed(self, _fetch):
        p, notes = ls.reconcile_closing_prices(prices(), QUOTES, ["NEM"])
        self.assertEqual(p["NEM"]["raw"][SESSION], 118.00)
        self.assertIn("未获佐证", notes[0])
        self.assertIn("更接近主源", notes[0])

    @patch.object(ls, "fetch_daily_yahoo",
                  return_value={"raw": {SESSION: 120.93}, "adjusted": {SESSION: 120.93}})
    def test_vendor_drift_confirms_the_sealed_snapshot_value(self, _fetch):
        p, notes = ls.reconcile_closing_prices(prices(), QUOTES, ["NEM"])
        self.assertEqual(p["NEM"]["raw"][SESSION], 120.91)
        self.assertEqual(p["NEM"]["adjusted"][SESSION], 120.91)
        self.assertEqual(p["NEM"]["evidence"]["closing_cross_check"]["verified"], 120.93)
        self.assertEqual(len(notes), 1)

    @patch.object(ls, "fetch_daily_yahoo", side_effect=RuntimeError("offline"))
    def test_unreachable_independent_source_keeps_original(self, _fetch):
        p, notes = ls.reconcile_closing_prices(prices(), QUOTES, ["NEM"])
        self.assertEqual(p["NEM"]["raw"][SESSION], 118.00)
        self.assertIn("独立源不可达", notes[0])

    @patch.object(ls, "fetch_daily_yahoo", return_value=YAHOO_OK)
    def test_intraday_never_touches_prices(self, fetch):
        intraday = dict(QUOTES, intraday=True)
        p, notes = ls.reconcile_closing_prices(prices(), intraday, ["NEM"])
        self.assertEqual(p["NEM"]["raw"][SESSION], 118.00)
        self.assertEqual(notes, [])
        fetch.assert_not_called()

    @patch.object(ls, "fetch_daily_yahoo", return_value=YAHOO_OK)
    def test_adjusted_ratio_is_preserved(self, _fetch):
        original = prices()
        original["NEM"]["adjusted"][SESSION] = 118.00 * 0.9   # 主源复权比例 0.9
        p, _ = ls.reconcile_closing_prices(original, QUOTES, ["NEM"])
        self.assertAlmostEqual(p["NEM"]["adjusted"][SESSION] / p["NEM"]["raw"][SESSION],
                               0.9, places=6)


class ProvisionalSnapshotTest(unittest.TestCase):
    """2026-12-18：收盘 cron 21:01 读到的快照是临时收盘价，两家日线已是正式值。"""

    def fixture(self):
        quotes = dict(QUOTES, quotes={"NEM": {"p": 807.995}})
        table = prices()
        table["NEM"]["raw"][SESSION] = table["NEM"]["adjusted"][SESSION] = 806.37
        return quotes, table

    def test_yahoo_closer_to_the_primary_vetoes_the_snapshot(self):
        quotes, table = self.fixture()
        yahoo = {"raw": {SESSION: 806.4}, "adjusted": {}}
        with patch.object(ls, "fetch_daily_yahoo", return_value=yahoo),              patch.object(ls, "fetch_daily", return_value=yahoo) as primary:
            p, notes = ls.reconcile_closing_prices(table, quotes, ["NEM"], {"NEM": 106})
        self.assertEqual(p["NEM"]["raw"][SESSION], 806.37)
        self.assertNotIn("closing_cross_check", p["NEM"]["evidence"])
        self.assertIn("更接近主源", notes[0])
        primary.assert_not_called()

    def test_fresh_primary_revision_confirms_the_snapshot_when_yahoo_has_no_bar(self):
        quotes, table = self.fixture()
        revised = {"raw": {SESSION: 807.995}, "adjusted": {}}
        with patch.object(ls, "fetch_daily_yahoo", return_value={"raw": {}, "adjusted": {}}),              patch.object(ls, "fetch_daily", return_value=revised):
            p, notes = ls.reconcile_closing_prices(table, quotes, ["NEM"], {"NEM": 106})
        self.assertEqual(p["NEM"]["raw"][SESSION], 807.995)
        check = p["NEM"]["evidence"]["closing_cross_check"]
        self.assertEqual((check["source"], check["primary"], check["verified"]), ("eastmoney", 806.37, 807.995))
        self.assertEqual(p["NEM"]["adjusted"][SESSION], 807.995)

    def test_unchanged_primary_and_missing_yahoo_bar_leave_the_original(self):
        quotes, table = self.fixture()
        unchanged = {"raw": {SESSION: 806.37}, "adjusted": {}}
        with patch.object(ls, "fetch_daily_yahoo", return_value={"raw": {}, "adjusted": {}}),              patch.object(ls, "fetch_daily", return_value=unchanged):
            p, notes = ls.reconcile_closing_prices(table, quotes, ["NEM"], {"NEM": 106})
        self.assertEqual(p["NEM"]["raw"][SESSION], 806.37)
        self.assertIn("主源复核仍为 806.3700", notes[0])


if __name__ == "__main__":
    unittest.main()
