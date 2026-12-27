from datetime import date, timedelta
import unittest

from analyzer.sector_trends import add_sector_trends
from runtime_config import R2_VERSION
from scripts.web_server import _apply_latest_model_snapshot
from storage.collection_health import build_collection_health
from storage.mysql_store import build_model_daily_snapshots

MODEL = "mini-14b"


def stamp(i):
    return (date(2026, 12, 1) + timedelta(days=i)).isoformat()


def rows(i, count, score=0, confidence=1, platform="weibo", **kwargs):
    return [dict(analysis_profile=MODEL, sector="storage", platform=platform,
                 post_id=f"{i}-{n}", analysis_engine="llm", post_datetime=stamp(i),
                 content_type="opinion", sentiment_score=score, sentiment_confidence=confidence,
                 **kwargs) for n in range(count)]


def health(days=7):
    return build_collection_health([
        dict(run_id=i, run_at=stamp(i) + " 23:00:00", post_id=f"{i}-{p}", platform=p)
        for i in range(days) for p in ("weibo", "xueqiu", "xiaohongshu")
    ])


def series(items, coverage):
    snapshots = build_model_daily_snapshots(items)
    return add_sector_trends(snapshots, coverage)[MODEL]["storage"]


class SectorTrendsTest(unittest.TestCase):
    def test_r2_windows_restart_at_the_method_change(self):
        items = rows(0, 10, -.6)
        for day in range(1, 8):
            items += rows(day, 10, 1, 0, "weibo" if day % 2 else "xueqiu",
                          prompt_version=R2_VERSION, sentiment_label="positive")
        history = series(items, health(8))
        for length in (3, 7):
            key = f"trend{length}"
            self.assertIsNone(history[length - 1][key]["index"])
            self.assertIn("切换 R2", history[length - 1][key]["reason"])
            self.assertEqual(history[length][key]["index"], 100)

    def test_pool_uses_unrounded_post_weights_including_neutral_and_excluding_news(self):
        items = (rows(0, 1, -1, 0) + rows(1, 9, 0, 0.5, "xueqiu") + rows(2, 20, .75) +
                 rows(2, 50, -1, platform="xiaohongshu"))
        for item in items[-50:]:
            item["content_type"] = "news"
        snaps = build_model_daily_snapshots(items + items)
        point = add_sector_trends(snaps, health(3))[MODEL]["storage"][-1]
        self.assertEqual(point["trend3"], dict(
            index=round(100*(15-.1)/(20+4.5+.1), 1), post_count=30, platform_count=2, reason=""))
        self.assertIsNone(point["trend7"]["index"])
        self.assertEqual(snaps[MODEL][-1]["sectors"]["storage"]["details"]["trends"], point)

    def test_missing_run_or_source_stops_each_window_until_it_rolls_out(self):
        items = sum((rows(i, 12, .5, platform=("weibo" if i%2 else "xueqiu")) for i in range(7)), [])
        cov = health()
        good = series(items, cov)
        self.assertEqual(good[-1]["trend7"]["index"], 50)
        cov[stamp(1)].update(complete=False, missing=["xueqiu"])
        bad = series(items, cov)
        self.assertFalse(bad[1]["day_ok"])
        self.assertEqual(bad[1]["index"], 50)
        self.assertIn("雪球", bad[3]["trend3"]["reason"])
        self.assertEqual(bad[4]["trend3"]["index"], 50)
        self.assertIsNone(bad[-1]["trend7"]["index"])
        del cov[stamp(5)]
        self.assertIn("无采集批次", series(items, cov)[-1]["trend3"]["reason"])
        self.assertFalse(series(items, {})[-1]["day_ok"])

    def test_gaps_not_zero_or_bridged_and_no_future_leakage(self):
        items = rows(0, 18) + rows(2, 18, platform="xueqiu") + rows(3, 18, -1)
        first = series(items, health(4))
        self.assertIsNone(first[1]["index"])
        self.assertEqual(first[0]["index"], 0)
        self.assertIsNone(first[2]["trend3"]["index"])
        self.assertIn("无有效观点", first[2]["trend3"]["reason"])
        self.assertEqual(first[2], series(items[:-18], health(3))[-1])

    def test_distinct_days_sources_and_sample_thresholds(self):
        items = rows(0, 9, market_outlook="bullish") + rows(1, 10) + rows(2, 10, platform="xhs")
        records = series(items, health(3))
        self.assertFalse(records[0]["day_ok"])
        self.assertTrue(records[1]["day_ok"])
        self.assertFalse(records[1]["outlook_ok"])
        self.assertIn("30", records[-1]["trend3"]["reason"])
        items += rows(0, 1, platform="xiaohongshu", market_outlook="bullish")
        records = series(items, health(3))
        self.assertTrue(records[0]["outlook_ok"])
        self.assertEqual(records[-1]["trend3"]["index"], 0)
        self.assertEqual(records[-1]["trend3"]["platform_count"], 2)
        one = rows(0, 10) + rows(1, 10) + rows(2, 10)
        self.assertIn("平台", series(one, health(3))[-1]["trend3"]["reason"])
        self.assertIsNone(build_model_daily_snapshots(one)[MODEL][0]["sectors"]["storage"]["details"]["platform_divergence"])

    def test_one_post_cannot_reenter_via_another_day_or_platform_alias(self):
        item = rows(2, 1, 1, platform="xhs")[0]
        old = dict(item, post_datetime=stamp(1), platform="xiaohongshu")
        records = series([item, old] + rows(0, 28) + rows(1, 1), health(3))
        self.assertEqual(records[-1]["trend3"]["post_count"], 30)
        self.assertEqual(records[-1]["trend3"]["index"], 3.3)

    def test_pending_mini_and_no_cross_gap_delta(self):
        dashboard = {"collection_health":health(3)}
        data = {MODEL:[{"date":stamp(0), "sectors":{"storage":{}}}],
                "macbook-27b":[{"date":stamp(2),"sectors":{"storage":{}}}]}
        _apply_latest_model_snapshot(dashboard, data, {})
        self.assertTrue(dashboard["latest"]["pending"])
        self.assertEqual(dashboard["latest"]["profile"], MODEL)
        self.assertEqual(dashboard["latest"]["sectors"], {})
        data[MODEL].append({"date":stamp(2),"sectors":{"storage":{}}})
        for previous_day, ok in [(stamp(0),True),(stamp(1), False)]:
            history = {MODEL:{"storage":[dict(date=previous_day,index=-2,day_ok=ok),
                                        dict(date=stamp(2),index=3,day_ok=True)]}}
            _apply_latest_model_snapshot(dashboard, data, history)
            self.assertIsNone(dashboard["latest_changes"]["storage"]["delta"])
