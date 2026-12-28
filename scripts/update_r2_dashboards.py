#!/usr/bin/env python3
"""Send only dashboard code to the Mac mini and re-render the saved validation summary."""
from datetime import timedelta
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile


PREVIEW = "scripts/forward_preview.py"
MINI = Path("private/forward-mini")
PUBLIC = MINI / "outputs/sentiment-forward"
PAGE = PUBLIC / "板块情绪看板.html"
SUMMARY = PUBLIC / "summary.json"
LEDGER = MINI / "private/forward-r2/ledger.sqlite"
# Accept the deployed R2 version before or after the collection-recovery patch.
BEFORE = {
    PREVIEW: {"14a5bc113aca3072c75c9b04b6b1064a7b55b82b7b861573f33f0d28a60af3bc"},
    "scripts/web_server.py": {"a0b79176211e8195693cb066d5a0a201ef218a862e244c662dea1d8342507292"},
    "frontend/dashboard.html": {
        "c79eaf63cc0d7c6dfc480ce9f80d9a01466c8341a7fb0d740d1bbb23d031efb4",
        "1a4c15411f249704a7536c045b8d555c67c4ee21c78b96479965241be10586a1"},
    "storage/mysql_store.py": {
        "00ea5fe463c1c7f51840e53caa088d659b42d4cea3a4f36ddca2da0048346e0d",
        "d38dac64f93efe4d9eeda2eb9e19dc1c4555ab8fcfe0e5369e966e40a39ed477"},
}


def regular(path):
    if path.resolve() != path or not path.is_file():
        raise RuntimeError(f"找不到正常文件 {path}")
    return path


def bundle(root):
    source = {name: regular(root / name).read_text(encoding="utf8") for name in BEFORE}
    return json.dumps(source, ensure_ascii=False).encode()


