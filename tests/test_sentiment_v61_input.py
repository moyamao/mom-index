import unittest

from analyzer.llm_sentiment import ANALYSIS_TEXT_VERSION, QUOTE_ONLY_TEXT, _analysis_text
from analyzer.sentiment_v61_input import INPUT_VERSION, analysis_text_v61


class SentimentV61InputTests(unittest.TestCase):
    def test_duplicate_removed_only_for_v61(self):
        self.assertNotEqual(INPUT_VERSION, ANALYSIS_TEXT_VERSION)
        for value in ("我没买。", "😭", "… - 微博"):
            with self.subTest(value=value):
                post = dict(title=value, content=value, platform="weibo", max_chars=1200)
                self.assertEqual(analysis_text_v61(**post), value)
                self.assertEqual(_analysis_text(**post), f"{value} {value}")

    def test_prefix_uses_body_spacing_and_keeps_repetition_in_body(self):
        text = analysis_text_v61(title="\t我没 买\nETF", content="我 没买 ETF，\n我 没买 ETF！",
                                 platform="xiaohongshu", max_chars=1200)
        self.assertEqual(text, "我 没买 ETF， 我 没买 ETF！")

    def test_signed_preview_uses_the_full_body(self):
        for platform, suffix in (("xueqiu", "... - 雪球"), ("weibo", "……—微博"),
                                 ("xhs", "… – 小红书"), ("xiaohongshu", "...-小红书")):
            with self.subTest(platform=platform):
                text = analysis_text_v61(title="我 看好黄金" + suffix, content="我看好 黄金？并没有！",
                                         platform=platform, max_chars=1200)
                self.assertEqual(text, "我看好 黄金？并没有！")

    def test_signed_xueqiu_summary_after_distinct_headline(self):
        body = '我认为今天的报价"涨了"，但是尚未确认反转。'
        preview = "我认为今天的报价&#34;涨了&#34;，但是... - 雪球"
        for title, expected in (("观点 仍需谨慎 " + preview, "观点 仍需谨慎 " + body),
                                ("我认为 " + preview, body), (preview, body)):
            with self.subTest(title=title):
                self.assertEqual(analysis_text_v61(title=title, content=body, platform="xueqiu",
                                                   max_chars=1200), expected)

    def test_preserve_short_or_mismatched_headline_suffix(self):
        for title in ("我并不 认为... - 雪球", "我想 认为今天会出现新的高点... - 雪球"):
            post = dict(title=title, content="认为今天不会出现新的高点，风险尚存。",
                        platform="xueqiu", max_chars=1200)
            self.assertEqual(analysis_text_v61(**post), _analysis_text(**post))

    def test_unsigned_xueqiu_summary_needs_a_long_exact_match(self):
        excerpt = "今天的行情波动很大" * 5
        for platform, length, expected in (("xueqiu", 40, True), ("xueqiu", 39, False),
                                           ("weibo", 40, False)):
            body = excerpt + "，但我没动。"
            title = "独立的标题 " + excerpt[:length]
            actual = analysis_text_v61(title=title, content=body, platform=platform, max_chars=1200)
            self.assertEqual(actual, ("独立的标题" if expected else title) + " " + body)

    def test_xueqiu_keep_column_name_and_remove_repeated_lead(self):
        lead = "资金流去了哪几个不同的方向"
        body = lead + "？我看了今天的数据。"
        for headline, expected in (("盘后观察｜" + lead, "盘后观察"),
                                   ("盘后观察｜独立判断", "盘后观察｜独立判断")):
            text = analysis_text_v61(title=headline + " " + body[:16] + "... - 雪球",
                                     content=body, platform="xueqiu", max_chars=1200)
            self.assertEqual(text, expected + " " + body)

    def test_preserves_distinct_titles_and_uncertain_matches(self):
        for title, content in (
            ("", ""), ("标题", ""), ("", "仅正文"),
            ("我不看好黄金... - 雪球", "我看好黄金，已经买了。"),
            ("我看好黄金", "我不看好黄金"),
            ("我看好黄金", "有人说我看好黄金，其实我没买。"),
            ("我看好黄金？", "我看好黄金！"),
            ("涨幅+5%", "涨幅-5%"),
            ("A股", "Ａ股"), ("ETF", "etf"),
            ("“我已买入”", "我已买入"), ("我已买入", "“我已买入”是他的话"),
            ("我看好…", "我看好黄金"), ("我看好... - 微博", "我看好黄金"),
            ("... - 雪球", "正文"), ("我看好... - 雪球 但不买", "我看好黄金"),
            ("我看好黄金，但不买", "我看好黄金"),
        ):
            with self.subTest(title=title, content=content):
                post = dict(title=title, content=content, platform="xueqiu", max_chars=1200)
                self.assertEqual(analysis_text_v61(**post), _analysis_text(**post))

    def test_xueqiu_reply_title_preserves_author_selection(self):
        for title, content, expected in (
            ("回复@甲: 还没... - 雪球", "回复@甲: 还没买 //@甲:满仓", "本次回复 还没买"),
            ("回复@甲: 我没买", "回复@甲: 我买了 //@乙:涨了", "本次回复 我没买"),
            ("回复@甲: 我没买", "回复@乙: 我没买但计划加仓", "本次回复 我没买"),
            ("回复@甲: //@甲:满仓", "回复@甲: //@甲:满仓", QUOTE_ONLY_TEXT),
        ):
            with self.subTest(title=title, content=content):
                text = analysis_text_v61(title=title, content=content, platform="xueqiu", max_chars=1200)
                self.assertEqual(text, expected)

    def test_plain_title_can_only_duplicate_an_authors_own_reply(self):
        for title, content, expected in (
            ("没买", "回复@甲: 没买 //@甲:满仓", "本次回复 没买"),
            ("没买", "回复@甲: 满仓 //@甲:没买", "没买 本次回复 满仓"),
            ("没买", "回复@甲: //@甲:没买", "没买"),
        ):
            with self.subTest(content=content):
                text = analysis_text_v61(title=title, content=content, platform="xueqiu", max_chars=1200)
                self.assertEqual(text, expected)

    def test_full_budget_applies_after_deduplication(self):
        body = "开头我说过" + "中" * 1500 + "结尾并没有买"
        for budget in (12, 80, 1200):
            with self.subTest(max_chars=budget):
                args = dict(content=body, platform="weibo", max_chars=budget)
                text = analysis_text_v61(title="开头我说过", **args)
                self.assertEqual(text, _analysis_text(title="", **args))
                self.assertEqual(len(text), budget)


if __name__ == "__main__":
    unittest.main()
