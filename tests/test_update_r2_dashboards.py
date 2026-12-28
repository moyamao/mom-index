"""Offline dashboard deployment checks. No SSH, HTTP, database or service access."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from hashlib import sha256
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from scripts import update_r2_dashboards as update


class DashboardDeployment(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stack.enter_context(redirect_stdout(io.StringIO()))
        stack.enter_context(redirect_stderr(io.StringIO()))
        self.summary = {"version": 1, "rows": [{"date": "2026-12-27", "value": -3.5}]}
        self.files = {update.SUMMARY: json.dumps(self.summary).encode(), update.LEDGER: b"locked",
                      update.PAGE: b"previous", update.MINI / ".migration": b"digest"}
        old = b"before = 1\n"
        self.files.update({(update.MINI / name if name == update.PREVIEW else Path(name)): old
                           for name in update.BEFORE})
        for relative, data in self.files.items():
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (self.root / "frontend/forward.html").symlink_to(self.root / update.PAGE)
        stack.enter_context(patch.dict(update.BEFORE, {name: {sha256(old).hexdigest()} for name in update.BEFORE}))
        self.payload = json.dumps({name: "after = 2\n" for name in update.BEFORE}).encode()
        self.restart = stack.enter_context(patch.object(update, "restart"))
        self.render = stack.enter_context(patch.object(update, "render", side_effect=self.write_page))
        self.live = self.snapshot()
        stack.enter_context(patch.object(update, "get", side_effect=self.get))

    def snapshot(self):
        trend = dict(index=0, post_count=14, trend3=dict(index=None), trend7=dict(index=-1.5))
        day = dict(date="2026-12-26", sectors=dict(storage=dict(details=dict(trends=trend))))
        return dict(sentiment_version="R2", forward_validation=self.summary, model_daily_snapshots={"mini": [day]})

    def write_page(self, root):
        (root / update.PAGE).write_text('<script id="snapshot-data">' + json.dumps(self.snapshot()) + '</script>')

    def get(self, port, path):
        self.assertEqual(port, 8081)
        if path == "/forward.html":
            return (self.root / update.PAGE).read_bytes()
        self.assertEqual(path, "/api/dashboard-data")
        return json.dumps(self.live).encode()

    def install(self):
        update.install(self.root, self.payload, 8081, "mini", "R2", "2026-11-29")

    def assert_restored(self):
        self.assertFalse((self.root / update.PREVIEW).exists())
        for relative, data in self.files.items():
            self.assertEqual((self.root / relative).read_bytes(), data)

    def test_install_backups_and_second_run(self):
        self.install()
        for target in [*update.BEFORE, update.MINI / update.PREVIEW]:
            self.assertEqual((self.root / target).read_bytes(), b"after = 2\n")
        self.assertEqual(update.prepare(self.root, self.payload), {})
        self.restart.assert_called_once_with(self.root)
        backup, = (self.root / "private").glob("dashboards-before-*")
        self.assertEqual((backup / update.PAGE).read_bytes(), b"previous")
        self.assertEqual((backup / update.MINI / update.PREVIEW).read_bytes(), b"before = 1\n")
        for path in (update.LEDGER, update.SUMMARY):
            self.assertEqual((self.root / path).read_bytes(), self.files[path])
            self.assertFalse((backup / path).exists())

    def test_refuse_unknown_changes_symlink_or_extra_files_before_install(self):
        with self.assertRaises(ValueError):
            update.prepare(self.root, json.dumps(dict(json.loads(self.payload), extra="no")))
        (self.root / update.MINI / update.PREVIEW).write_text("unknown")
        with self.assertRaisesRegex(RuntimeError, "其他改动"):
            self.install()
        (self.root / update.PREVIEW).symlink_to(self.root / update.LEDGER)
        with self.assertRaisesRegex(RuntimeError, "正常文件"):
            self.install()
        self.render.assert_not_called()
        self.restart.assert_not_called()

    def test_render_error_rolls_back_before_restart(self):
        self.render.side_effect = OSError("render")
        with self.assertRaisesRegex(OSError, "render"):
            self.install()
        self.assert_restored()
        self.restart.assert_not_called()

    def test_failed_atomic_write_restores_already_installed_files(self):
        original = update.replace

        def fail_last(path, data, mode):
            if path == self.root / "storage/mysql_store.py":
                raise OSError("write")
            original(path, data, mode)

        with patch.object(update, "replace", side_effect=fail_last), self.assertRaisesRegex(OSError, "write"):
            self.install()
        self.assert_restored()
        self.render.assert_not_called()
        self.restart.assert_not_called()

    def test_external_ledger_change_aborts_without_reverting_signals(self):
        self.restart.side_effect = lambda root: (root / update.LEDGER).write_bytes(b"externally added")
        with self.assertRaisesRegex(RuntimeError, "外部变动"):
            self.install()
        self.assertEqual((self.root / update.LEDGER).read_bytes(), b"externally added")
        self.assertEqual((self.root / update.PAGE).read_bytes(), self.files[update.PAGE])

    def test_mismatch_restores_files_page_and_service(self):
        self.live["model_daily_snapshots"]["mini"][0]["sectors"]["storage"]["details"]["trends"]["trend7"]["index"] = 0
        with self.assertRaisesRegex(RuntimeError, "不一致"):
            self.install()
        self.assert_restored()
        self.assertEqual(self.restart.call_count, 2)

    def test_mismatched_saved_summary_is_not_accepted(self):
        self.live["forward_validation"] = dict(version=1, rows=[])
        with self.assertRaisesRegex(RuntimeError, "汇总不匹配"):
            self.install()
        self.assert_restored()

    def test_receiver_checks_payload_and_holds_both_locks(self):
        recovery, collection = MagicMock(), MagicMock()
        source = SimpleNamespace(buffer=io.BytesIO(self.payload))
        with patch.dict(sys.modules, {"scripts.install_collection_recovery": recovery,
                                      "storage.collection_lock": collection}), \
                patch("runtime_config.assert_collection_role"), patch("runtime_config.ini_get_int", return_value=8081), \
                patch.object(update, "install") as install, patch.object(sys, "stdin", source):
            digest = sha256(self.payload).hexdigest()
            update.receive(digest)
            install.assert_called_once()
            collection.collection_lock.assert_called_once_with(wait=False)
            recovery.preview_lock.return_value.__enter__.assert_called_once()
            with self.assertRaisesRegex(ValueError, "传输不完整"):
                update.receive(digest)
            install.assert_called_once()

    def test_sender_whitelist_and_no_server_match_in_receiver_command(self):
        with patch.object(update.subprocess, "run") as run:
            update.send()
        args, kwargs = run.call_args
        command = args[0]
        self.assertEqual(command[0], "ssh")
        self.assertIn("StrictHostKeyChecking=yes", command)
        self.assertNotIn("scripts/web_server.py", command[-1])
        code = Path(update.__file__).read_bytes()
        self.assertTrue(kwargs["input"].startswith(code))
        body = kwargs["input"][len(code):]
        self.assertIn(sha256(code).hexdigest(), command[-1])
        self.assertIn(sha256(body).hexdigest(), command[-1])
        self.assertEqual(set(json.loads(body)), {"scripts/web_server.py", "scripts/forward_preview.py",
                                                "storage/mysql_store.py", "frontend/dashboard.html"})


if __name__ == "__main__":
    unittest.main()
