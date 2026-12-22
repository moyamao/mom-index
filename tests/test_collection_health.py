import unittest
from datetime import datetime
from unittest.mock import patch

from storage.collection_health import build_collection_health, fetch_collection_health, health_for_day


class CollectionHealthTest(unittest.TestCase):
    def test_merges_runs_and_deduplicates_by_platform_and_report_day(self):
        first = dict(run_id=1, run_at=datetime(2026, 11, 30, 23, 55))
        retry = dict(run_id=2, run_at="2026-12-01 05:59:59")
        rows = [
            dict(first, platform="xueqiu", post_id="1", sector="gold"),
            dict(first, platform="xueqiu", post_id="1", sector="silver"),
            dict(first, platform="xhs", post_id="ABC"),
            dict(retry, platform="xiaohongshu", post_id="abc"),
            dict(retry, platform="xueqiu", post_id="1"),
            dict(retry, platform="xueqiu", post_id="2", post_datetime="2026-11-18 10:00"),
            dict(retry, platform="weibo", post_id="1", is_mock="false"),
            dict(run_id=3, run_at="2026-12-01 06:00:00", platform="weibo", post_id="1"),
        ]
        health = build_collection_health(iter(rows))
        self.assertEqual(health_for_day(health, "2026-11-30"), {
            "counts": {"xueqiu": 2, "weibo": 1, "xiaohongshu": 1},
            "missing": [], "complete": True, "run_count": 2,
        })
        self.assertEqual(health["2026-12-01"], {
            "counts": {"xueqiu": 0, "weibo": 1, "xiaohongshu": 0},
            "missing": ["xueqiu", "xiaohongshu"], "complete": False, "run_count": 1,
        })

    def test_mock_private_and_empty_runs_are_distinct_from_no_run(self):
        run = dict(run_id=4, run_at="2026-12-02 12:00:00")
        rows = [
            dict(run, platform="wechat", post_id="1"),
            dict(run, platform="xhs", post_id="xhs_sim_gold_1"),
            dict(run, platform="xiaohongshu", post_id="2", source_mode="sample_mock"),
            dict(run, platform="weibo", post_id="3", is_mock=True),
            dict(run, platform="weibo", post_id="4", is_mock="1"),
            dict(run, platform="xueqiu", post_id="5", source_mode="模拟数据"),
            dict(run, run_id=5, platform=None, post_id=None),
        ]
        health = build_collection_health(rows)
        absent = health_for_day(health, "2026-12-03")
        self.assertEqual(absent, {
            "counts": {"xueqiu": 0, "weibo": 0, "xiaohongshu": 0},
            "missing": ["xueqiu", "weibo", "xiaohongshu"], "complete": False, "run_count": 0,
        })
        self.assertEqual(health, {"2026-12-02": dict(absent, run_count=2)})
        self.assertEqual(build_collection_health([]), {})

    def test_legacy_fingerprint_used_only_when_id_is_missing(self):
        base = dict(run_id=1, run_at="2026-12-02 12:00", platform="xhs", post_id="")
        health = build_collection_health([
            dict(base, content_key="a"), dict(base, content_key="a"),
            dict(base, content_key="b"), dict(base, post_id="3", content_key="b"),
        ])
        self.assertEqual(health["2026-12-02"]["counts"]["xiaohongshu"], 3)

    @patch("storage.mysql_store._connect")
    def test_fetch_uses_one_read_only_query_and_closes_connection(self, connect):
        conn = connect.return_value
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.__iter__.return_value = iter([
            dict(run_id=1, run_at="2026-12-02 02:00", platform=None),
        ])
        health = fetch_collection_health()
        self.assertEqual(health["2026-12-01"]["run_count"], 1)
        cursor.execute.assert_called_once()
        sql = " ".join(cursor.execute.call_args.args[0].lower().split())
        self.assertTrue(sql.startswith("select "))
        self.assertIn("from mom_index_runs", sql)
        self.assertIn("left join mom_index_posts", sql)
        self.assertNotIn("raw_json", sql)
        conn.commit.assert_not_called()
        conn.close.assert_called_once()

    @patch("storage.mysql_store._connect")
    def test_query_failure_is_not_reported_as_an_empty_history(self, connect):
        conn = connect.return_value
        conn.cursor.return_value.__enter__.return_value.execute.side_effect = RuntimeError("offline")
        with self.assertRaisesRegex(RuntimeError, "offline"):
            fetch_collection_health()
        conn.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
