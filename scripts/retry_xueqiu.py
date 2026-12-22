#!/usr/bin/env python3
"""Verify one search or supplement only Xueqiu on the Mac mini collector."""
import argparse
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runtime_config import assert_collection_role
from collectors.xueqiu_collector import XueqiuError, search_xueqiu, xueqiu_enabled
from post_time import normalize_social_datetime


def check_search(keyword):
    posts = search_xueqiu(keyword)
    dated = [stamp for item in posts if item.get("platform") == "xueqiu"
             and item.get("id") and not item.get("is_mock")
             and (stamp := (normalize_social_datetime(item.get("published_at"))
                            or normalize_social_datetime(item.get("date"))))]
    if not dated:
        raise XueqiuError("未返回有编号和发布时间的雪球帖子，请核对登录状态及搜索结果")
    print(f"雪球试采成功，返回 {len(posts)} 条，其中 {len(dated)} 条日期可用，最新发帖时间 {max(dated)}。")
    print("试采未启动模型，未写入 MySQL。")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="单关键词试采，不入库")
    mode.add_argument("--collect", action="store_true", help="按项目全部关键词补抓、初判并增量入库")
    parser.add_argument("--keyword", default="海力士", help="仅用于试采")
    parser.add_argument("--days", type=int, default=7, help="补抓接受当前报告日及之前 N 天的搜索结果")
    args = parser.parse_args(argv)
    if args.days < 0 or not args.keyword.strip():
        parser.error("回看天数不能为负，关键词不能为空")
    try:
        assert_collection_role()
        if not xueqiu_enabled():
            raise XueqiuError("雪球未启用，请检查 Mac mini 的项目配置")
        if os.getenv("XUEQIU_COOKIE", "").strip():
            print("当前使用 XUEQIU_COOKIE 环境变量，优先于配置文件。")
        if args.check:
            check_search(args.keyword.strip())
        else:
            # These settings belong to this command only. Respect existing environment overrides.
            os.environ.setdefault("MOM_INDEX_LLM_MODE", "all")
            os.environ.setdefault("MOM_INDEX_LLM_MAX_POSTS_PER_RUN", "5000")
            from pipeline import run_pipeline
            run_pipeline(xueqiu_days=args.days)
    except XueqiuError as exc:
        raise SystemExit(f"雪球采集已停止，{exc}") from None
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
