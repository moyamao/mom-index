import unittest
from unittest.mock import AsyncMock, Mock, patch

from keyword_config import DEFAULT_KEYWORDS

with patch("keyword_config.get_keywords", return_value=DEFAULT_KEYWORDS):
    from collectors import xhs_playwright as xhs


class XhsCollectionTest(unittest.IsolatedAsyncioTestCase):
    async def test_zero_literal_keyword_matches_do_not_discard_the_page(self):
        page = AsyncMock(url="https://www.xiaohongshu.com/search_result")
        page.content.return_value = "搜索结果"
        notes = [{"id": str(i), "title": title, "url": f"/explore/{i}"} for i, title in enumerate(
            ("亏", "QQQ还能买吗", "美股跌麻了", "不敢看了", "今天又绿了", "定投第100天", "买菜", "")
        )]
        with patch.object(xhs.asyncio, "sleep", new_callable=AsyncMock), \
             patch.object(xhs, "_debug_dump_dir", return_value=None), \
             patch.object(xhs, "_wait_for_verification", return_value=False), \
             patch.object(xhs, "_switch_to_latest_sort", return_value=True), \
             patch.object(xhs, "_extract_posts_from_dom", return_value=notes), \
             patch.object(xhs, "_fetch_full_text_enabled", return_value=True), \
             patch.object(xhs, "_detail_fetch_limit", return_value=8), \
             patch.object(xhs, "_extract_xhs_detail_post", return_value={"content": "纳指跌麻了"}) as detail:
            found = await xhs._search_xhs_on_page(page, "纳指ETF", detail_page=AsyncMock())
        self.assertEqual(detail.await_count, 8)
        self.assertEqual(len(xhs.clean_xhs_notes(found)), 8)
        self.assertEqual(found[-1]["content"], "纳指跌麻了")

    def test_clean_only_garbage_and_duplicates_across_keywords(self):
        notes = [
            {"id": "1", "title": "日常", "keyword": "纳指ETF"},
            {"id": "1", "title": "日常", "keyword": "美股定投", "content": "又加了QQQ"},
            {"id": "2", "title": "3分钟前", "content": "崩了"},
            {"id": "3", "title": "今日分享"},
            {"id": "4", "title": "亏"},
            {"id": "5", "title": "", "content": "QQQ"},
            {"title": "   "}, {"title": "昨天 17:11"}, {"title": "加载中…"},
            {"title": "2小时前", "content": "展开全文"}, {"title": "。。。"},
        ]
        kept = xhs.clean_xhs_notes(notes)
        self.assertEqual([note["id"] for note in kept], ["1", "2", "3", "4", "5"])
        self.assertEqual(kept[0]["content"], "又加了QQQ")

    def test_html_fallback_preserves_note_identity_and_chinese_text(self):
        html = '[{"note_id":"a","display_title":""},{"note_id":"b","display_title":"不敢看了"}]'
        notes = xhs._extract_posts_from_html(html, "纳指ETF", 8)
        self.assertEqual([(n["id"], n["title"]) for n in notes], [("a", ""), ("b", "不敢看了")])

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
