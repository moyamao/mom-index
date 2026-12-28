from contextlib import redirect_stderr
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from runtime_config import PRODUCTION_PROFILE, R2_VERSION
from scripts import forward_preview as preview, web_server
from storage import mysql_store
from storage.collection_health import build_collection_health


NOW = datetime(2026, 12, 27, 8)
SUMMARY = dict(version=1, started="2026-12-27", updated_at="2026-12-27 08:00",
               rows=[dict(sector="storage", date="2026-12-26", value=-4.1,
                          status="locked", reason="</script><script>INJECT()</script>")])


def fixture():
    # Keep yesterday blank. The most recent production verdict is two days old.
    health, rows = [], []
    platforms = ("xueqiu", "weibo", "xiaohongshu")
    for i in range(1, 101):
        stamp = NOW - timedelta(days=i)
        for j, platform in enumerate(platforms):
            health.append(dict(run_id=i, run_at=stamp, platform=platform, post_id=str(j)))
        # Legacy-only dates must stay blank. A legacy result on a mixed date
        # must not displace an older successful R2 verdict on the same ID.
        rows.append(dict(post_datetime=stamp, source_run_at=stamp, platform=platforms[0],
                         post_id=f"private-{i}-0", sector="storage", analysis_profile=PRODUCTION_PROFILE,
                         analysis_engine="llm", prompt_version="v6", content_type="opinion",
                         sentiment_label="fear", sentiment_score=-1))
        if i == 1:
            continue
        for j in range(12):
            rows.append(dict(post_datetime=stamp, source_run_at=stamp,
                             platform=platforms[j % 3], post_id=f"private-{i}-{j}",
                             sector="storage", analysis_profile="mini-14b",
                             analysis_engine="llm", content_type="opinion",
                             prompt_version=R2_VERSION, sentiment_score=.1, sentiment_confidence=.5,
                             sentiment_label=("positive", "positive", "negative", "neutral")[j % 4]))
    return [[dict(code="storage", name="存储", color="#fb7185")], health, rows]


