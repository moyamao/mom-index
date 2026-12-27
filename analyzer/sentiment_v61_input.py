"""Opt-in title deduplication for the v6.1 comparison."""
from __future__ import annotations

from html import unescape
import re

from analyzer.llm_sentiment import ANALYSIS_TEXT_VERSION, _analysis_text, _reply_parts


INPUT_VERSION = f"{ANALYSIS_TEXT_VERSION}+title-dedup-v2"
_PLATFORM_LABELS = {
    "xueqiu": "雪球",
    "weibo": "微博",
    "xiaohongshu": "小红书",
    "xhs": "小红书",
}


def _compact(text: str) -> str:
    return "".join(unescape(text).split())


def _unique_title(title: str, body: str, platform: str) -> str:
    # Compare rendered text, but keep the original body and independent headline.
    prefix, text = _compact(title), _compact(body)
    if prefix and text.startswith(prefix):
        return ""
    label = _PLATFORM_LABELS.get(platform)
    if not label:
        return title
    signed = re.search(r"(?:\.{3,}|…+)\s*[-–—]\s*" + label + r"\s*\Z", title)
    preview = title[:signed.start()].strip() if signed else title
    if signed and preview and text.startswith(_compact(preview)):
        return ""
    # Xueqiu also appends the start of the article to an independent headline.
    # Without a platform signature require a much longer exact match.
    if platform == "xueqiu":
        minimum = 12 if signed else 40
        for boundary in re.finditer(r"\s+", preview):
            excerpt = _compact(preview[boundary.end():])
            if len(excerpt) < minimum:
                break
            if text.startswith(excerpt):
                headline = preview[:boundary.start()].strip()
                if text.startswith(_compact(headline)):
                    return ""
                # A column name can precede a second copy of the same lead.
                parts = re.split(r"[｜|]", headline, maxsplit=1)
                if len(parts) == 2 and len(_compact(parts[1])) >= 12 and text.startswith(_compact(parts[1])):
                    return parts[0].strip()
                return headline
    return title


def analysis_text_v61(*, title: str, content: str, platform: str, max_chars: int) -> str:
    """Remove a redundant title before applying the existing author and length rules."""
    body = content
    if platform == "xueqiu":
        # A reply title is already authoritative in v6. For a plain title,
        # compare only against this author's reply, never the quoted thread.
        if _reply_parts(title) is not None:
            body = ""
        elif (reply := _reply_parts(content)) is not None:
            body = reply[1]
    if title and body:
        title = _unique_title(title, body, platform)
    return _analysis_text(title=title, content=content, platform=platform, max_chars=max_chars)
