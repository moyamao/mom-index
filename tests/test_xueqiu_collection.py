"""Offline checks for the Xueqiu API and browser collection paths."""
import io
import os
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, MagicMock, patch

import keyword_config

# Prevent a regression in import-time loading from opening a real DB connection.
with patch.object(keyword_config, "get_keywords", side_effect=AssertionError("eager keyword load")):
    from collectors import xueqiu_collector as collector
    from collectors import xueqiu_playwright as pw


class XueqiuCollectionTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        self.session = self.root / "profile"
        self.output = self.root / "posts.json"
        self.log = stack.enter_context(redirect_stdout(io.StringIO()))
        stack.enter_context(patch.dict(os.environ, {
            "MOM_INDEX_CONFIG_FILE": os.devnull,
            "XUEQIU_SOURCE_MODE": "auto",
            "XUEQIU_COOKIE": "demo=fresh",
            "XUEQIU_SESSION_DIR": str(self.session),
            "XUEQIU_PAGES": "1",
        }, clear=True))
        stack.enter_context(patch.object(collector, "DATA_DIR", str(self.root)))
        stack.enter_context(patch.object(collector, "OUTPUT_FILE", str(self.output)))
        self.keywords = stack.enter_context(patch.object(
            keyword_config, "get_keywords", return_value={"sector": ["a", "b"]},
        ))
        self.http = stack.enter_context(patch.object(collector.requests, "Session")).return_value
        stack.enter_context(patch.object(pw, "async_playwright"))
        stack.enter_context(patch.object(pw._ad, "sleep_like_human"))
        stack.enter_context(patch.object(pw.asyncio, "sleep", new_callable=AsyncMock))
        self.browser = AsyncMock()
        self.launch = stack.enter_context(patch.object(
            pw, "_launch_persistent_context", return_value=self.browser,
        ))

    def test_config_cookie_uses_temporary_profile_even_when_session_exists(self):
        self.session.mkdir()
        os.environ["XUEQIU_COOKIE"] = " "
        with patch.object(collector, "_read_ini_xueqiu_config", return_value={"cookie": "demo=updated="}), \
                patch.object(pw, "_search_xueqiu_on_page", return_value=[{"id": "1"}]):
            self.assertEqual(collector.search_xueqiu("a"), [{"id": "1"}])
        profile = Path(self.launch.await_args.args[1])
        self.assertNotEqual(profile, self.session)
        self.assertFalse(profile.exists())
        self.assertTrue(self.session.is_dir())
        self.browser.cookies.assert_not_awaited()
        self.browser.add_cookies.assert_awaited_once_with([
            {"name": "demo", "value": "updated=", "domain": ".xueqiu.com", "path": "/"},
        ])
        self.browser.close.assert_awaited_once()
        self.http.get.assert_not_called()
        self.keywords.assert_not_called()

    def test_session_only_search_does_not_inject_cookies(self):
        self.session.mkdir()
        del os.environ["XUEQIU_COOKIE"]
        with patch.object(pw, "_search_xueqiu_on_page", return_value=[{"id": "1"}]):
            self.assertTrue(collector.search_xueqiu("a"))
        self.assertEqual(self.launch.await_args.args[1], str(self.session))
        self.browser.add_cookies.assert_not_awaited()
        self.http.get.assert_not_called()

    def test_injection_failure_stops_before_navigation_and_hides_exception(self):
        self.session.mkdir()
        self.browser.add_cookies.side_effect = ValueError("sensitive")
        with self.assertRaisesRegex(pw.XueqiuAccessError, "注入失败") as caught:
            collector.search_xueqiu("a")
        self.assertNotIn("sensitive", str(caught.exception) + self.log.getvalue())
        self.browser.new_page.assert_not_awaited()
        self.browser.close.assert_awaited_once()
        self.http.get.assert_not_called()

    def test_verification_and_login_stop_auto_without_fallback(self):
        self.session.mkdir()
        page = self.browser.new_page.return_value
        page.goto.return_value = None
        page.locator = MagicMock()
        page.locator.return_value.first.count = AsyncMock(return_value=0)
        page.url = "https://xueqiu.com/k?q=sensitive"
        with patch.object(pw, "_switch_to_latest_sort", return_value=(False, "未识别")):
            for html, reason in (("访问验证 请按住滑块", "访问验证"), ("手机号登录 密码登录", "登录")):
                with self.subTest(reason=reason):
                    page.content.return_value = html + " sensitive"
                    with self.assertRaisesRegex(pw.XueqiuAccessError, reason) as caught:
                        collector.search_xueqiu("a")
                    self.assertNotIn("sensitive", str(caught.exception) + self.log.getvalue())
        self.http.get.assert_not_called()

    def test_api_access_denied_stops_without_switching_endpoint_or_browser(self):
        for response in (MagicMock(status_code=429), MagicMock(status_code=200)):
            response.text = "<html>访问验证 sensitive</html>"
            response.json.side_effect = ValueError("sensitive")
            self.http.get.reset_mock()
            self.http.get.side_effect = [MagicMock(status_code=200), response]
            with self.assertRaises(pw.XueqiuAccessError) as caught:
                collector.collect_all()
            self.assertNotIn("sensitive", str(caught.exception) + self.log.getvalue())
            self.assertEqual(self.http.get.call_count, 2)
            self.launch.assert_not_awaited()

    def test_api_success_uses_env_cookie_and_needs_no_keyword_lookup(self):
        response = MagicMock(status_code=200)
        response.json.return_value = {"list": [{"id": 1, "text": "sample a"}]}
        self.http.get.side_effect = [MagicMock(status_code=200), response]
        with patch.object(collector, "_read_ini_xueqiu_config", return_value={"cookie": "demo=old"}):
            self.assertEqual(collector.search_xueqiu("a")[0]["id"], "1")
        self.assertEqual(self.http.get.call_args.kwargs["headers"]["Cookie"], "demo=fresh")
        self.keywords.assert_not_called()
        self.launch.assert_not_awaited()

    def test_empty_api_and_failed_page_keep_both_reasons(self):
        response = MagicMock(status_code=200)
        response.json.return_value = {"list": []}
        self.http.get.return_value = response
        with patch.object(pw, "_search_xueqiu_on_page", side_effect=pw.XueqiuError("未确认排序")):
            with self.assertRaisesRegex(pw.XueqiuError, "api.*未返回.*playwright.*未确认排序"):
                collector.search_xueqiu("a")

    def test_all_api_failures_keep_both_causes_and_preserve_previous_output(self):
        os.environ["XUEQIU_SOURCE_MODE"] = "api"
        self.output.write_text("previous")
        response = MagicMock(status_code=200)
        response.json.return_value = {"error_description": "sensitive", "error_code": 123}
        self.http.get.side_effect = [MagicMock(status_code=200), response, OSError("sensitive")] * 2
        with self.assertRaisesRegex(pw.XueqiuError, "code=123.*OSError") as caught:
            collector.collect_all()
        self.assertNotIn("sensitive", str(caught.exception) + self.log.getvalue())
        self.assertEqual(self.output.read_text(), "previous")
        self.keywords.assert_called_once_with()

    def test_browser_batch_empty_raises_and_preserves_previous_output(self):
        os.environ["XUEQIU_SOURCE_MODE"] = "playwright"
        self.output.write_text("previous")
        with patch.object(pw, "_search_xueqiu_on_page", side_effect=pw.XueqiuError("未确认排序")):
            with self.assertRaisesRegex(pw.XueqiuError, "未确认排序"):
                collector.collect_all()
        self.assertEqual(self.output.read_text(), "previous")
        self.browser.add_cookies.assert_awaited_once()
        self.browser.close.assert_awaited_once()

    def test_browser_batch_reuses_context_and_keeps_partial_success(self):
        os.environ["XUEQIU_SOURCE_MODE"] = "playwright"
        posts = [{"id": "1"}, {"id": "1"}]
        with patch.object(pw, "_search_xueqiu_on_page", side_effect=[OSError("sensitive"), posts]):
            self.assertEqual(collector.collect_all(), {"sector": [{"id": "1"}]})
        self.assertNotIn("sensitive", self.log.getvalue())
        self.browser.add_cookies.assert_awaited_once()
        self.browser.close.assert_awaited_once()
        self.keywords.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
