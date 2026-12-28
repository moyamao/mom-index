"""Daily public-source coverage based on collection runs, independent of analysis."""
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta

from post_time import report_day


PLATFORMS = ("xueqiu", "weibo", "xiaohongshu")


def recovery_day(mode):
    """Only explicitly date-scoped jobs may repair historical source coverage."""
    prefix = "recovery:"
    if not mode.startswith(prefix):
        return None
    value = mode[len(prefix):]
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    return day if day.isoformat() == value else None


def is_simulated(row):
    mode = (row.get("source_mode") or "").strip().lower()
    post_id = str(row.get("post_id") or row.get("id") or "").strip().lower()
    return (str(row.get("is_mock") or "").lower() in ("1", "true")
            or "mock" in mode or "模拟" in mode or mode in ("sim", "simulation", "simulated")
            or post_id.startswith(("xhs_sim_", "mock_")))


def _status(posts, run_count):
    counts = {platform: len(posts.get(platform, ())) for platform in PLATFORMS}
    missing = [platform for platform, count in counts.items() if not count]
    return {"counts": counts, "missing": missing, "complete": not missing, "run_count": run_count}


def health_for_day(health, day_str):
    """A day absent from the run table has no batches and no public sources."""
    return health[day_str] if day_str in health else _status({}, 0)


def build_collection_health(rows):
    """Merge run/post rows by the Beijing 06:00 cutoff, including empty runs."""
    run_days = {}
    posts = defaultdict(lambda: defaultdict(set))
    repaired = defaultdict(set)
    for row in rows:
        run_id = row["run_id"]
        recovery = recovery_day(row.get("source_mode") or "")
        # Forward snapshots supply the actual insert time. Never let a late repair
        # fill a missed pre-open window or count it as coverage for the next day.
        if recovery and "created_at" in row:
            cutoff = datetime.combine(recovery + timedelta(days=1), time(6))
            if not row["created_at"] or row["created_at"] >= cutoff:
                continue
        if run_id not in run_days:
            stamp = row["run_at"]
            day = recovery or report_day(stamp, stamp)
            run_days[run_id] = day.isoformat() if day else None
        day_str = run_days[run_id]
        platform = (row.get("platform") or "").strip().lower()
        if platform == "xhs":
            platform = "xiaohongshu"
        if not day_str or platform not in PLATFORMS:
            continue

        post_id = str(row.get("post_id") or "").strip().lower()
        if is_simulated(row):
            continue
        key = post_id or row.get("content_key")
        if key:
            posts[day_str][platform].add(key)
            if recovery:
                repaired[day_str].add(platform)

    result = {day: _status(posts[day], count)
              for day, count in Counter(run_days.values()).items() if day}
    for day, platforms in repaired.items():
        result[day]["recovered"] = sorted(platforms)
    return result


def fetch_collection_health():
    """Stream only identity metadata from MySQL, retaining runs with no public posts."""
    from pymysql.cursors import SSDictCursor
    from storage.mysql_store import _connect

    conn = _connect()
    try:
        with conn.cursor(SSDictCursor) as cur:
            # The writer skips is_mock samples. Legacy samples also have a mock
            # source_mode or xhs_sim_ ID. Only legacy rows lacking an ID need a
            # fallback fingerprint, computed on the server without fetching text.
            cur.execute("""
                SELECT r.id AS run_id, r.run_at, p.platform, p.source_mode, p.post_id,
                       CASE WHEN p.id IS NOT NULL AND COALESCE(TRIM(p.post_id), '') = ''
                            THEN SHA2(COALESCE(NULLIF(TRIM(p.url), ''),
                                      CONCAT_WS(CHAR(31), p.author, p.post_datetime, p.title, p.content)), 256)
                       END AS content_key
                FROM mom_index_runs r
                LEFT JOIN mom_index_posts p ON p.run_id = r.id
                    AND p.platform IN ('xueqiu', 'weibo', 'xiaohongshu', 'xhs')
            """)
            return build_collection_health(cur)
    finally:
        conn.close()
