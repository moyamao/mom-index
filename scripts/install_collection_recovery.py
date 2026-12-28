#!/usr/bin/env python3
"""Register a separate Mac mini LaunchAgent. Do not start a collection at install time."""
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from runtime_config import assert_collection_role
from storage import mysql_store

LABEL = "com.mhy.mom_index_recovery"
TIMES = ((1, 30), (4, 10), (10, 30), (16, 30))
MINI = ROOT / "private/forward-mini"
LEGACY_HEALTH = "00ce3adde9ffe7c5ac7d7f40494b5f9f9bafbb0d6d9a31a45a87fc389edb9c8b"


def config(root):
    log = str(root / "logs/collection_recovery.log")
    return {
        "Label": LABEL, "WorkingDirectory": str(root),
        "ProgramArguments": [str(root / ".venv/bin/python"), "-Bu",
                             str(root / "scripts/recover_collections.py"), "--auto"],
        "RunAtLoad": False,
        "StartCalendarInterval": [{"Hour": h, "Minute": m} for h, m in TIMES],
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
        "StandardOutPath": log, "StandardErrorPath": log,
    }


@contextmanager
def preview_lock():
    with (MINI / "private/forward-r2/run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def sync_coverage():
    """Only update a known copy of the display/coverage reader, never the frozen ledger."""
    target = MINI / "storage/collection_health.py"
    if not (MINI / ".migration").is_file():
        return
    if not target.is_file() or target.is_symlink() or target.resolve() != target:
        raise RuntimeError("独立看板目录异常，未改动")
    source = (ROOT / "storage/collection_health.py").read_bytes()
    with preview_lock():
        old = target.read_bytes()
        if old == source:
            return
        if hashlib.sha256(old).hexdigest() != LEGACY_HEALTH:
            print("独立看板已有其他版本的采集统计，未覆盖。请单独核对前瞻页。")
            return
        backup = MINI / "private/collection_health.before_recovery.py"
        if not backup.exists():
            with backup.open("xb") as f:
                f.write(old)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
            f.write(source)
        os.replace(f.name, target)
    print("已同步补抓日期识别规则到独立看板，未改动前瞻账本和模型。")


def refresh_preview():
    """Only re-render the local HTML from current MySQL and previously saved validation results."""
    if not (MINI / ".migration").is_file():
        return
    code = """import json
from pathlib import Path
from scripts.forward_preview import export_preview
out = Path('outputs/sentiment-forward')
summary = json.loads((out / 'summary.json').read_text(encoding='utf8'))
raise SystemExit(0 if export_preview(summary, out / '板块情绪看板.html') else 1)
"""
    try:
        with preview_lock():
            subprocess.run([sys.executable, "-B", "-c", code], cwd=MINI, check=True, timeout=240)
        print("已刷新独立看板快照，未重算历史前瞻信号。")
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"独立看板忙或导出失败（{type(exc).__name__}），请稍后执行 --refresh-preview。")


def main():
    os.umask(0o077)
    assert_collection_role()
    if not mysql_store.mysql_enabled() or not os.access(ROOT / ".venv/bin/python", os.X_OK):
        raise SystemExit("需要 Mac mini 项目的 .venv 和 MySQL 配置")
    if sys.argv[1:] == ["--refresh-preview"]:
        refresh_preview()
        return
    if sys.argv[1:]:
        raise SystemExit("安装不需要参数，单独刷新用 --refresh-preview")
    path = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
    domain = f"gui/{os.getuid()}"
    args = config(ROOT)
    if path.is_symlink() or (path.exists() and plistlib.loads(path.read_bytes()) != args):
        raise SystemExit("同名任务配置不同，未覆盖")
    (ROOT / "logs").mkdir(exist_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    sync_coverage()
    if not path.exists():
        with path.open("xb") as f:
            plistlib.dump(args, f)
    show = ["launchctl", "print", domain + "/" + LABEL]
    if subprocess.run(show, capture_output=True).returncode:
        subprocess.run(["launchctl", "bootstrap", domain, str(path)], check=True)
    if str(ROOT / "scripts/recover_collections.py") not in subprocess.check_output(show, text=True):
        raise RuntimeError("同名定时任务的运行目录不符，请核对 launchctl")
    print(f"已注册 {LABEL}，每天按 Mac mini 本地时间 " +
          "、".join(f"{h:02d}:{m:02d}" for h, m in TIMES) + " 检查。")
    print("日志", args["StandardOutPath"])


if __name__ == "__main__":
    main()
