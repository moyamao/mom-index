"""Publication-time sentiment trends; each source post contributes once."""
from collections import defaultdict
from datetime import datetime, timedelta

from post_time import normalize_social_datetime, report_day
from runtime_config import R2_VERSION


def build_platform_trends(rows):
    groups = defaultdict(list)
    seen = set()
    for row in rows:
        profile = row.get('analysis_profile') or 'legacy'
        key = (row['sector'], row['platform'], row['post_id'], profile)
        if not row['post_id'] or key in seen:
            continue
        seen.add(key)
        stamp = normalize_social_datetime(row.get('post_datetime'))
        if not stamp or row.get('analysis_engine') != 'llm':
            continue
        dt = datetime.fromisoformat(stamp)
        day = report_day(stamp, row.get('source_run_at'))
        week_start = day - timedelta(days=day.weekday())
        buckets = {'hourly': dt.strftime('%Y-%m-%d %H:00:00'),
                   'daily': day.isoformat(),
                   'weekly': week_start.isoformat()}
        for period, bucket in buckets.items():
            groups[(profile, row['sector'], row['platform'], period, bucket)].append(row)
    series = defaultdict(list)
    for (profile, sector, platform, period, bucket), items in sorted(groups.items()):
        r2 = [x for x in items if x.get('prompt_version') == R2_VERSION]
        # Select a method before excluding skipped posts. Otherwise an all-skip
        # R2 period can incorrectly resurrect the legacy score in that period.
        items = [x for x in (r2 or items) if x.get('content_type') == 'opinion'
                 and (not r2 or x.get('sentiment_label') in ('positive', 'neutral', 'negative'))]
        if not items:
            continue
        count = len(items)
        records = series[(profile, sector, platform, period)]
        current_dt = datetime.fromisoformat(bucket)
        step = timedelta(hours=1) if period == 'hourly' else timedelta(days=7 if period == 'weekly' else 1)
        previous = records[-1] if records else None
        contiguous = (previous and datetime.fromisoformat(previous['date']) + step == current_dt
                      and previous['direction_only'] == bool(r2))
        if r2:
            directions = {label: sum(x['sentiment_label'] == label for x in items)
                          for label in ('positive', 'neutral', 'negative')}
            mean = 100 * (directions['positive'] - directions['negative']) / count
            breakdown = {'directions': directions}
        else:
            mean = sum(float(x['sentiment_score']) for x in items) / count * 100
            breakdown = {'buy_count': sum(x['intent'] == 'buy' for x in items),
                         'sell_count': sum(x['intent'] == 'sell' for x in items),
                         'fear_ratio': round(sum(float(x['sentiment_score']) < 0 for x in items) / count, 4),
                         'greed_ratio': round(sum(float(x['sentiment_score']) > 0 for x in items) / count, 4)}
        records.append({'date': bucket, 'post_count': count, 'sentiment_mean': round(mean, 4),
                        'change': round(mean - previous['sentiment_mean'], 4) if contiguous else None,
                        'direction_only': bool(r2), **breakdown})
    return {'timezone': 'Asia/Shanghai', 'time_basis': 'hourly-post-time,daily-report-day',
            'note': '小时按发布时间；日/周按报告日；缺失时段不补零；change仅比较连续时段；情绪指数范围为 -100 至 +100。',
            'series': [{'analysis_profile': profile, 'sector': s, 'platform': p, 'period': t, 'records': r}
                       for (profile, s, p, t), r in sorted(series.items())]}


def history_from_snapshots(snapshots):
    history = {}
    for profile, days in snapshots.items():
        series = defaultdict(list)
        for day in days:
            for sector, summary in day["sectors"].items():
                count = summary["details"]["llm_profile"]["analyzed_posts"]
                if count:
                    series[sector].append({"date": day["date"], "index": summary["index"], "post_count": count})
        history[profile] = dict(series)
    return history


def build_model_sector_history(rows):
    from storage.mysql_store import build_model_daily_snapshots
    return history_from_snapshots(build_model_daily_snapshots(rows))


def fetch_platform_trends():
    from storage.mysql_store import fetch_production_rows
    return build_platform_trends(fetch_production_rows())


def fetch_model_sector_history():
    from storage.mysql_store import fetch_model_daily_snapshots
    return history_from_snapshots(fetch_model_daily_snapshots(days=None))
