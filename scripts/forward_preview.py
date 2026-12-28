"""Read-only local dashboard export for the daily forward-validation job."""
from datetime import timedelta
from html import escape
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from post_time import beijing_now
from runtime_config import PRODUCTION_PROFILE
from storage.collection_health import build_collection_health
from storage.mysql_store import _connect


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "frontend/dashboard.html"
MINI = ROOT / "private/forward-mini"
PAGE = Path("outputs/sentiment-forward/板块情绪看板.html")


def _read(now):
    from storage.mysql_store import read_r2_dashboard_rows

    # 30 selectable dates, 60 previous calendar days, plus the initial rolling window.
    start = now.date() - timedelta(days=99)
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            cur.execute("SELECT code, name, color FROM mom_index_sectors "
                        "WHERE enabled=1 ORDER BY sort_order, id")
            catalog = []
            for r in cur.fetchall():
                code = r["code"]
                if not re.fullmatch("[a-z][a-z0-9_]{1,31}", code):
                    continue
                color = r["color"] or ""
                catalog.append(dict(code=code, name=escape(r["name"] or code),
                                    color=color if re.fullmatch("#[a-fA-F0-9]{6}", color) else "#94a3b8"))
            cur.execute("""
                SELECT r.id AS run_id, r.run_at, p.platform, p.source_mode,
                       CASE WHEN LEFT(LOWER(TRIM(p.post_id)),8) = 'xhs_sim_' THEN 'xhs_sim_'
                            WHEN LEFT(LOWER(TRIM(p.post_id)),5) = 'mock_' THEN 'mock_'
                            ELSE SHA2(NULLIF(LOWER(TRIM(p.post_id)), ''),256) END AS post_id,
                       p.id AS content_key
                FROM mom_index_runs r LEFT JOIN mom_index_posts p
                    ON p.run_id=r.id AND p.platform IN ('xueqiu','weibo','xiaohongshu','xhs')
                WHERE r.run_at >= %s AND r.run_at <= %s
            """, (start, now))
            health = build_collection_health(cur.fetchall())
            rows = read_r2_dashboard_rows(cur, now, start_day=start, preview=True)
    finally:
        conn.close()
    return rows, health, catalog


def _payload(summary, now):
    from scripts.web_server import _apply_r2_indices

    rows, health, catalog = _read(now)
    # Keep platform and sector keys safe when the template inserts them as HTML.
    for row in rows:
        if not re.fullmatch("[a-z][a-z0-9_]{0,31}", row["platform"] or ""):
            row["platform"] = "unknown"
    payload = dict(sector_catalog=catalog, forward_validation=summary)
    _apply_r2_indices(payload, rows, health, now)
    return payload


def _render(payload, now):
    # Take only the card and validation sections from the actual production template.
    # Abort on incompatible template changes rather than save a partial page.
    source = TEMPLATE.read_text(encoding="utf-8")
    on_mini = (MINI / ".migration").is_file() or (ROOT / ".migration").is_file()
    caption = "Mac mini 快照" if on_mini else "本机快照"
    back_link = ('<div class="subtitle"><a style="color:#93c5fd" href="/dashboard.html">返回实时看板</a></div>'
                 if on_mini else "")

    def span(start, stop):
        a = source.index(start)
        return source[a:source.index(stop, a)]

    styles = span("<style>", "</head>")
    content = span('<div class="history-toolbar"', '<div class="cards" id="cards">')
    script = span("const SECTOR_NAMES =", "function renderCharts(")
    # These local snapshots have no keyword service, global progress API, or chart CDN.
    script = script.replace(span("function renderProductionSummary(", "const SOURCES ="), "")
    script = script.replace("renderCharts(history, activeDate);", "")
    # Run-local fallback identities suffice for presence, but not for historical totals.
    script = script.replace(span("<span>采集 ${runs", "</div>"), "")
    script = script.replace("采集量按批次入库日统计，包含资讯。", "")
    encoded = (json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
               .replace("&", r"\u0026").replace("<", r"\u003c").replace(">", r"\u003e"))
    dates = [s["date"] for s in payload["model_daily_snapshots"].get(PRODUCTION_PROFILE, [])
             if s["sectors"]]
    latest = max(dates, default="近 30 日无成功判定")
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<title>市场情绪监控 · {caption}</title>{styles}</head>
<body><div class="header">
  <h1>市场情绪监控</h1>
  <div class="subtitle">{caption} · 北京时间 {now:%Y-%m-%d %H:%M:%S} · 最近有 R2 判定的报告日 {escape(latest)}</div>
  <div class="subtitle" id="update-time"></div>
  {back_link}
</div>
<div class="container">{content}
  <div class="cards" id="cards"></div>
  <div hidden><div class="legend"></div><div id="sector-charts"></div></div>
</div>
<script type="application/json" id="snapshot-data">{encoded}</script>
<script>
{script}
const snapshot = JSON.parse(document.getElementById('snapshot-data').textContent);
applySectorCatalog(snapshot.sector_catalog);
renderDailyReport(snapshot);
</script></body></html>"""


def export_preview(summary: dict, out: Path) -> bool:
    """Refresh only the local file. A preview failure never invalidates the daily run."""
    try:
        # The migrated validator has its own frozen Python modules. Only hand its
        # public summary to a fresh production process, never import across trees.
        if (ROOT / ".migration").is_file():
            project = ROOT.parents[1]
            if ROOT != project / "private/forward-mini" or Path(out).resolve() != ROOT / PAGE:
                raise ValueError("独立快照路径不匹配")
            if (project / "scripts/forward_preview.py").is_file():
                subprocess.run([sys.executable, "-EB", "-m", "scripts.forward_preview"],
                               cwd=project, input=json.dumps(summary).encode("utf-8"),
                               timeout=210, check=True)
                return True
        now = beijing_now()
        page = _render(_payload(summary, now), now)
        path = Path(out)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                           prefix=".preview-", delete=False)
        try:
            with temp:
                temp.write(page)
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)
        return True
    except Exception as exc:
        print(f"本机看板未刷新，前瞻验证记录不受影响（{type(exc).__name__}）", file=sys.stderr)
        return False


if __name__ == "__main__":
    # Invoked from the isolated job while it owns the preview lock.
    if not (MINI / ".migration").is_file():
        raise SystemExit("未找到 Mac mini 独立前瞻目录")
    summary = json.load(sys.stdin.buffer)
    if not isinstance(summary, dict) or summary.get("version") != 1 or not isinstance(summary.get("rows"), list):
        raise SystemExit("独立前瞻摘要无效")
    raise SystemExit(0 if export_preview(summary, MINI / PAGE) else 1)