def digest(path):
    h = sha256()
    with regular(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def replace(path, data, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            out.write(data)
            out.flush()
            os.fchmod(out.fileno(), mode)
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def prepare(root, payload):
    source = json.loads(payload)
    if not isinstance(source, dict) or set(source) != set(BEFORE):
        raise ValueError("更新包与看板文件清单不匹配")
    changes = {}
    for name, contents in source.items():
        if name.endswith(".py"):
            compile(contents, name, "exec")
        data = contents.encode()
        for path in ([root / name, root / MINI / name] if name == PREVIEW else [root / name]):
            if path == root / PREVIEW and not path.exists() and path.resolve() == path:
                changes[path] = data
                continue
            current = digest(path)
            if current == sha256(data).hexdigest():
                continue
            if current not in BEFORE[name]:
                raise RuntimeError(f"{path} 有其他改动，未覆盖")
            changes[path] = data
    return changes


def render(root):
    # A clean process with the same import path as the installed validation job.
    code = """import json
from pathlib import Path
from scripts.forward_preview import export_preview
out = Path('outputs/sentiment-forward')
summary = json.loads((out / 'summary.json').read_text(encoding='utf8'))
raise SystemExit(0 if export_preview(summary, out / '板块情绪看板.html') else 1)
"""
    subprocess.run([sys.executable, "-B", "-c", code], cwd=root / MINI, check=True, timeout=240)


def restart(root):
    subprocess.run(["/bin/zsh", "scripts/restart_web.sh"], cwd=root, check=True,
                   stdin=subprocess.DEVNULL, timeout=320)


def get(port, path):
    http = HTTPConnection("127.0.0.1", port, timeout=240)
    try:
        http.request("GET", path)
        response = http.getresponse()
        if response.status != 200:
            raise RuntimeError(f"{path} 检查失败，HTTP {response.status}")
        return response.read()
    finally:
        http.close()


def verify(root, port, profile, version, start):
    live = json.loads(get(port, "/api/dashboard-data"))
    html = get(port, "/forward.html")
    match = re.search(rb'id="snapshot-data">(.*?)</script>', html, re.S)
    if not match or html != (root / PAGE).read_bytes():
        raise RuntimeError("独立页面未更新")
    saved = json.loads((root / SUMMARY).read_bytes())

    def points(data):
        if data.get("sentiment_version") != version or data.get("forward_validation") != saved:
            raise RuntimeError("看板版本或独立验证汇总不匹配")
        cards = {}
        for day in data["model_daily_snapshots"].get(profile, []):
            if day["date"] < start:
                continue
            for sector, card in day["sectors"].items():
                trend = card["details"]["trends"]
                cards[sector, day["date"]] = (
                    trend["index"], trend["post_count"], trend["trend3"]["index"], trend["trend7"]["index"])
        return cards

    actual = points(live)
    if not actual or actual != points(json.loads(match.group(1))):
        raise RuntimeError("两份看板的日、3 日、7 日指数或样本数不一致")
    print(f"两份看板核对通过，共 {len(actual)} 个板块日期，前瞻记录 {len(saved['rows'])} 条。")


def install(root, payload, port, profile, version, start):
    regular(root / MINI / ".migration")
    link = root / "frontend/forward.html"
    if not link.is_symlink() or link.resolve() != regular(root / PAGE):
        raise RuntimeError("独立看板链接异常，未更新")
    changes = prepare(root, payload)
    frozen = {p: digest(root / p) for p in (SUMMARY, LEDGER)}
    backup = Path(tempfile.mkdtemp(prefix="dashboards-before-", dir=root / "private"))
    for target in [*changes, root / PAGE]:
        if target.exists():
            old = backup / target.relative_to(root)
            old.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, old)
    print("备份目录", backup)
    replaced = []
    restarting = False
    try:
        for path, data in changes.items():
            replace(path, data, path.stat().st_mode & 0o777 if path.exists() else 0o600)
            replaced.append(path)
        replaced.append(root / PAGE)
        render(root)
        restarting = True
        restart(root)
        verify(root, port, profile, version, start)
        if any(digest(root / p) != before for p, before in frozen.items()):
            raise RuntimeError("前瞻汇总或账本发生外部变动，请核对")
    except BaseException:
        print("检查未通过，正在恢复本次更改的看板文件。", file=sys.stderr)
        for path in reversed(replaced):
            old = backup / path.relative_to(root)
            if old.exists():
                replace(path, old.read_bytes(), old.stat().st_mode & 0o777)
            else:
                path.unlink(missing_ok=True)  # Only the previously absent root preview.
        if restarting:
            restart(root)
        raise
    print("更新完成，独立账本和汇总文件校验值未变。")


def receive(expected):
    from post_time import beijing_now
    from runtime_config import PRODUCTION_PROFILE, R2_VERSION, assert_collection_role, ini_get_int
    from scripts.install_collection_recovery import preview_lock
    from storage.collection_lock import collection_lock

    assert_collection_role()
    payload = sys.stdin.buffer.read()
    if sha256(payload).hexdigest() != expected:
        raise ValueError("更新包传输不完整")
    with collection_lock(wait=False), preview_lock():
        start = (beijing_now().date() - timedelta(days=29)).isoformat()
        install(Path.cwd(), payload, ini_get_int("web", "port", 8081), PRODUCTION_PROFILE, R2_VERSION, start)


def send():
    script = Path(__file__).resolve()
    payload = bundle(script.parents[1])
    # Keep file names out of the receiver's argv. restart_web.sh finds the old
    # server by looking for scripts/web_server.py in the command line.
    code = script.read_bytes()
    bootstrap = f"""import hashlib, sys
code = sys.stdin.buffer.read({len(code)})
if hashlib.sha256(code).hexdigest() != "{sha256(code).hexdigest()}":
    raise SystemExit("接收程序传输不完整")
exec(compile(code, "{script.name}", "exec"))"""
    cmd = ('cd "$HOME/python/mom-index" && exec ./.venv/bin/python -Bu -c '
           + shlex.quote(bootstrap) + " --receive " + sha256(payload).hexdigest())
    subprocess.run(["ssh", "-T", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=15",
                    "-o", "ServerAliveInterval=30", "mhy@100.83.225.31", cmd],
                   input=code + payload, check=True)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "--receive":
            receive(sys.argv[2])
        elif len(sys.argv) == 1:
            send()
        else:
            raise SystemExit("无需命令行参数")
    except BlockingIOError:
        raise SystemExit("任务锁忙，等当前采集或前瞻任务结束后再执行更新。") from None
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as err:
        raise SystemExit(f"更新未完成（{type(err).__name__}）" if isinstance(err, subprocess.SubprocessError)
                         else f"更新未完成，{err}") from None
