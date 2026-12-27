from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass
from typing import Any, List, Optional

import requests

from runtime_config import PRODUCTION_PROFILE, R2_VERSION, ini_get, ini_get_bool, ini_get_float, ini_get_int, ini_get_optional
from analyzer.model_privacy import request_options
from analyzer.llm_contract import model_response_format, validate_model_payload
from analyzer.sentiment_prompts import sentiment_v7_prompt, sentiment_v71_prompt
from analyzer.index_calculator import SECTOR_NAMES


DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4.1-mini"
ANALYSIS_TEXT_VERSION = "author-reply-v2"
QUOTE_ONLY_TEXT = "【仅转发/引用，无作者新增表态】"
XHS_RELEVANCE_PROMPT = (
    "小红书：只分析与目标板块投资有关的内容。sector 是检索范围，不是作者表态或相关证据。"
    "结合 analysis_text 的标题和正文理解简称、代码和口语，不要求命中搜索词。"
    "例如纳指板块的“QQQ跌麻了”相关。只谈其他板块、生活消费、招聘广告时用 unrelated 和 skip；"
    "只有“跌麻了”等无法辨明对象的内容用 none 和 skip。仍只输出 owner 和 emotion。"
)


@dataclass
class LlmSentimentDecision:
    content_type: str
    sentiment_score: float
    sentiment_label: str
    emotion_tags: List[str]
    emotion_intensity: float
    intent: str
    intent_strength: float
    position_status: str
    market_outlook: str
    investor_maturity: str
    maturity_confidence: float
    confidence: float
    reasoning: str
    source: str = "llm"
    owner: str = ""


def llm_sentiment_enabled() -> bool:
    if os.environ.get("MOM_INDEX_LLM_ENABLED", "").strip():
        return os.environ["MOM_INDEX_LLM_ENABLED"].strip().lower() in {"1", "true", "yes", "on"}
    return ini_get_bool("llm", "enabled", False)


def _api_key() -> str:
    return (
        os.environ.get("MOM_INDEX_LLM_API_KEY", "").strip()
        or (ini_get_optional("llm", "api_key") or "").strip()
    )


def _base_url() -> str:
    # QWEN_BASE_URL is the server root (for example http://host:8080), while
    # MOM_INDEX_LLM_BASE_URL keeps supporting an OpenAI-style /v1 base URL.
    qwen_base_url = os.environ.get("QWEN_BASE_URL", "").strip()
    if qwen_base_url:
        return f"{qwen_base_url.rstrip('/')}/v1"
    value = (
        os.environ.get("MOM_INDEX_LLM_BASE_URL", "").strip()
        or (ini_get_optional("llm", "base_url") or "").strip()
        or DEFAULT_BASE_URL
    ).rstrip("/")
    if not re.match(r"^https?://", value, flags=re.I):
        value = f"https://{value}"
    return value


def _model() -> str:
    return (
        os.environ.get("MOM_INDEX_LLM_MODEL", "").strip()
        or (ini_get_optional("llm", "model") or "").strip()
        or DEFAULT_MODEL
    )


def llm_model_name() -> str:
    """Record the adapter separately from the base model ID sent to llama-server."""
    if llm_profile() == PRODUCTION_PROFILE:
        return f"{os.path.basename(_model())} + LoRA R2"
    return _model()


def llm_profile() -> str:
    """Stable result namespace, for example mini-14b or macbook-27b."""
    return (
        os.environ.get("MOM_INDEX_LLM_PROFILE", "").strip()
        or ini_get("llm", "profile", "default").strip()
        or "default"
    )


def llm_prompt_version() -> str:
    if llm_profile() == PRODUCTION_PROFILE:
        return R2_VERSION
    return (
        os.environ.get("MOM_INDEX_LLM_PROMPT_VERSION", "").strip()
        or ini_get("llm", "prompt_version", "sentiment-v6").strip()
        or "sentiment-v6"
    )


def _timeout_seconds() -> float:
    return float(os.environ.get("MOM_INDEX_LLM_TIMEOUT_SECONDS", "") or ini_get_float("llm", "timeout_seconds", 20.0))


def _max_chars() -> int:
    return int(os.environ.get("MOM_INDEX_LLM_MAX_CHARS", "") or ini_get_int("llm", "max_chars", 1200))


