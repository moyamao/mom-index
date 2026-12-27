import json
import os
import unittest
from unittest.mock import Mock, patch

from analyzer.index_calculator import compute_sector_index
from analyzer.llm_analyzer import analyze_all
from analyzer.platform_trends import build_platform_trends
from analyzer import forward_r2
from runtime_config import R2_VERSION


def response(owner, emotion, **values):
    payload = dict(owner=owner, emotion=emotion, **values)
    result = Mock()
    result.json.return_value = {"choices": [{"message": {"content": json.dumps(payload)}}]}
    return result


class XhsRelevanceTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {
            "MOM_INDEX_CONFIG_FILE": os.devnull, "MOM_INDEX_LLM_PROFILE": "mini-14b",
            "MOM_INDEX_LLM_ENABLED": "1", "MOM_INDEX_LLM_MODE": "all",
            "MOM_INDEX_LLM_MODEL": "mini.gguf", "MOM_INDEX_LLM_REQUEST_INTERVAL_SECONDS": "0",
            "QWEN_BASE_URL": "http://127.0.0.1:8080", "MOM_INDEX_LLM_RESPONSE_FORMAT": "json_schema",
        }, clear=True)
        env.start()
        self.addCleanup(env.stop)

    @patch("analyzer.llm_sentiment.requests.post")
    def test_one_call_per_note_and_only_relevant_opinions_participate(self, post):
        notes = [
            dict(id="1", title="不敢看了", content="QQQ跌麻了", platform="xiaohongshu", keyword="纳指ETF"),
            dict(id="2", title="黄金ETF涨了", platform="xiaohongshu"),
            dict(id="3", title="今天好开心", platform="xhs"),
            dict(id="4", title="纳斯达克交易所公告", platform="xiaohongshu"),
            dict(id="5", title="我长期定投QQQ", platform="xiaohongshu"),
            dict(id="6", title="纳指又创新高了，开心", platform="xiaohongshu"),
            dict(id="7", title="纳指跌得我睡不着了", platform="xiaohongshu"),
        ]
        post.side_effect = [
            response("author", "negative"), response("unrelated", "skip"),
            response("none", "skip"), response("market", "skip"), response("none", "neutral"),
            response("author", "positive"), response("author", "negative"),
        ]
        with patch("analyzer.llm_analyzer.analyze_post", side_effect=AssertionError("legacy rules")):
            results = analyze_all({"nasdaq": notes}, production=True)["nasdaq"]
        self.assertEqual(post.call_count, len(notes))
        request = post.call_args_list[0].kwargs["json"]
        self.assertEqual(request["response_format"], forward_r2.GENERATION["response_format"])
        self.assertIn("只谈其他板块", request["messages"][0]["content"])
        user = json.loads(request["messages"][1]["content"])
        self.assertIn("纳斯达克", user["sector"])
        self.assertIn("纳指ETF", user["sector"])
        self.assertEqual(user["analysis_text"], "不敢看了 QQQ跌麻了")
        by_id = {r.post_id: r for r in results}
        self.assertIn("无关", by_id["2"].reasoning)
        for r in (by_id["2"], by_id["3"]):
            self.assertEqual((r.sentiment_label, r.sentiment_source), ("skip", "llm"))
            self.assertEqual((r.intent, r.position_status), ("unknown", "unknown"))
        index = compute_sector_index(results)
        self.assertEqual(index["index"], -25)
        details = index["details"]
        self.assertEqual((details["opinion_posts"], details["skipped_posts"]), (4, 3))
        self.assertEqual(details["llm_profile"]["sentiment"], dict(negative=2, neutral=1, positive=1))
        self.assertNotIn("intent", details["llm_profile"])
        self.assertNotIn("position", details["llm_profile"])
        self.assertFalse(compute_sector_index([by_id["2"]])["details"]["llm_profile"]["has_sentiment_data"])
        from pipeline import _build_post_detail_dataset
        exported = _build_post_detail_dataset({"nasdaq": notes}, {"nasdaq": results})
        item = next(x for x in exported["items"] if x["post_id"] == "1")
        self.assertEqual((item["owner"], item["emotion"]), ("author", "negative"))
        self.assertNotIn("intent", item)
        self.assertNotIn("position_status", item)

    @patch("analyzer.llm_sentiment.requests.post")
    def test_invalid_r2_never_becomes_a_valid_vote(self, post):
        post.side_effect = [response("market", "positive"), response("author", "skip"),
                            response("author", "positive", intent="buy")]
        result, = analyze_all({"gold": [dict(id="1", title="大涨", platform="xhs")]},
                              production=True)["gold"]
        self.assertEqual(result.sentiment_source, "llm_failed")
        self.assertEqual(post.call_count, 3)
        self.assertFalse(compute_sector_index([result])["details"]["llm_profile"]["has_sentiment_data"])

    @patch("analyzer.llm_sentiment.requests.post")
    def test_other_platforms_use_native_r2_without_xhs_specific_instructions(self, post):
        post.return_value = response("author", "positive")
        result, = analyze_all({"gold": [dict(id="1", title="黄金涨了", platform="weibo")]},
                              production=True)["gold"]
        self.assertEqual(result.sentiment_source, "llm")
        self.assertEqual(post.call_args.kwargs["json"]["messages"][0], forward_r2.SYSTEM)
        self.assertEqual(result.prompt_version, R2_VERSION)

    def test_platform_counts_directions_and_does_not_compare_against_legacy(self):
        row = dict(analysis_profile="mini-14b", analysis_engine="llm", sector="gold",
                   platform="xiaohongshu", post_datetime="2026-12-26 12:00:00", content_type="opinion",
                   prompt_version=R2_VERSION, sentiment_score=1, sentiment_label="positive", post_id="1")
        data = build_platform_trends([row, dict(row, post_id="2", sentiment_score=0, sentiment_label="neutral"),
                                      dict(row, post_id="3", prompt_version="v6", intent="buy",
                                           post_datetime="2026-12-25 12:00:00")])
        daily = next(x for x in data["series"] if x["period"] == "daily")["records"][-1]
        self.assertEqual(daily["sentiment_mean"], 50)
        self.assertEqual(daily["directions"], dict(positive=1, negative=0, neutral=1))
        self.assertIsNone(daily["change"])
        self.assertNotIn("buy_count", daily)

    def test_platform_all_skip_cannot_fall_back_to_an_older_method(self):
        old = dict(analysis_profile="mini-14b", analysis_engine="llm", sector="gold", post_id="1",
                   platform="xiaohongshu", post_datetime="2026-12-26 12:00:00", content_type="opinion",
                   prompt_version="v6", sentiment_score=0.8, intent="buy")
        skipped = dict(old, post_id="2", prompt_version=R2_VERSION, content_type="spam", sentiment_label="skip")
        self.assertEqual(build_platform_trends([old, skipped])["series"], [])