class PreviewTest(unittest.TestCase):
    def setUp(self):
        # Never connect to MySQL, even for failure-path tests.
        self.conn = MagicMock()
        self.cur = self.conn.cursor.return_value.__enter__.return_value
        self.cur.fetchall.side_effect = fixture()
        for stub in (patch.object(preview, "beijing_now", return_value=NOW),
                     patch.object(preview, "_connect", return_value=self.conn),
                     patch("storage.mysql_store._connect", side_effect=AssertionError("second connection")),
                     patch("storage.mysql_store._ensure_tables", side_effect=AssertionError("write"))):
            stub.start()
            self.addCleanup(stub.stop)

    def test_sql_is_bounded_read_only_and_has_no_post_body(self):
        data = preview._payload(SUMMARY, NOW)
        statements = self.cur.execute.call_args_list
        self.assertEqual(statements[0].args, ("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY",))
        self.assertEqual(len(statements), 4)
        self.assertIn("a.prompt_version=%s", statements[-1].args[0])
        self.assertEqual(statements[-1].args[1][:2], (PRODUCTION_PROFILE, R2_VERSION))
        self.assertIn("SHA2(a.post_id", statements[-1].args[0])
        for statement in statements[1:]:
            sql = statement.args[0].strip().lower()
            self.assertTrue(sql.startswith("select "))
            self.assertNotRegex(sql, r"\b(title|content|url|author|raw_json|keyword|cookie|account|reasoning)\b")
            if "from mom_index_sectors" not in sql:
                self.assertIn(NOW.date() - timedelta(days=99), statement.args[1])
                self.assertIn(NOW, statement.args[1])
        self.conn.close.assert_called_once()
        self.conn.commit.assert_not_called()
        self.assertEqual(data["latest"]["date"], "2026-12-26")
        self.assertTrue(data["latest"]["pending"])
        self.assertNotIn("private-", json.dumps(data))
        profile = "mini-14b"
        self.assertEqual(len(data["model_daily_snapshots"][profile]), 28)
        first = data["model_daily_snapshots"][profile][0]
        self.assertEqual(first["sectors"]["storage"]["details"]["trends"]["trend7"]["index"], 25)
        self.assertEqual(len(data["model_sector_history"][profile]["storage"]), 100)

    def test_offline_snapshot_and_json_escaping(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "报告" / "本机看板.html"
            self.assertTrue(preview.export_preview(SUMMARY, target))
            source = target.read_text(encoding="utf-8")
            self.assertEqual(target.stat().st_mode & 0o077, 0)
        self.assertIn("最近有 R2 判定的报告日 2026-12-25", source)
        self.assertIn("本机快照 · 北京时间 2026-12-27 08:00:00", source)
        self.assertNotRegex(source, r"fetch\(|<script src|<a href|<script>INJECT|https?://")
        payload = re.search(r'id="snapshot-data">(.*?)</script>', source).group(1)
        self.assertEqual(json.loads(payload)["forward_validation"], SUMMARY)

    def test_views_agree_on_unequal_days_and_keep_frozen_results_separate(self):
        catalog, health, rows = fixture()
        # One more negative vote on the final day. A prior vote under the
        # Xiaohongshu alias, a missing label, and a failed attempt do not count.
        first_r2 = next(row for row in rows if row["prompt_version"] == R2_VERSION)
        vote = dict(first_r2, post_id="alias", platform="xhs", sentiment_label="negative")
        rows[:0] = [dict(vote, analysis_engine="llm_failed"), vote,
                    dict(vote, platform="xiaohongshu", sentiment_label="positive"),
                    dict(vote, post_id="missing", sentiment_label=None)]
        self.cur.fetchall.side_effect = [catalog, health, rows, rows]
        frozen = json.loads(json.dumps(SUMMARY))
        offline = preview._payload(frozen, NOW)
        with patch.object(mysql_store, "mysql_enabled", return_value=True), \
                patch.object(mysql_store, "_connect", return_value=self.conn), \
                patch.object(mysql_store, "fetch_production_summary", return_value={}), \
                patch("storage.collection_health.fetch_collection_health", return_value=build_collection_health(health)), \
                patch.object(web_server, "list_sector_records", return_value=catalog), \
                patch.object(web_server, "_forward_validation", return_value=frozen), \
                patch("post_time.beijing_now", return_value=NOW):
            live = web_server._dashboard_payload()
        self.assertEqual(offline["sentiment_version"], R2_VERSION)
        for key in ("model_daily_snapshots", "model_sector_history", "latest", "latest_changes"):
            self.assertEqual(live[key], offline[key])
        self.assertEqual(live["forward_validation"], SUMMARY)
        self.assertEqual(offline["forward_validation"], SUMMARY)
        last = offline["model_sector_history"][PRODUCTION_PROFILE]["storage"][-2]
        self.assertEqual((last["post_count"], last["index"]), (13, 15.4))
        self.assertEqual(last["trend3"]["index"], round(100 * 8 / 37, 1))
        self.assertEqual(last["trend7"]["index"], round(100 * 20 / 85, 1))

    def test_skip_and_legacy_cannot_fill_a_missing_r2_day(self):
        catalog, health, rows = fixture()
        for row in rows:
            if row["post_datetime"].day == 24 and row["prompt_version"] == R2_VERSION:
                row.update(sentiment_label="skip", content_type="news")
        self.cur.fetchall.side_effect = [catalog, health, rows]
        data = preview._payload(SUMMARY, NOW)
        days = data["model_daily_snapshots"][PRODUCTION_PROFILE]
        skipped = days[-2]["sectors"]["storage"]
        self.assertEqual(days[-2]["date"], "2026-12-24")
        self.assertIsNone(skipped["index"])
        self.assertEqual(skipped["details"]["skipped_posts"], 12)
        for key in ("trend3", "trend7"):
            reading = days[-1]["sectors"]["storage"]["details"]["trends"][key]
            self.assertIsNone(reading["index"])
            self.assertIn("12-24", reading["reason"])

    def test_isolated_export_hands_only_the_summary_to_production(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            job = project / "private/forward-mini"
            job.mkdir(parents=True)
            (job / ".migration").touch()
            (project / "scripts").mkdir()
            (project / "scripts/forward_preview.py").touch()
            with patch.object(preview, "ROOT", job), patch.object(preview.subprocess, "run") as run:
                self.assertTrue(preview.export_preview(SUMMARY, job / preview.PAGE))
            self.conn.cursor.assert_not_called()
            self.assertEqual(run.call_args.kwargs["cwd"], project)
            self.assertEqual(json.loads(run.call_args.kwargs["input"]), SUMMARY)
            self.assertEqual(run.call_args.args[0][-2:], ["-m", "scripts.forward_preview"])

    def test_mini_web_reads_only_isolated_summary_even_if_it_is_missing(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(web_server, "ROOT", directory):
            project = Path(directory)
            name = Path("outputs/sentiment-forward/summary.json")
            (project / name).parent.mkdir(parents=True)
            (project / name).write_text('{"version":1,"rows":[]}', encoding="utf-8")
            job = project / "private/forward-mini"
            (job / name).parent.mkdir(parents=True)
            (job / ".migration").touch()
            self.assertIsNone(web_server._forward_validation())
            (job / name).write_text(json.dumps(SUMMARY), encoding="utf-8")
            self.assertEqual(web_server._forward_validation(), SUMMARY)

    @unittest.skipUnless(shutil.which("node"), "Node not installed")
    def test_history_switch_and_no_chart_dependency(self):
        page = preview._render(preview._payload(SUMMARY, NOW), NOW)
        payload = re.search(r'id="snapshot-data">(.*?)</script>', page).group(1)
        js = re.search(r'<script>(.*?)</script>', page, re.S).group(1)
        setup = """
          const elements = {};
          const get = id => elements[id] ??= {style:{}};
          const document = {getElementById:get, querySelector:get};
          const assert = require('node:assert/strict');
          get('snapshot-data').textContent = """ + json.dumps(payload) + ";\n"
        checks = """
          assert.match(get('cards').innerHTML, /暂无 Mac mini 判定结果/);
          assert.match(get('forward-validation').innerHTML, /存储/);
          get('history-date').value='2026-12-25';
          get('history-date').onchange();
          assert.match(get('cards').innerHTML, /存储/);
          assert.match(get('cards').innerHTML, /历史百分位/);
          assert.match(get('cards').innerHTML, /50%/);
          assert.equal(get('forward-validation').hidden,true);
        """
        process = subprocess.run(["node", "-"], input=setup + js + checks, capture_output=True,
                                 text=True, timeout=10)
        self.assertEqual(process.returncode, 0, process.stderr[-500:])

    def test_failure_preserves_prior_file_without_logging_connection_details(self):
        with tempfile.TemporaryDirectory() as directory, redirect_stderr(io.StringIO()) as error:
            target = Path(directory) / "index.html"
            target.write_text("original", encoding="utf-8")
            with patch.object(preview.os, "replace", side_effect=OSError("sensitive")):
                self.assertFalse(preview.export_preview(SUMMARY, target))
            self.cur.execute.side_effect = RuntimeError("sensitive")
            self.assertFalse(preview.export_preview(SUMMARY, target))
            self.assertEqual(target.read_text(encoding="utf-8"), "original")
            self.assertEqual(list(target.parent.iterdir()), [target])
            self.assertNotIn("sensitive", error.getvalue())


if __name__ == "__main__":
    unittest.main()
