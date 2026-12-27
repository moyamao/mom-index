import unittest
from unittest.mock import AsyncMock, Mock, patch

from keyword_config import DEFAULT_KEYWORDS

with patch("keyword_config.get_keywords", return_value=DEFAULT_KEYWORDS):
    from collectors import xhs_playwright as xhs


class XhsCollectionTest(unittest.IsolatedAsyncioTestCase):
    async def test_slow_panel_and_reopen_do_not_repeat_sort_click(self):
        page = AsyncMock(url="https://www.xiaohongshu.com/search_result")
        page.content.return_value = "搜索结果"
        page.evaluate.side_effect = [
            "no_filter", "opened", "no_panel", "clicked", "opened", "unconfirmed", "selected",
        ]
        with patch.object(xhs.asyncio, "sleep", new_callable=AsyncMock):
            self.assertTrue(await xhs._switch_to_latest_sort(page))
        args = [call.args[1] for call in page.evaluate.await_args_list]
        self.assertFalse(args[2]["open"])
        self.assertEqual(args[4], {"open": True, "choose": False})
        self.assertEqual(args[-1], {"open": False, "choose": False})

    async def test_unconfirmed_sort_and_home_feed_are_rejected(self):
        page = AsyncMock(url="https://www.xiaohongshu.com/explore")
        page.content.return_value = "首页"
        with patch.object(xhs.asyncio, "sleep", new_callable=AsyncMock):
            for state in ("no_filter", "no_option", "unconfirmed", "selected"):
                page.evaluate.return_value = state
                self.assertFalse(await xhs._switch_to_latest_sort(page))

    async def test_blank_detail_tab_is_kept_across_keywords(self):
        search, detail, spare = [Mock(url="about:blank", close=AsyncMock()) for _ in range(3)]
        for page in (search, detail, spare):
            page.is_closed.return_value = False
        await xhs._close_extra_blank_pages(Mock(pages=[search, detail, spare]), search, detail)
        search.close.assert_not_awaited()
        detail.close.assert_not_awaited()
        spare.close.assert_awaited_once()

    async def test_fallback_rechecks_latest_before_reading_results(self):
        page = AsyncMock(url="https://www.xiaohongshu.com/search_result")
        page.content.return_value = "搜索结果"
        with patch.object(xhs.asyncio, "sleep", new_callable=AsyncMock), \
             patch.object(xhs, "_debug_dump_dir", return_value=None), \
             patch.object(xhs, "_navigate_via_search_ui", new_callable=AsyncMock), \
             patch.object(xhs, "_switch_to_latest_sort", side_effect=[True, False]) as sort, \
             patch.object(xhs, "_extract_posts_from_dom", return_value=[]) as extract, \
             patch.object(xhs, "_extract_posts_from_html", return_value=[]):
            self.assertEqual(await xhs._search_xhs_on_page(page, "纳指ETF"), [])
        self.assertEqual(sort.await_count, 2)
        extract.assert_awaited_once()
