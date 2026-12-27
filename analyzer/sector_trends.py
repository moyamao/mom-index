"""Quality gates for board cards and charts, using Beijing report dates."""
from collections import defaultdict
from datetime import date, timedelta

from storage.collection_health import health_for_day

DAY_MIN = 10
OUTLOOK_MIN = 10
TREND_MIN = 30
TREND_PLATFORMS = 2
PLATFORMS = {"xueqiu": "雪球", "weibo": "微博", "xiaohongshu": "小红书"}


def _source_reason(health, day):
    if not health:
        return "采集状态未验证"
    info = health_for_day(health, day)
    if not info["run_count"]:
        return "无采集批次"
    if not info["complete"]:
        return "缺少" + "、".join(PLATFORMS.get(key, key) for key in info["missing"])
    return ""


def _daily(card, day, health):
    details = card.get("details", {})
    llm = details.get("llm_profile", {})
    n = llm.get("analyzed_posts", 0)
    outlook = llm.get("known_outlook_posts", 0)
    source_reason = _source_reason(health, day)
    day_reason = source_reason or (f"观点不足 {DAY_MIN} 条" if n < DAY_MIN else "")
    outlook_reason = source_reason or (f"明确预期不足 {OUTLOOK_MIN} 条" if outlook < OUTLOOK_MIN else "")
    return {
        "date": day, "index": card.get("index") if n else None, "post_count": n,
        "direction_only": llm.get("direction_only", False),
        "day_ok": not day_reason, "day_reason": day_reason,
        "outlook_ok": not outlook_reason, "outlook_reason": outlook_reason,
    }


def _window(cards, health, end, length):
    count = weight = total = 0
    sources = set()
    reason = ""
    methods = set()
    for offset in range(length):
        day = (end - timedelta(days=offset)).isoformat()
        details = cards.get(day, {}).get("details", {})
        profile = details.get("llm_profile", {})
        n = profile.get("analyzed_posts", 0)
        if n:
            methods.add(profile.get("direction_only", False))
        count += n
        weight += profile.get("sentiment_weight_sum", 0)
        total += profile.get("weighted_score_sum", 0)
        for key, values in details.get("platform_breakdown", {}).items():
            platform = "xiaohongshu" if key == "xhs" else key
            if platform in PLATFORMS and values["llm_profile"]["analyzed_posts"]:
                sources.add(platform)
        if not reason:
            problem = _source_reason(health, day) or ("无有效观点" if not n else "")
            if problem:
                reason = f"{day[5:]} {problem}"
    if not reason:
        if len(methods) > 1:
            reason = "切换 R2，等待同口径数据"
        elif count < TREND_MIN:
            reason = f"累计观点不足 {TREND_MIN} 条"
        elif len(sources) < TREND_PLATFORMS:
            reason = f"观点来源不足 {TREND_PLATFORMS} 个平台"
        elif weight <= 0:
            reason = "有效权重不足"
    return {
        "index": None if reason else round(total / weight * 100, 1),
        "post_count": count, "platform_count": len(sources), "reason": reason,
    }


def add_sector_trends(snapshots, health):
    """Attach the exact same records to dated cards and historical curves.

    Snapshots already contain the latest successful result per post and profile.
    Never replace a missing observation with a zero or an older report.
    """
    history = {}
    for model, days in snapshots.items():
        sectors = defaultdict(dict)
        for snapshot in days:
            for sector, card in snapshot["sectors"].items():
                sectors[sector][snapshot["date"]] = card
        history[model] = {}
        for sector, cards in sectors.items():
            # Do not expand sporadic pre-monitoring posts into years of empty dates.
            dates = set(cards)
            first = max(min(cards), min(health, default=min(cards)))
            last = max(max(cards), max(health, default=max(cards)))
            day = date.fromisoformat(first)
            while day.isoformat() <= last:
                dates.add(day.isoformat())
                day += timedelta(days=1)
            series = []
            for stamp in sorted(dates):
                card = cards.get(stamp, {})
                record = _daily(card, stamp, health)
                for length in (3, 7):
                    record[f"trend{length}"] = _window(cards, health, date.fromisoformat(stamp), length)
                if card:
                    card["details"]["trends"] = record
                    if not record["day_ok"]:
                        card["interpretation"] = record["day_reason"]
                series.append(record)
            history[model][sector] = series
    return history
