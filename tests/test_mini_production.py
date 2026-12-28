import json
import os
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch

from analyzer.llm_analyzer import analyze_all
from analyzer.model_privacy import PrivateEndpointError
from runtime_config import PRODUCTION_PROFILE, R2_VERSION
from scripts import web_server
from storage import mysql_store


class ProductionAnalysisTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {
            "MOM_INDEX_CONFIG_FILE": os.devnull, "MOM_INDEX_LLM_PROFILE": "mini-14b",
            "MOM_INDEX_LLM_ENABLED": "1", "MOM_INDEX_LLM_MODE": "uncertain",
            "MOM_INDEX_LLM_MODEL": "mini.gguf", "MOM_INDEX_LLM_MAX_POSTS_PER_RUN": "1",
            "MOM_INDEX_LLM_REQUEST_INTERVAL_SECONDS": "0", "QWEN_BASE_URL": "http://127.0.0.1:8080",
        }, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.posts = {"gold": [{"id": str(i), "platform": "weibo", "title": text}
                               for i, text in enumerate(["真的很开心", "定期报告公告发布"])]}

    @patch("analyzer.llm_sentiment.requests.post")
    def test_all_new_posts_use_one_local_judgment_each_even_above_legacy_budget(self, post):
        verdict = dict(owner="none", emotion="neutral")
        post.return_value.json.return_value = {"choices": [{"message": {"content": json.dumps(verdict)}}]}
        results = analyze_all(self.posts, production=True)["gold"]
        self.assertEqual(post.call_count, 2)
        for call in post.call_args_list:
            self.assertEqual(call.args[0], "http://127.0.0.1:8080/v1/chat/completions")
            self.assertFalse(call.kwargs["allow_redirects"])
            self.assertEqual(call.kwargs["proxies"]["all"], "")
            self.assertEqual(call.kwargs["json"]["model"], "mini.gguf")
            schema = call.kwargs["json"]["response_format"]["json_schema"]["schema"]
            self.assertEqual(schema["required"], ["owner", "emotion"])
        self.assertEqual([(r.analysis_profile, r.sentiment_source) for r in results],
                         [(PRODUCTION_PROFILE, "llm")] * 2)

    @patch("analyzer.llm_sentiment.requests.post")
    def test_wrong_profile_cloud_or_disabled_stops_before_post(self, post):
        for name, value, error in (
            ("MOM_INDEX_LLM_PROFILE", "macbook-27b", RuntimeError),
            ("MOM_INDEX_LLM_PROFILE", "local-consensus-cloud", RuntimeError),
            ("MOM_INDEX_LLM_ENABLED", "0", RuntimeError),
            ("MOM_INDEX_LLM_MODE", "off", RuntimeError),
            ("QWEN_BASE_URL", "https://cloud.example", PrivateEndpointError),
        ):
            with self.subTest(name=name, value=value), patch.dict(os.environ, {name: value}):
                with self.assertRaises(error):
                    analyze_all(self.posts, production=True)
        post.assert_not_called()

    @patch("analyzer.llm_sentiment.requests.post")
    def test_failed_request_retries_only_same_mini_and_remains_failed(self, post):
        post.return_value.json.return_value = {"choices": []}
        results = analyze_all({"gold": self.posts["gold"][:1]}, production=True)["gold"]
        self.assertEqual(post.call_count, 3)
        self.assertEqual({x.args[0] for x in post.call_args_list}, {"http://127.0.0.1:8080/v1/chat/completions"})
        self.assertEqual(results[0].sentiment_source, "llm_failed")