def _max_output_tokens() -> int:
    return int(
        os.environ.get("MOM_INDEX_LLM_MAX_OUTPUT_TOKENS", "")
        or ini_get_int("llm", "max_output_tokens", 256)
    )


def llm_max_posts_per_run() -> int:
    raw = os.environ.get("MOM_INDEX_LLM_MAX_POSTS_PER_RUN", "")
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    return max(0, ini_get_int("llm", "max_posts_per_run", 60))


def llm_request_interval_seconds() -> float:
    raw = os.environ.get("MOM_INDEX_LLM_REQUEST_INTERVAL_SECONDS", "")
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return max(0.0, ini_get_float("llm", "request_interval_seconds", 0.25))


def _mode() -> str:
    return (
        os.environ.get("MOM_INDEX_LLM_MODE", "").strip().lower()
        or ini_get("llm", "mode", "uncertain").strip().lower()
        or "uncertain"
    )


def llm_mode() -> str:
    return _mode()


def _request_reasoning() -> bool:
    if os.environ.get("MOM_INDEX_LLM_INCLUDE_REASONING", "").strip():
        return os.environ["MOM_INDEX_LLM_INCLUDE_REASONING"].strip().lower() in {"1", "true", "yes", "on"}
    return ini_get_bool("llm", "include_reasoning", True)


def generation_options() -> dict:
    """Explicit opt-in sampler settings; retain the production temperature default."""
    options = {}
    specs = {
        "temperature": (float, 0, 2), "top_p": (float, 0, 1),
        "top_k": (int, 0, None), "min_p": (float, 0, 1),
        "repeat_penalty": (float, 0, None), "seed": (int, -1, 4294967295),
    }
    for name, (cast, low, high) in specs.items():
        raw = os.environ.get(f"MOM_INDEX_LLM_{name.upper()}", "").strip() or ini_get("llm", name, "")
        if not raw:
            continue
        try:
            number = cast(raw)
            if not math.isfinite(number) or number < low or (high is not None and number > high):
                raise ValueError()
            if name == "repeat_penalty" and number == 0:
                raise ValueError()
        except (ValueError, OverflowError):
            raise ValueError(f"无效LLM采样参数：{name}") from None
        options[name] = number
    options.setdefault("temperature", 0.1)
    return options


def _response_format() -> dict:
    mode = os.environ.get("MOM_INDEX_LLM_RESPONSE_FORMAT", "").strip() or ini_get("llm", "response_format", "json_object")
    if mode == "json_schema":
        return model_response_format()
    if mode != "json_object":
        raise ValueError("response_format必须为json_object或json_schema")
    return {"type": "json_object"}


def llm_ready() -> bool:
    # llama-server does not require an API key by default.
    return llm_sentiment_enabled() and bool(_model())


def require_production_llm() -> None:
    """Check after the managed llama-server has set its URL and model ID."""
    if llm_profile() != PRODUCTION_PROFILE:
        raise RuntimeError(f"Mac mini 生产分析要求 [llm] profile={PRODUCTION_PROFILE}")
    if not llm_ready() or llm_mode() == "off":
        raise RuntimeError("生产分析需要启用 Mac mini 本机模型，未使用规则替代")
    request_options("", _base_url(), local_only=True)


def should_run_llm_second_pass(result: Any) -> bool:
    mode = _mode()
    if mode == "off":
        return False
    if mode == "all":
        return True
    if getattr(result, "level", "") in {"垃圾帖", "资讯帖"}:
        return False

    sentiment_score = abs(float(getattr(result, "sentiment_score", 0.0) or 0.0))
    intent = getattr(result, "intent", "neutral") or "neutral"
    newbie_conf = getattr(result, "newbie_confidence", "low") or "low"
    title = getattr(result, "title", "") or ""

    # 默认 uncertain：优先把规则不确定、情绪模糊、意图不清的帖子交给 LLM
    if newbie_conf == "low":
        return True
    if sentiment_score <= 0.34:
        return True
    if intent == "neutral":
        return True
    if len(title) >= 40 and sentiment_score <= 0.5:
        return True
    return False


