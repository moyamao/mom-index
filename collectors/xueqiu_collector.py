"""
雪球采集器

优先读取 XUEQIU_COOKIE，其次读取 conf/config.ini 中的 [xueqiu] cookie。
浏览器模式也可复用手动登录的持久会话。

可选环境变量：
- MOM_INDEX_ENABLE_XUEQIU=1
- XUEQIU_COOKIE=...
- XUEQIU_COUNT=10
- XUEQIU_PAGES=2
"""
from __future__ import annotations

import configparser
import html as html_mod
import json
import os
import re
from datetime import datetime
from typing import Dict, List, Optional
from urllib.parse import quote

import requests

import keyword_config

from .anti_detection import get_anti_detection
from .xueqiu_playwright import (
    XueqiuAccessError,
    XueqiuError,
    _session_dir,
    collect_keyword as collect_keyword_playwright,
    collect_all as collect_all_playwright,
    safe_error,
)
from runtime_config import ini_get, ini_get_int
from post_identity import fallback_id

PROJECT_ROOT = os.path.dirname(os.path.dirname(__file__))
DATA_DIR = os.path.join(PROJECT_ROOT, "data")
OUTPUT_FILE = os.path.join(DATA_DIR, "xueqiu_posts.json")
DEFAULT_CONFIG_FILE = os.path.join(PROJECT_ROOT, "conf", "config.ini")

_ad = get_anti_detection()
SEARCH_ENDPOINTS = [
    "https://xueqiu.com/query/v1/search/status.json",
    "https://xueqiu.com/query/v1/search.json",
]


def _env_flag(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _build_proxies() -> Optional[Dict[str, str]]:
    proxy = os.environ.get("MOM_INDEX_PROXY", "").strip()
    if not proxy:
        return None
    return {"http": proxy, "https": proxy}


PROXY = _build_proxies()


def _debug_dir() -> Optional[str]:
    path = os.environ.get("XUEQIU_DEBUG_DIR", "").strip()
    if not path:
        return None
    path = os.path.expanduser(path)
    os.makedirs(path, exist_ok=True)
    return path


def _write_debug(keyword: str, suffix: str, body: str) -> None:
    debug_dir = _debug_dir()
    if not debug_dir:
        return
    safe_keyword = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]+", "_", keyword)[:40]
    with open(os.path.join(debug_dir, f"{suffix}_{safe_keyword}.txt"), "w", encoding="utf-8") as f:
        f.write(body)


def _read_ini_xueqiu_config() -> Dict[str, str]:
    config_path = os.environ.get("MOM_INDEX_CONFIG_FILE", DEFAULT_CONFIG_FILE).strip() or DEFAULT_CONFIG_FILE
    if not os.path.exists(config_path):
        return {}

    parser = configparser.ConfigParser(interpolation=None)
    parser.read(config_path, encoding="utf-8")
    if not parser.has_section("xueqiu"):
        return {}

    section = parser["xueqiu"]
    cookie = section.get("cookie", "").strip()
    if cookie.startswith(("'", '"')) and cookie.endswith(("'", '"')) and len(cookie) >= 2:
        cookie = cookie[1:-1]

    return {
        "cookie": cookie,
    }


def xueqiu_enabled() -> bool:
    return _env_flag("MOM_INDEX_ENABLE_XUEQIU", default=False) or bool(_cookie())


def _has_playwright_session() -> bool:
    return os.path.isdir(_session_dir())


def _cookie() -> str:
    return os.environ.get("XUEQIU_COOKIE", "").strip() or _read_ini_xueqiu_config().get("cookie", "")


def _headers(referer: str) -> Dict[str, str]:
    headers = _ad.get_ajax_headers(referer=referer)
    headers["Accept"] = "application/json, text/plain, */*"
    headers["Origin"] = "https://xueqiu.com"
    cookie = _cookie()
    if cookie:
        headers["Cookie"] = cookie
    return headers


def _search_referer(keyword: str) -> str:
    return f"https://xueqiu.com/k?q={quote(keyword)}"