class ProductionReportTest(unittest.TestCase):
    def setUp(self):
        def patched(name, value):
            mock = patch.object(mysql_store, name, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)
        conn = MagicMock()
        patched("mysql_enabled", True)
        patched("_connect", conn)
        patched("_ensure_tables", None)
        self.cur = conn.cursor.return_value.__enter__.return_value
        self.item = dict(platform="weibo", sector="gold", post_id="a", keyword="黄金",
                         analysis_profile="mini-14b", analysis_engine="llm", model_name="/dir/mini.gguf",
                         prompt_version="v6", content_type="opinion", sentiment_score=.8, sentiment_confidence=1,
                         post_datetime=datetime(2026, 12, 20, 13), created_at=datetime(2026, 12, 21),
                         intent="neutral", level="资讯帖", raw_json='{"keyword":"黄金"}')

    def test_one_profile_and_latest_success_shared_by_all_charts(self):
        vote = dict(self.item, prompt_version=R2_VERSION, sentiment_label="positive", sentiment_confidence=0)
        self.cur.fetchall.return_value = [
            self.item, dict(vote, analysis_engine="llm_failed"), vote,
            dict(vote, sentiment_label="negative"), dict(vote, post_id="b", content_type="news", keyword="金价"),
            dict(self.item, post_id="older", post_datetime=datetime(2026, 12, 19, 10)),
        ]
        with patch("storage.collection_health.fetch_collection_health", return_value={}), \
             patch.object(web_server, "list_sector_records", return_value=[]), \
             patch.object(mysql_store, "fetch_production_summary", return_value={}), \
             patch("post_time.beijing_now", return_value=datetime(2026, 12, 21)):
            data = web_server._dashboard_payload()
        self.cur.execute.assert_called_once()
        sql, args = self.cur.execute.call_args.args
        self.assertIn("a.analysis_profile=%s", sql)
        self.assertIn("a.analysis_engine='llm'", sql)
        self.assertIn("a.prompt_version=%s", sql)
        self.assertEqual(args[:2], ("mini-14b", R2_VERSION))
        self.assertEqual(data["sentiment_version"], R2_VERSION)
        self.assertEqual(len(data["model_daily_snapshots"][PRODUCTION_PROFILE]), 1)
        self.assertNotIn("model_comparison", data)
        self.assertEqual(data["latest"]["sectors"]["gold"]["index"], 100)
        self.assertEqual(data["keyword_history"]["gold"]["weekly"]["黄金"][0]["index"], 100)
        self.assertEqual(data["keyword_history"]["gold"]["daily"]["金价"], [])
        self.assertEqual(data["platform_sentiment_trends"]["series"][0]["records"][0]["sentiment_mean"], 100)

    def test_summary_uses_last_success_even_after_failure_and_reports_version(self):
        self.cur.fetchone.return_value = {"n": 4}
        self.cur.fetchall.return_value = [
            dict(self.item, analysis_engine="llm_failed"), self.item,
            dict(self.item, post_id="b", analysis_engine="llm_failed"),
            dict(self.item, post_id="c", analysis_engine="insufficient"),
            dict(self.item, post_id="d", prompt_version="v4", created_at=datetime(2026, 9, 13)),
        ]
        summary = mysql_store.fetch_production_summary()
        self.assertEqual(self.cur.execute.call_args.args[1], ("mini-14b",))
        self.assertEqual((summary["mini_done"], summary["mini_failed"], summary["mini_insufficient"]), (2,1,1))
        self.assertEqual((summary["model_name"], summary["prompt_version"]), ("mini.gguf", "v6"))
        self.assertTrue(summary["older_versions"])
        self.assertEqual(summary["version_since"], "2026-12-21")

    def test_latest_post_day_and_details_both_require_successful_mini(self):
        self.cur.fetchone.return_value = self.item
        self.cur.fetchall.return_value = [self.item, dict(self.item, sentiment_score=-1)]
        data = mysql_store.fetch_post_model_comparison()
        for call in self.cur.execute.call_args_list:
            self.assertIn("a.analysis_profile=%s AND a.analysis_engine='llm'", call.args[0])
            self.assertEqual(call.args[1][0], "mini-14b")
        self.assertEqual(data["profiles"], ["mini-14b"])
        self.assertEqual([a["sentiment_score"] for a in data["items"][0]["analyses"]], [.8])

    def test_r2_detail_and_dashboard_read_back_native_output(self):
        self.cur.fetchone.return_value = self.item
        self.cur.fetchall.return_value = [
            dict(self.item, prompt_version=R2_VERSION, level="author", sentiment_label="positive",
                 sentiment_score=1, sentiment_confidence=0),
            dict(self.item, post_id="b", prompt_version=R2_VERSION, level="none", sentiment_label="neutral",
                 sentiment_score=0, sentiment_confidence=0),
            dict(self.item, post_id="c", prompt_version=R2_VERSION, level="unrelated", sentiment_label="skip",
                 content_type="spam", sentiment_score=0, sentiment_confidence=0),
        ]
        details = mysql_store.fetch_post_model_comparison()
        analysis = details["items"][0]["analyses"][0]
        self.assertEqual((analysis["owner"], analysis["emotion"]), ("author", "positive"))
        self.assertNotIn("intent", analysis)
        self.assertNotIn("position_status", analysis)
        rows = mysql_store.fetch_production_rows()
        self.assertIn("a.prompt_version", self.cur.execute.call_args.args[0])
        card = mysql_store.build_model_daily_snapshots(rows)[PRODUCTION_PROFILE][0]["sectors"]["gold"]
        self.assertEqual(card["index"], 50)
        self.assertTrue(card["details"]["llm_profile"]["direction_only"])
        history = mysql_store.build_keyword_history(rows)["gold"]
        for period in ("daily", "weekly"):
            record, = history[period]["黄金"]
            self.assertTrue(record["direction_only"])
            self.assertEqual((record["post_count"], record["index"]), (2, 50))