def _r2_decision(parsed: dict) -> LlmSentimentDecision:
    owner, emotion = parsed["owner"], parsed["emotion"]
    excluded = owner == "unrelated"
    label = "skip" if excluded else emotion
    direction = {"negative": -1, "neutral": 0, "positive": 1, "skip": 0}[label]
    attribution = {"author": "作者本人", "other": "他人或引述", "market": "市场群体",
                   "unrelated": "与目标投资无关", "none": "无明确情绪"}[owner]
    return LlmSentimentDecision(
        content_type="spam" if excluded else "news" if label == "skip" else "opinion",
        sentiment_score=direction, sentiment_label=label, owner=owner,
        emotion_tags=[], emotion_intensity=0, intent="unknown", intent_strength=0,
        position_status="unknown", market_outlook="unknown", investor_maturity="not_applicable",
        maturity_confidence=0, confidence=0, reasoning=f"情绪归属：{attribution}",
    )


def analyze_sentiment_with_llm(*, title: str, content: str, sector: str, platform: str,
                               current_result: Any, local_only: bool = False,
                               keyword: str = "") -> Optional[LlmSentimentDecision]:
    if not llm_ready():
        return None

    prompt_version = llm_prompt_version()
    is_r2 = prompt_version == R2_VERSION
    if is_r2:
        from analyzer import forward_r2
        from analyzer.sentiment_v61_input import analysis_text_v61
        text = analysis_text_v61(title=title, content=content, platform=platform, max_chars=1200)
    else:
        text = _analysis_text(title=title, content=content, platform=platform, max_chars=_max_chars())
    # Short actions and even emoji-only posts can express an author's emotion.
    # Only an actually empty input can be skipped without semantic judgement.
    if not text:
        return LlmSentimentDecision(
            content_type="news", sentiment_score=0.0, sentiment_label="neutral",
            emotion_tags=[], emotion_intensity=0.0, intent="neutral", intent_strength=0.0,
            position_status="unknown", market_outlook="unknown",
            investor_maturity="not_applicable", maturity_confidence=1.0, confidence=1.0,
            reasoning="标题和正文为空，信息不足，仅计数。",
            source="insufficient",
        )

    base_url = _base_url()
    options = request_options(platform, base_url, local_only=local_only or is_r2)
    headers = {"Content-Type": "application/json"}
    if _api_key():
        headers["Authorization"] = f"Bearer {_api_key()}"

    if is_r2:
        system = forward_r2.SYSTEM["content"]
        if platform in {"xiaohongshu", "xhs"}:
            system += "\n" + XHS_RELEVANCE_PROMPT
            name = SECTOR_NAMES.get(sector, sector)
            sector = f"{name}（检索词：{keyword}）" if keyword else name
        user = json.dumps(dict(platform=platform, sector=sector, analysis_text=text),
                          ensure_ascii=False, separators=(",", ":"))
        generation = forward_r2.GENERATION
    else:
        system = _system_prompt(include_reasoning=_request_reasoning(), prompt_version=prompt_version)
        user = json.dumps(dict(sector=sector, platform=platform, analysis_text=text), ensure_ascii=False)
        generation = {
            **generation_options(),
            "max_tokens": max(768 if prompt_version in {"sentiment-v7", "sentiment-v7.1"} else 384, _max_output_tokens()),
            "chat_template_kwargs": {"enable_thinking": False},
            "response_format": _response_format(),
        }
    payload = {
        "model": _model(),
        **generation,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    parsed = None
    for attempt in range(1, 4):
        try:
            resp = requests.post(
                f"{base_url}/chat/completions",
                headers=headers,
                json=payload,
                timeout=_timeout_seconds(),
                **options,
            )
            resp.raise_for_status()
            data = resp.json()
            choice = data.get("choices", [{}])[0]
            if choice.get("finish_reason") == "length":
                raise ValueError("LLM输出被token上限截断")
            content_text = choice.get("message", {}).get("content", "")
            if is_r2:
                if choice.get("finish_reason", "stop") != "stop":
                    raise ValueError("R2 输出不完整")
                return _r2_decision(forward_r2.validate_prediction(json.loads(content_text)))
            parsed = validate_model_payload(_parse_json_payload(content_text))
            break
        except (requests.exceptions.RequestException, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
            if attempt == 3:
                raise ValueError(f"LLM请求/结果校验失败（已尝试3次）：{exc}") from exc
    if not isinstance(parsed, dict):
        return None

    return LlmSentimentDecision(
        content_type=_normalize_content_type(parsed.get("content_type", "opinion")),
        sentiment_score=_clamp(float(parsed.get("sentiment_score", 0.0)), -1.0, 1.0),
        sentiment_label=_normalize_sentiment_label(parsed.get("sentiment_label", "neutral")),
        emotion_tags=_normalize_emotion_tags(parsed.get("emotion_tags", [])),
        emotion_intensity=_clamp(float(parsed.get("emotion_intensity", 0.0)), 0.0, 1.0),
        intent=_normalize_intent(parsed.get("intent", "neutral")),
        intent_strength=_clamp(float(parsed.get("intent_strength", 0.0)), 0.0, 1.0),
        position_status=_normalize_position(parsed.get("position_status", "unknown")),
        market_outlook=_normalize_outlook(parsed.get("market_outlook", "unknown")),
        investor_maturity=_normalize_maturity(parsed.get("investor_maturity", "unknown")),
        maturity_confidence=_clamp(float(parsed.get("maturity_confidence", 0.0)), 0.0, 1.0),
        confidence=_clamp(float(parsed.get("confidence", 0.5)), 0.0, 1.0),
        reasoning=str(parsed.get("reasoning", "") or "").strip(),
    )


def _analysis_text(*, title: str, content: str, platform: str, max_chars: int) -> str:
    if platform == "xueqiu":
        title_reply = _reply_parts(title)
        body_reply = _reply_parts(content)
        reply = None
        if title_reply is not None:
            reply = title_reply[1]
            # Require both recipient and author text to agree. The same recipient
            # alone can also occur in a different quoted reply.
            if (body_reply is not None and body_reply[0] == title_reply[0]
                    and _reply_body_matches(reply, body_reply[1])):
                reply = body_reply[1]
        elif body_reply is not None:
            # An independent title can contain the author's own stance; retain
            # it while excluding the quoted portion of the body.
            if title.strip():
                own_body = f"本次回复 {body_reply[1]}" if body_reply[1] else ""
                return _truncate_text(title=title, content=own_body, max_chars=max_chars)
            reply = body_reply[1]
        if reply is not None:
            if not reply:
                return QUOTE_ONLY_TEXT[:max_chars]
            return _truncate_text(title="本次回复", content=reply, max_chars=max_chars)
    return _truncate_text(title=title, content=content, max_chars=max_chars)


def _reply_parts(text: str):
    match = re.match(r"^\s*回复\s*@([^:：\n]+?)\s*[:：]\s*(.*)", text or "", re.S)
    if match is None:
        return None
    recipient = re.sub(r"\s+", "", match.group(1))
    own_text = re.split(r"\s*//\s*@", match.group(2), maxsplit=1)[0].strip()
    return recipient, own_text


def _reply_body_matches(title_text: str, body_text: str) -> bool:
    title_text = re.sub(r"\s*[-–—]\s*雪球\s*$", "", title_text).strip()
    truncated = bool(re.search(r"(?:\.{3,}|…+)\s*$", title_text))
    if truncated:
        title_text = re.sub(r"(?:\.{3,}|…+)\s*$", "", title_text)
    title_text = re.sub(r"\s+", "", title_text)
    body_text = re.sub(r"\s+", "", body_text)
    if truncated and title_text:
        return body_text.startswith(title_text)
    return title_text == body_text


def _truncate_text(*, title: str, content: str, max_chars: int) -> str:
    text = (f"{title}\n\n{content}" if content else title).strip()
    text = re.sub(r"\s+", " ", text)
    if len(text) <= max_chars:
        return text
    if max_chars < 80:
        return text[:max_chars]
    separator = " ...[中间省略]... "
    head_chars = int((max_chars - len(separator)) * 0.65)
    tail_chars = max_chars - len(separator) - head_chars
    return text[:head_chars] + separator + text[-tail_chars:]


def _system_prompt(*, include_reasoning: bool, prompt_version: Optional[str] = None) -> str:
    version = prompt_version or llm_prompt_version()
    if version == "sentiment-v7.1":
        return sentiment_v71_prompt(include_reasoning=include_reasoning)
    if version == "sentiment-v7":
        return sentiment_v7_prompt(include_reasoning=include_reasoning)
    reasoning_line = (
        '"reasoning": "一句话说明依据"'
        if include_reasoning
        else '"reasoning": ""'
    )
    return (
        "你是中文投资社媒情绪分析助手。"
        "先判断帖子是个人投资观点 opinion，还是新闻、公告、研报、产业资料等资讯 news。"
        "只有 opinion 才提取发帖人的情绪、交易意图、当前持仓状态和本人对未来走势的观点，不是替用户预测股票涨跌。"
        "情绪分数只表示作者本人此刻的情绪，不是股价涨跌幅、公司经营好坏或未来看涨看跌的分数。"
        "区分历史行情和作者态度：叙述亏损、下跌、利好或引用他人言论，不自动判为恐慌或贪婪；"
        "回复或转发旧帖时，只根据作者这一次新写的内容判断当下情绪、意图与仓位；被引用的旧帖不是当前表态。"
        "看涨预期与当前焦虑可以并存，缺少明确情绪证据时给中性0。"
        "同时出现明确正负情绪时标为mixed，分数靠近0；极端分数仅用于作者强烈且明确的情绪表达。"
        "重点区分：恐慌、贪婪、中性、混合；以及买入、加仓、持有、减仓、卖出、清仓、观望。"
        "交易意图按作者准备采取的动作判断：无仓新建仓为buy，已有仓继续买为add，明确继续持有为hold，"
        "降低仓位为reduce，一般卖出为sell，明确全部退出为clear，无明确操作为neutral。"
        "要识别反讽、口嗨、转述新闻、纯资讯、情绪宣泄。"
        "如果 content_type=news，情绪必须neutral、emotion_tags必须为空数组、分数和强度必须为0、"
        "意图必须neutral、仓位和未来观点必须unknown。"
        "investor_maturity 只判断作者本人：明确自称投资新手或提出基础投资问题才是 novice；"
        "产品文案中的‘新手上手’、面向新手的教程标题、新闻公告、机构稿和引用他人说法都不是作者的新手证据，应为 not_applicable。"
        "请只输出 JSON，不要输出 markdown。"
        "字段必须包含："
        '{"content_type":"opinion|news",'
        '"sentiment_label":"fear|greed|neutral|mixed",'
        '"emotion_tags":["anxiety|anger|excitement|optimism|pessimism|disappointment|regret|sarcasm|calm"],'
        '"sentiment_score":-1.0,'
        '"emotion_intensity":0.0,'
        '"intent":"buy|add|hold|reduce|sell|clear|neutral",'
        '"intent_strength":0.0,'
        '"position_status":"none|holding|trapped|exited|unknown",'
        '"market_outlook":"bullish|bearish|sideways|unknown",'
        '"investor_maturity":"novice|general|professional|not_applicable|unknown",'
        '"maturity_confidence":0.0,'
        '"confidence":0.0,'
        f"{reasoning_line}"
        "}"
    )


def _parse_json_payload(text: str) -> Any:
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.S)
        if not match:
            return None
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            return None


def _normalize_sentiment_label(value: Any) -> str:
    raw = str(value or "neutral").strip().lower()
    if raw in {"fear", "greed", "neutral", "mixed"}:
        return raw
    return "neutral"


def _normalize_emotion_tags(value: Any) -> List[str]:
    allowed = {
        "anxiety", "anger", "excitement", "optimism", "pessimism",
        "disappointment", "regret", "sarcasm", "calm",
    }
    values = value if isinstance(value, list) else [value]
    return list(dict.fromkeys(
        str(item).strip().lower() for item in values
        if str(item).strip().lower() in allowed
    ))


def _normalize_content_type(value: Any) -> str:
    raw = str(value or "opinion").strip().lower()
    return raw if raw in {"opinion", "news"} else "opinion"


def _normalize_intent(value: Any) -> str:
    raw = str(value or "neutral").strip().lower()
    if raw in {"buy", "add", "hold", "reduce", "sell", "clear", "neutral"}:
        return raw
    aliases = {
        "add_position": "add", "increase": "add", "accumulate": "add",
        "reduce_position": "reduce", "trim": "reduce",
        "exit": "clear", "liquidate": "clear",
        "observe": "neutral", "watch": "neutral", "wait": "neutral",
    }
    if raw in aliases:
        return aliases[raw]
    return "neutral"


def _normalize_position(value: Any) -> str:
    raw = str(value or "unknown").strip().lower()
    return raw if raw in {"none", "holding", "trapped", "exited", "unknown"} else "unknown"


def _normalize_outlook(value: Any) -> str:
    raw = str(value or "unknown").strip().lower()
    return raw if raw in {"bullish", "bearish", "sideways", "unknown"} else "unknown"


def _normalize_maturity(value: Any) -> str:
    raw = str(value or "unknown").strip().lower()
    allowed = {"novice", "general", "professional", "not_applicable", "unknown"}
    return raw if raw in allowed else "unknown"


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))
