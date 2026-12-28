import io
import os
import unittest
from contextlib import redirect_stdout, ExitStack
from datetime import datetime
from unittest.mock import patch

from scripts import retry_xueqiu
from analyzer.llm_analyzer import AnalysisResult
import pipeline


def post(n, when="2026-12-22 12:00:00"):
    return {"id": str(n), "title": f"存储芯片观点 {n}", "platform": "xueqiu",
            "published_at": when, "content": "不应打印到试采日志"}


class RetryXueqiuTest(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.log = self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.stack.enter_context(patch.dict(os.environ, {"MOM_INDEX_CONFIG_FILE": os.devnull,
            "MOM_INDEX_RUNTIME_ROLE": "collector", "MOM_INDEX_ALLOW_COLLECTION": "1"}, clear=True))
        self.stack.enter_context(patch.object(retry_xueqiu, "xueqiu_enabled", return_value=True))

    def test_probe_only_no_analysis_or_post_text(self):
        with patch.object(retry_xueqiu, "search_xueqiu", return_value=[post(1)]) as search, \
                patch.object(pipeline, "run_pipeline") as run:
            retry_xueqiu.main(["--check"])
            search.assert_called_once_with("海力士")
            run.assert_not_called()
        self.assertIn("最新发帖时间", self.log.getvalue())
        self.assertNotIn(post(1)["content"], self.log.getvalue())

    def test_empty_or_blocked_probe_fails_and_analyst_never_collects(self):
        with patch.object(retry_xueqiu, "search_xueqiu", return_value=[]) as search:
            with self.assertRaisesRegex(SystemExit, "未返回"):
                retry_xueqiu.main(["--check"])
            search.side_effect = retry_xueqiu.XueqiuError("访问受限")
            with self.assertRaisesRegex(SystemExit, "访问受限"):
                retry_xueqiu.main(["--check"])
            os.environ["MOM_INDEX_RUNTIME_ROLE"] = "analyst"
            with self.assertRaisesRegex(SystemExit, "未授权"):
                retry_xueqiu.main(["--check"])
            self.assertEqual(search.call_count, 2)

    def test_date_filter_does_not_hide_older_hits_when_today_is_busy(self):
        batch = {"storage": [post(n) for n in range(22)] + [post(30, "2026-12-15 00:00:01"),
                 post(31, "2026-12-14 23:59:59"), post(32, "2026-12-23 12:00:00")]}
        filtered, _ = pipeline._filter_recent_posts(batch, datetime(2026,12,22,14), supplement_days=7)
        self.assertEqual(len(filtered["storage"]), 23)
        self.assertEqual(filtered["storage"][-1]["id"], "30")

    def stub(self, name, **kw):
        return self.stack.enter_context(patch.object(pipeline, name, **kw))

    def test_collect_only_pending_xueqiu_no_site_overwrite_or_unrelated_platforms(self):
        self.stub("beijing_now", return_value=datetime(2026,12,22,15))
        self.stub("mysql_enabled", return_value=True)
        self.stub("xueqiu_enabled", return_value=True)
        self.stub("collect_xueqiu", return_value={"storage":[post(1), post(2)]})
        others = [self.stub(name) for name in ["collect_weibo","collect_xhs","collect_wechat",
                 "fetch_latest_collection_today","add_record","get_dashboard_data"]]
        pending = {"storage":[post(2)]}
        filt = self.stub("filter_posts_pending_analysis", return_value=(pending,
            {"pending":1,"already_analyzed":1,"duplicates":0}))
        local = self.stub("local_llm_for_analysis")
        analyze = self.stub("analyze_all", return_value={"storage":[AnalysisResult(
            "2","存储芯片观点 2","xueqiu","storage",sentiment_source="llm")]})
        save = self.stub("persist_pipeline_run",return_value=120)
        self.stack.enter_context(patch("storage.collection_health.fetch_collection_health",return_value={}))
        retry_xueqiu.main(["--collect", "--days", "7"])
        analyze.assert_called_once_with(pending, production=True)
        self.assertEqual(filt.call_args.args[1], "mini-14b")
        self.assertEqual(save.call_args.args[0], pending)
        self.assertEqual(save.call_args.args[3]["collection_scope"], "xueqiu")
        self.assertIn("2026-12-22", self.log.getvalue())
        filt.return_value = ({"storage":[]},{"pending":0,"already_analyzed":2,"duplicates":0})
        retry_xueqiu.main(["--collect"])
        save.assert_called_once()
        local.assert_called_once()
        for fn in others:
            fn.assert_not_called()

    def test_empty_supplement_stops_before_model_or_write(self):
        self.stub("mysql_enabled", return_value=True)
        self.stub("xueqiu_enabled", return_value=True)
        self.stub("collect_xueqiu", return_value={"gold":[]})
        run = self.stub("local_llm_for_analysis")
        save = self.stub("persist_pipeline_run")
        with self.assertRaisesRegex(SystemExit, "没有返回帖子"):
            retry_xueqiu.main(["--collect"])
        run.assert_not_called()
        save.assert_not_called()