def _strip_tags(text: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_mod.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _parse_time(raw) -> tuple[str, Optional[str]]:
    if raw in (None, ""):
        return "未知", None

    if isinstance(raw, (int, float)):
        try:
            ts = float(raw)
            if ts > 1e12:
                ts /= 1000.0
            dt = datetime.fromtimestamp(ts)
            return dt.strftime("%Y-%m-%d %H:%M:%S"), dt.strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return str(raw), None

    raw_text = str(raw).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%m-%d %H:%M"):
        try:
            dt = datetime.strptime(raw_text, fmt)
            if fmt == "%m-%d %H:%M":
                dt = dt.replace(year=datetime.now().year)
            return raw_text, dt.strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return raw_text, None


def _parse_items(payload: Dict, keyword: str) -> List[Dict]:
    raw_items = payload.get("list") or payload.get("items") or payload.get("statuses") or []
    if not isinstance(raw_items, list):
        return []

    posts: List[Dict] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue

        text = _strip_tags(
            item.get("text")
            or item.get("description")
            or item.get("title")
            or item.get("content")
            or ""
        )
        if len(text) < 6:
            continue

        user = item.get("user") or item.get("owner") or {}
        post_id = (
            item.get("id")
            or item.get("status_id")
            or item.get("statusId")
            or item.get("target")
            or ""
        )
        created_text, published_at = _parse_time(
            item.get("created_at")
            or item.get("createdAt")
            or item.get("time_before")
            or item.get("updated_at")
        )
        author = (
            user.get("screen_name")
            or user.get("name")
            or item.get("user_name")
            or "未知"
        )
        title = _strip_tags(item.get("title") or "")[:180] or text[:180]
        url = ""
        if post_id:
            url = f"https://xueqiu.com/{post_id}"
            if str(post_id).isdigit():
                url = f"https://xueqiu.com/{user.get('id', 'u')}/{post_id}"

        posts.append(
            {
                "id": str(post_id) or fallback_id("xueqiu", url=url, author=author, title=title, content=text),
                "title": title,
                "content": text,
                "url": url,
                "platform": "xueqiu",
                "source_mode": "cookie_api",
                "keyword": keyword,
                "author": author,
                "date": created_text,
                "published_at": published_at,
                "collected_at": datetime.now().isoformat(),
            }
        )
    return posts


def _classify_non_json_response(text: str) -> XueqiuError:
    lowered = (text or "").lower()
    if "captcha" in lowered or "访问验证" in lowered or "请按住滑块" in lowered or "安全验证" in lowered:
        return XueqiuAccessError("雪球接口触发访问验证，请在浏览器中手动完成验证")
    if "<html" in lowered or "<!doctype html" in lowered:
        if "登录" in text or "sign in" in lowered:
            return XueqiuAccessError("雪球返回登录页，请检查登录状态或更新 Cookie")
        return XueqiuError("雪球接口返回 HTML 页")
    return XueqiuError("雪球接口返回非 JSON 内容")


def _keyword_match_ratio(posts: List[Dict], keyword: str) -> float:
    if not posts:
        return 0.0
    chars = {ch for ch in keyword if ch.strip()}
    if not chars:
        return 0.0
    matched = 0
    for post in posts:
        haystack = f"{post.get('title', '')} {post.get('content', '')}"
        if any(ch in haystack for ch in chars):
            matched += 1
    return matched / len(posts)


def search_xueqiu(keyword: str) -> List[Dict]:
    mode = (
        os.environ.get("XUEQIU_SOURCE_MODE", "").strip().lower()
        or ini_get("xueqiu", "source_mode", "auto").strip().lower()
        or "auto"
    )
    if not _cookie():
        if mode == "api" or not _has_playwright_session():
            raise XueqiuAccessError("缺少雪球 Cookie，请配置 Cookie 或使用已登录的浏览器会话")
        mode = "playwright"

    def _search_api(kw: str) -> List[Dict]:
        session = requests.Session()
        count = int(os.environ.get("XUEQIU_COUNT", str(ini_get_int("xueqiu", "count", 10))))
        pages = int(os.environ.get("XUEQIU_PAGES", str(ini_get_int("xueqiu", "pages", 2))))
        all_posts: List[Dict] = []

        warmup_url = "https://xueqiu.com/"
        try:
            warmup = session.get(warmup_url, headers=_headers(warmup_url), proxies=PROXY, timeout=15)
        except Exception:
            pass
        else:
            if warmup.status_code in (401, 403, 429):
                raise XueqiuAccessError(f"雪球首页访问受限，HTTP {warmup.status_code}")

        for page in range(1, pages + 1):
            params = {
                "q": kw,
                "count": count,
                "page": page,
                "sort": "time",
                "source": "all",
            }
            page_posts: List[Dict] = []
            errors = []

            for endpoint in SEARCH_ENDPOINTS:
                endpoint_name = endpoint.rsplit("/", 1)[-1].replace(".json", "")
                try:
                    resp = session.get(
                        endpoint,
                        params=params,
                        headers=_headers(_search_referer(kw)),
                        proxies=PROXY,
                        timeout=20,
                    )
                    _write_debug(kw, f"{endpoint_name}_page{page}", resp.text)

                    if resp.status_code in (401, 403, 429):
                        raise XueqiuAccessError(f"雪球接口访问受限，HTTP {resp.status_code}")
                    if resp.status_code != 200:
                        raise XueqiuError(f"HTTP {resp.status_code}")

                    try:
                        payload = resp.json()
                    except ValueError:
                        raise _classify_non_json_response(resp.text) from None

                    if not isinstance(payload, dict):
                        raise XueqiuError("雪球接口响应格式异常")
                    error_desc = str(payload.get("error_description") or payload.get("error_description_cn") or "")
                    code = str(payload.get("error_code") or "")
                    if error_desc or code not in ("", "0"):
                        if any(marker in error_desc.lower() for marker in ("验证", "captcha", "频繁", "登录")):
                            raise XueqiuAccessError("雪球接口要求登录或访问验证，请在浏览器中检查")
                        suffix = f" (code={code})" if re.fullmatch(r"-?\d{1,8}", code) else ""
                        raise XueqiuError(f"雪球接口报错{suffix}")

                    page_posts = _parse_items(payload, kw)
                    if not page_posts:
                        raise XueqiuError("雪球接口未返回符合条件的帖子")
                    break
                except XueqiuAccessError:
                    raise
                except Exception as e:
                    errors.append(f"{endpoint_name} {safe_error(e)}")

            if not page_posts:
                if page == 1:
                    raise XueqiuError("、".join(errors) or "雪球搜索失败")
                break

            all_posts.extend(page_posts)
            _ad.sleep_like_human("search")

        ratio = _keyword_match_ratio(all_posts, kw)
        if all_posts and ratio < 0.15:
            raise XueqiuError(f"雪球结果相关性过低 ({ratio:.0%})")
        return all_posts

    def _search_playwright(kw: str) -> List[Dict]:
        limit = int(
            os.environ.get(
                "XUEQIU_PLAYWRIGHT_LIMIT",
                os.environ.get("XUEQIU_COUNT", str(ini_get_int("xueqiu", "count", 10))),
            )
        )
        return collect_keyword_playwright(kw, limit=limit)

    strategies = {
        "api": [("api", _search_api)],
        "playwright": [("playwright", _search_playwright)],
        "auto": [
            ("api", _search_api),
            ("playwright", _search_playwright),
        ],
    }
    if _has_playwright_session():
        strategies["auto"] = [
            ("playwright", _search_playwright),
            ("api", _search_api),
        ]

    failures = []
    for source, fn in strategies.get(mode, strategies["auto"]):
        try:
            posts = fn(keyword)
            if posts:
                return posts
            raise XueqiuError("未获取到帖子")
        except XueqiuAccessError:
            raise
        except Exception as e:
            failures.append(f"{source} {safe_error(e)}")
    raise XueqiuError("、".join(failures))


def collect_all() -> Dict[str, List[Dict]]:
    mode = (
        os.environ.get("XUEQIU_SOURCE_MODE", "").strip().lower()
        or ini_get("xueqiu", "source_mode", "auto").strip().lower()
        or "auto"
    )
    if mode == "playwright":
        result = collect_all_playwright()
    else:
        result = _collect_by_keyword()
    if not any(result.values()):
        raise XueqiuError("雪球采集为空，未获取到帖子")
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    return result


def _collect_by_keyword() -> Dict[str, List[Dict]]:
    result: Dict[str, List[Dict]] = {}
    failures = []

    for sector_key, keywords in keyword_config.get_keywords().items():
        collected: List[Dict] = []
        for keyword in keywords:
            try:
                posts = search_xueqiu(keyword)
                collected.extend(posts)
                print(f"  [雪球-{sector_key}] '{keyword}' → {len(posts)} 条")
            except XueqiuAccessError:
                raise
            except Exception as e:
                failures.append(safe_error(e))
                print(f"  [雪球-{sector_key}] '{keyword}' 失败: {failures[-1]}")

        seen = set()
        unique: List[Dict] = []
        for post in collected:
            dedupe_key = post.get("id") or post.get("url") or post.get("title")
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            unique.append(post)
        result[sector_key] = unique

    if failures and not any(result.values()):
        raise XueqiuError("雪球采集为空，" + "、".join(dict.fromkeys(failures)))
    return result


if __name__ == "__main__":
    data = collect_all()
    total = sum(len(v) for v in data.values())
    print(f"\n共采集 {total} 条雪球帖子 → {OUTPUT_FILE}")
