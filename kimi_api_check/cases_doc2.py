"""All 92 test cases from Doc 2 (Kimi-K3.1-Pro-92项复测报告) with exact names, dimensions, levels, and verifiers."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from .http_client import ApiResponse, HttpClient
from .media import red_mp4_data_url, red_png_data_url, sample_svg_data_url


@dataclass
class CaseSpec:
    case_id: str
    name: str
    protocol: str  # chat | responses | messages
    dimension: str  # one of 11 Doc 2 dims
    compat_group: str  # one of 14 Doc 1 compat group keys
    level: str  # 必过 | 容忍
    source: str  # doc2 | doc1_ext
    runner: Callable[[HttpClient, str, str], Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]]
    doc1_core: bool = False  # True = part of Doc 1 focused baseline compatibility suite
    # runner returns (status, diagnosis, last_response, extra_meta)
    # status in: passed | failed | observed | skipped | blocked


# Curated 30 Chat cases that (together with the 23 extended/multi-protocol cases = 53 total)
# cover EVERY sub-requirement of 《Kimi-K3.1-Pro 供应商自测基线标准》 Section 2 (#1 ~ #14).
DOC1_CORE_DOC2_IDS = frozenset({
    "D2-04",  # #4 sampling_budget: frequency_penalty=0.1 reject
    "D2-07",  # #6 structured_output: json_schema missing schema reject
    "D2-08",  # #6 structured_output: json_schema.schema non-object reject
    "D2-09",  # #4 sampling_budget: max_completion_tokens=1048576
    "D2-10",  # #4 sampling_budget: max_completion_tokens=1 min budget
    "D2-11",  # #4 sampling_budget: max_completion_tokens=1048577 over-limit boundary
    "D2-12",  # #9 boundaries: empty message content reject
    "D2-13",  # #9 boundaries: empty messages reject
    "D2-15",  # #6 structured_output: Chat json_object
    "D2-17",  # #5 streaming: Chat SSE stream completeness
    "D2-18",  # #3 reasoning: default always-on thinking (reasoning_content + text)
    "D2-19",  # #7 tools: tool_choice=auto
    "D2-21",  # #7 tools: tool_choice=none
    "D2-22",  # #7 tools: tool_choice=required
    "D2-24",  # #2 usage_cache: Chat stream usage (include_usage=true)
    "D2-25",  # #4 sampling_budget: n=2 reject
    "D2-27",  # #7 tools: named function tool_choice reject (400)
    "D2-33",  # #4 sampling_budget: presence_penalty=0.1 reject
    "D2-36",  # #3 reasoning: reasoning_effort=high
    "D2-38",  # #3 reasoning: reasoning_effort=low
    "D2-39",  # #3 reasoning: reasoning_effort=max
    "D2-46",  # #4 sampling_budget: temperature=1.01 reject
    "D2-55",  # #9 boundaries: top_logprobs without logprobs reject
    "D2-57",  # #4 sampling_budget: top_p=0.96 reject
    "D2-59",  # #12 multimodal: base64 PNG visual semantics
    "D2-61",  # #12 multimodal: base64 MP4 video visual semantics
    "D2-69",  # #4 sampling_budget: temperature=1.0 official fixed value accept
    "D2-74",  # #4 sampling_budget: runtime stop truncation
    "D2-77",  # #1 protocols: explicit stream=false
    "D2-85",  # #12 multimodal: public URL reject
})

# 18-case Doc 1 smoke subset (strict subset of Doc 1 core cases)
SMOKE_CASE_IDS = frozenset({
    "D2-15", "D2-17", "D2-18", "D2-24", "D2-27", "D2-46", "D2-59", "D2-69", "D2-74", "D2-77", "D2-85",
    "EXT-C01", "EXT-C04", "EXT-C05", "EXT-C06", "EXT-C09", "EXT-R01", "EXT-M01",
})


WEATHER_TOOL: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "查询指定城市当前天气",
        "parameters": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名称"},
            },
            "required": ["city"],
            "additionalProperties": False,
        },
    },
}

CALC_TOOL: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "calc_sum",
        "description": "计算两个整数之和",
        "parameters": {
            "type": "object",
            "properties": {
                "a": {"type": "integer"},
                "b": {"type": "integer"},
            },
            "required": ["a", "b"],
        },
    },
}


def _long_cache_prefix(seed: str, target_chars: int = 8500) -> str:
    """Build a deterministic long prefix (~2500+ tokens) for Doc 2 cache hit tests."""
    unit = (
        f"[KIMI_CACHE_PREFIX_{seed}] 这是一段用于验证 Kimi K3.1 Pro 前缀缓存复用能力的确定性技术规格文档。"
        "包含协议字段校验、采样参数约束、结构化输出 Schema 验证、工具调用闭环与上下文一致性规范。"
        "Section Alpha-01: chat/responses/messages protocol parity and deterministic prefix KV reuse. "
    )
    repeats = max(1, (target_chars // len(unit)) + 1)
    return (unit * repeats)[:target_chars]


def _classify_response_error(res: ApiResponse) -> Optional[str]:
    if res.transport_error:
        return f"传输失败: {res.transport_error}"
    if res.status in (401, 403):
        return f"鉴权/权限受阻 (HTTP {res.status})"
    if res.status == 429:
        return f"限流受阻 (HTTP 429)"
    if res.status >= 500:
        return f"服务端异常 (HTTP {res.status})"
    if res.http200_error_body:
        return f"HTTP 200 隐藏错误体: {res.http200_error_body}"
    if res.stream_error:
        return f"SSE 流内错误: {res.stream_error}"
    return None


def _fail_or_observe(level: str, reason: str) -> Tuple[str, str]:
    if level == "容忍":
        return "observed", f"[容忍项未达预期] {reason}"
    return "failed", reason


def _make_expect_400(
    payload_builder: Callable[[str], Dict[str, Any]],
    level: str = "必过",
    note: str = "非法参数应返回 HTTP 400/422",
) -> Callable[[HttpClient, str, str], Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]]:
    def _run(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
        payload = payload_builder(model)
        res = client.request("chat", path, payload, stream=False)
        if res.transport_error:
            return "failed", f"传输失败: {res.transport_error}", res, {"request": payload}
        if res.status in (401, 403, 429):
            return "blocked", f"环境受阻 (HTTP {res.status})", res, {"request": payload}
        if res.status >= 500:
            return "failed", f"服务端返回 5xx (HTTP {res.status})，预期 400", res, {"request": payload}
        if res.status in (400, 422):
            return "passed", f"正确拒绝 (HTTP {res.status})", res, {"request": payload}
        st, msg = _fail_or_observe(level, f"预期 400 拒绝，实际返回 HTTP {res.status}（可能存在网关静默忽略/改写参数）")
        return st, msg, res, {"request": payload, "silent_ignore_suspect": res.status == 200}

    return _run


def _make_expect_200(
    payload_builder: Callable[[str], Dict[str, Any]],
    *,
    level: str = "必过",
    stream: bool = False,
    validator: Optional[Callable[[ApiResponse], Optional[str]]] = None,
) -> Callable[[HttpClient, str, str], Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]]:
    def _run(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
        payload = payload_builder(model)
        res = client.request("chat", path, payload, stream=stream)
        err = _classify_response_error(res)
        if err:
            st = "blocked" if res.status in (401, 403, 429) else "failed"
            return st, err, res, {"request": payload}
        if res.status != 200:
            st, msg = _fail_or_observe(level, f"预期 HTTP 200，实际 HTTP {res.status}")
            return st, msg, res, {"request": payload}
        if validator is not None:
            v_err = validator(res)
            if v_err:
                st, msg = _fail_or_observe(level, v_err)
                return st, msg, res, {"request": payload}
        return "passed", "通过", res, {"request": payload}

    return _run


def _validate_has_text(res: ApiResponse) -> Optional[str]:
    if not res.text_content.strip():
        return "响应缺少有效正文 content（仅有思考不代表完成任务）"
    return None


def _validate_has_reasoning_and_text(res: ApiResponse) -> Optional[str]:
    if not res.reasoning_content.strip():
        return "未检测到原生 reasoning_content 思考内容（K3.1 Pro 应始终开启思考）"
    if not res.text_content.strip():
        return "仅有思考内容，缺少有效最终回答 content"
    return None


def _validate_json_object(res: ApiResponse) -> Optional[str]:
    txt = res.text_content.strip()
    if not txt:
        return "正文为空，无法解析 JSON"
    try:
        obj = json.loads(txt)
    except Exception as exc:
        return f"正文不是合法 JSON: {exc}"
    if not isinstance(obj, dict):
        return f"预期 JSON Object，实际为 {type(obj).__name__}"
    return None


def _validate_json_schema_simple(res: ApiResponse) -> Optional[str]:
    err = _validate_json_object(res)
    if err:
        return err
    obj = json.loads(res.text_content.strip())
    if "city" not in obj or "population_million" not in obj:
        return f"缺少 schema 必填字段 city/population_million，实际 keys={list(obj.keys())}"
    if not isinstance(obj["city"], str) or not isinstance(obj["population_million"], (int, float)):
        return "字段类型不符合 schema 约束"
    return None


def _validate_json_schema_nested_anyof(res: ApiResponse) -> Optional[str]:
    err = _validate_json_object(res)
    if err:
        return err
    obj = json.loads(res.text_content.strip())
    if not isinstance(obj.get("items"), list) or len(obj["items"]) == 0:
        return "嵌套数组 items 缺失或为空"
    for item in obj["items"]:
        if not isinstance(item, dict) or "name" not in item or "value" not in item:
            return f"items 元素不符合 schema: {item}"
        if not isinstance(item["value"], (int, float, str)):
            return f"anyOf 字段 value 类型非法: {type(item['value']).__name__}"
    return None


def _validate_tool_called(expected_name: Optional[str] = None) -> Callable[[ApiResponse], Optional[str]]:
    def _v(res: ApiResponse) -> Optional[str]:
        if not res.tool_calls:
            return "未触发任何 tool_calls"
        tc = res.tool_calls[0]
        fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
        name = fn.get("name", "")
        if not name:
            return "tool_calls[].function.name 缺失"
        if expected_name and name != expected_name:
            return f"预期调用工具 {expected_name}，实际调用 {name}"
        args = fn.get("arguments", "")
        try:
            json.loads(args) if isinstance(args, str) else args
        except Exception as exc:
            return f"tool_calls arguments 不是合法 JSON: {exc}"
        return None

    return _v


def _validate_no_tool_called(res: ApiResponse) -> Optional[str]:
    if res.tool_calls:
        return f"tool_choice=none 时不应触发 tool_calls，实际触发 {len(res.tool_calls)} 个"
    return _validate_has_text(res)


def _validate_stream_complete(res: ApiResponse) -> Optional[str]:
    if res.stream_chunks <= 0:
        return "未收到任何流式 SSE chunk"
    if not res.stream_done:
        return "SSE 流未以 [DONE] 正常结束"
    if not res.finish_reason:
        return "流式末块缺少 finish_reason"
    if not res.text_content.strip() and not res.reasoning_content.strip():
        return "流式重组正文与思考内容均为空"
    return None


def _validate_usage_present(res: ApiResponse) -> Optional[str]:
    if not res.usage:
        return "响应缺少 usage 对象"
    if res.prompt_tokens is None or res.output_tokens is None:
        return f"usage 缺少 prompt_tokens/completion_tokens: {res.usage}"
    total = res.usage.get("total_tokens")
    if total is not None and total < (res.prompt_tokens + res.output_tokens):
        return f"total_tokens ({total}) 小于 prompt+completion"
    return None


def _validate_logprobs_present(res: ApiResponse) -> Optional[str]:
    body = res.body_json or {}
    choices = body.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        return "缺少 choices"
    lp = choices[0].get("logprobs")
    if not lp or not isinstance(lp, dict) or not lp.get("content"):
        return "logprobs=true 未返回 choices[0].logprobs.content 候选信息"
    return None


def _validate_stop_truncated(res: ApiResponse) -> Optional[str]:
    if "STOP_HERE" in res.text_content:
        return "输出中仍包含 stop 序列 STOP_HERE，未在 stop 处截断"
    if not res.text_content.strip():
        return "stop 截断后正文为空"
    return None


def _validate_visual_red(res: ApiResponse) -> Optional[str]:
    txt = (res.text_content + " " + res.reasoning_content).lower()
    if not res.text_content.strip():
        return "多模态请求缺少有效正文回答"
    if not any(k in txt for k in ("红", "red", "crimson", "scarlet")):
        return f"视觉语义核验未识别出纯红图像/视频（回复片段: {res.text_content[:80]}）"
    return None


def _make_cache_hit_runner(ttl_option: Optional[str] = None, level: str = "容忍") -> Callable[[HttpClient, str, str], Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]]:
    def _run(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
        seed = uuid.uuid4().hex[:8]
        prefix = _long_cache_prefix(seed)
        base_payload: Dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": prefix},
                {"role": "user", "content": "请简短回复“已收到”。"},
            ],
            "max_completion_tokens": 64,
        }
        if ttl_option:
            base_payload["prompt_cache_options"] = {"mode": "implicit", "ttl": ttl_option}

        # Warm call
        r1 = client.request("chat", path, base_payload, stream=False)
        err1 = _classify_response_error(r1)
        if err1:
            return ("blocked" if r1.status in (401, 403, 429) else "failed"), f"Warm 请求失败: {err1}", r1, {"request": base_payload}
        if r1.status != 200:
            st, msg = _fail_or_observe(level, f"Warm 请求返回 HTTP {r1.status}")
            return st, msg, r1, {"request": base_payload}

        # Probe call with byte-exact prefix + tail
        probe_payload = dict(base_payload)
        probe_payload["messages"] = [
            {"role": "system", "content": prefix},
            {"role": "user", "content": "请简短回复“已收到”。"},
            {"role": "assistant", "content": r1.text_content or "已收到"},
            {"role": "user", "content": "请再简短回复“二次确认”。"},
        ]
        r2 = client.request("chat", path, probe_payload, stream=False)
        err2 = _classify_response_error(r2)
        if err2:
            return ("blocked" if r2.status in (401, 403, 429) else "failed"), f"Probe 请求失败: {err2}", r2, {"request": probe_payload}
        if r2.status != 200:
            st, msg = _fail_or_observe(level, f"Probe 请求返回 HTTP {r2.status}")
            return st, msg, r2, {"request": probe_payload}
        if r2.cached_tokens is None:
            st, msg = _fail_or_observe(level, "Probe 响应未返回 cached_tokens 字段（缺失与 0 已区分）")
            return st, msg, r2, {"request": probe_payload, "warm_usage": r1.usage, "probe_usage": r2.usage}
        if r2.cached_tokens <= 0:
            st, msg = _fail_or_observe(level, f"Probe cached_tokens=0，重复长前缀未命中缓存 (prompt_tokens={r2.prompt_tokens})")
            return st, msg, r2, {"request": probe_payload, "warm_usage": r1.usage, "probe_usage": r2.usage}
        hit_pct = round(r2.cached_tokens * 100.0 / max(1, r2.prompt_tokens or 1), 2)
        return "passed", f"缓存命中 cached_tokens={r2.cached_tokens} ({hit_pct}%)", r2, {
            "request": probe_payload,
            "warm_usage": r1.usage,
            "probe_usage": r2.usage,
            "hit_pct": hit_pct,
        }

    return _run


def build_doc2_cases() -> List[CaseSpec]:
    """Return the exact 92 test cases from Doc 2 (Kimi-K3.1-Pro-92项复测报告)."""
    png_url = red_png_data_url()
    mp4_url = red_mp4_data_url()
    svg_url = sample_svg_data_url()

    simple_schema = {
        "name": "city_info",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "city": {"type": "string"},
                "population_million": {"type": "number"},
            },
            "required": ["city", "population_million"],
            "additionalProperties": False,
        },
    }

    nested_anyof_schema = {
        "name": "nested_anyof_result",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "value": {"anyOf": [{"type": "integer"}, {"type": "string"}]},
                        },
                        "required": ["name", "value"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["items"],
            "additionalProperties": False,
        },
    }

    def basic_msg(prompt: str = "请用一句话回答：1+1等于几？") -> List[Dict[str, Any]]:
        return [{"role": "user", "content": prompt}]

    cases: List[CaseSpec] = [
        # --- 1-3: 动态工具 ---
        CaseSpec(
            "D2-01", "K3.1 Pro · 动态工具 · system tools 消息可调用", "chat", "tools", "tools", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": [
                        {"role": "system", "tools": [WEATHER_TOOL]},
                        {"role": "user", "content": "请务必调用 get_weather 查询上海的天气。"},
                    ],
                    "max_completion_tokens": 256,
                },
                validator=_validate_tool_called("get_weather"),
            ),
        ),
        CaseSpec(
            "D2-02", "K3.1 Pro · 动态工具 · 与顶层全局工具并存", "chat", "tools", "tools", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "tools": [CALC_TOOL],
                    "messages": [
                        {"role": "system", "tools": [WEATHER_TOOL]},
                        {"role": "user", "content": "请调用 get_weather 查询北京天气。"},
                    ],
                    "max_completion_tokens": 256,
                },
                validator=_validate_tool_called(),
            ),
        ),
        CaseSpec(
            "D2-03", "K3.1 Pro · 动态工具 · tools 消息同时携带 content 应拒绝", "chat", "tools", "tools", "必过", "doc2",
            _make_expect_400(
                lambda m: {
                    "model": m,
                    "messages": [
                        {"role": "system", "content": "非法并存", "tools": [WEATHER_TOOL]},
                        {"role": "user", "content": "你好"},
                    ],
                },
            ),
        ),
        # --- 4-5: 固定采样 frequency_penalty ---
        CaseSpec(
            "D2-04", "K3.1 Pro · 固定采样 · frequency_penalty=0.1 应拒绝", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": basic_msg(), "frequency_penalty": 0.1}),
        ),
        CaseSpec(
            "D2-05", "K3.1 Pro · 固定采样 · frequency_penalty=-0.1 应拒绝", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": basic_msg(), "frequency_penalty": -0.1}),
        ),
        # --- 6-8: 结构化输出 负例 ---
        CaseSpec(
            "D2-06", "K3.1 Pro · 结构化输出 · Schema name 省略行为", "chat", "structured-output", "structured_output", "必过", "doc2",
            _make_expect_400(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("返回 JSON"),
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {"schema": {"type": "object", "properties": {"a": {"type": "string"}}}},
                    },
                },
            ),
        ),
        CaseSpec(
            "D2-07", "K3.1 Pro · 结构化输出 · json_schema 缺少 schema 应拒绝", "chat", "structured-output", "structured_output", "必过", "doc2",
            _make_expect_400(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("返回 JSON"),
                    "response_format": {"type": "json_schema", "json_schema": {"name": "no_schema"}},
                },
            ),
        ),
        CaseSpec(
            "D2-08", "K3.1 Pro · 结构化输出 · json_schema.schema 非对象应拒绝", "chat", "structured-output", "structured_output", "必过", "doc2",
            _make_expect_400(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("返回 JSON"),
                    "response_format": {"type": "json_schema", "json_schema": {"name": "bad_schema", "schema": "not-an-object"}},
                },
            ),
        ),
        # --- 9-11: 输出长度 ---
        CaseSpec(
            "D2-09", "K3.1 Pro · 输出长度 · 最大输出预算 1048576 自动调低并继续", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_200(
                lambda m: {"model": m, "messages": basic_msg("仅回复 OK"), "max_completion_tokens": 1048576},
                validator=_validate_has_text,
            ),
        ),
        CaseSpec(
            "D2-10", "K3.1 Pro · 输出长度 · max_completion_tokens=1 最小代表值", "chat", "parameters", "sampling_budget", "容忍", "doc2",
            _make_expect_200(
                lambda m: {"model": m, "messages": basic_msg("请输出一个词：OK"), "max_completion_tokens": 1},
                level="容忍",
                validator=lambda r: None if (r.output_tokens is None or r.output_tokens <= 4) else f"max_completion_tokens=1 但输出 {r.output_tokens} tokens",
            ),
        ),
        CaseSpec(
            "D2-11", "K3.1 Pro · 输出长度 · max_completion_tokens=1048577 请求接受", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_200(
                lambda m: {"model": m, "messages": basic_msg("仅回复 OK"), "max_completion_tokens": 1048577},
                validator=_validate_has_text,
            ),
        ),
        # --- 12-14: 消息边界 ---
        CaseSpec(
            "D2-12", "K3.1 Pro · 消息 · 标准消息空 content 应拒绝", "chat", "messages", "boundaries", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": [{"role": "user", "content": ""}]}),
        ),
        CaseSpec(
            "D2-13", "K3.1 Pro · 消息 · 空 messages 应拒绝", "chat", "messages", "boundaries", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": []}),
        ),
        CaseSpec(
            "D2-14", "K3.1 Pro · 消息 · 缺少 messages 应拒绝", "chat", "messages", "boundaries", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m}),
        ),
        # --- 15-16: 结构化输出正例 ---
        CaseSpec(
            "D2-15", "K3.1 Pro · 结构化输出 · JSON Object", "chat", "structured-output", "structured_output", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg('请严格返回 JSON 对象，包含字段 "status": "ok" 和 "code": 200。'),
                    "response_format": {"type": "json_object"},
                    "max_completion_tokens": 256,
                },
                validator=_validate_json_object,
            ),
        ),
        CaseSpec(
            "D2-16", "K3.1 Pro · 结构化输出 · JSON Schema", "chat", "structured-output", "structured_output", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("返回北京的城市名与常住人口（百万），必须满足 JSON Schema。"),
                    "response_format": {"type": "json_schema", "json_schema": simple_schema},
                    "max_completion_tokens": 256,
                },
                validator=_validate_json_schema_simple,
            ),
        ),
        # --- 17: 协议 Stream 完整性 ---
        CaseSpec(
            "D2-17", "K3.1 Pro · 协议 · Stream 完整性", "chat", "protocol", "streaming", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("请用两句话介绍量子计算。"),
                    "stream": True,
                    "max_completion_tokens": 256,
                },
                stream=True,
                validator=_validate_stream_complete,
            ),
        ),
        # --- 18: 思考 默认行为 ---
        CaseSpec(
            "D2-18", "K3.1 Pro · 思考 · 默认行为（K3.1 Pro 始终开启）", "chat", "reasoning", "reasoning", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("一个农场有鸡和兔共 10 只，脚共 28 只，请问兔有几只？"),
                    "max_completion_tokens": 512,
                },
                validator=_validate_has_reasoning_and_text,
            ),
        ),
        # --- 19-22: tool_choice ---
        CaseSpec(
            "D2-19", "K3.1 Pro · 工具调用 · tool_choice=auto", "chat", "tools", "tools", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("请调用 get_weather 查询深圳天气。"),
                    "tools": [WEATHER_TOOL],
                    "tool_choice": "auto",
                    "max_completion_tokens": 256,
                },
                validator=_validate_tool_called("get_weather"),
            ),
        ),
        CaseSpec(
            "D2-20", "K3.1 Pro · 工具调用 · tool_choice=default", "chat", "tools", "tools", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("请调用 get_weather 查询杭州天气。"),
                    "tools": [WEATHER_TOOL],
                    "max_completion_tokens": 256,
                },
                validator=_validate_tool_called("get_weather"),
            ),
        ),
        CaseSpec(
            "D2-21", "K3.1 Pro · 工具调用 · tool_choice=none", "chat", "tools", "tools", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("请告诉我北京常见气候特征，不要调用工具。"),
                    "tools": [WEATHER_TOOL],
                    "tool_choice": "none",
                    "max_completion_tokens": 256,
                },
                validator=_validate_no_tool_called,
            ),
        ),
        CaseSpec(
            "D2-22", "K3.1 Pro · 工具调用 · tool_choice=required", "chat", "tools", "tools", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("查询成都天气。"),
                    "tools": [WEATHER_TOOL],
                    "tool_choice": "required",
                    "max_completion_tokens": 256,
                },
                validator=_validate_tool_called("get_weather"),
            ),
        ),
        # --- 23-24: Usage 非流式 & 流式 ---
        CaseSpec(
            "D2-23", "K3.1 Pro · 协议 · Usage 非流式", "chat", "protocol", "usage_cache", "必过", "doc2",
            _make_expect_200(
                lambda m: {"model": m, "messages": basic_msg("简短回复 OK"), "stream": False, "max_completion_tokens": 128},
                validator=_validate_usage_present,
            ),
        ),
        CaseSpec(
            "D2-24", "K3.1 Pro · 协议 · Usage 流式", "chat", "protocol", "usage_cache", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("简短回复 OK"),
                    "stream": True,
                    "stream_options": {"include_usage": True},
                    "max_completion_tokens": 128,
                },
                stream=True,
                validator=lambda r: _validate_stream_complete(r) or _validate_usage_present(r),
            ),
        ),
        # --- 25-26: 固定采样 n ---
        CaseSpec(
            "D2-25", "K3.1 Pro · 固定采样 · n=2 应拒绝", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": basic_msg(), "n": 2}),
        ),
        CaseSpec(
            "D2-26", "K3.1 Pro · 固定采样 · n=0 应拒绝", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": basic_msg(), "n": 0}),
        ),
        # --- 27: 指定函数与始终思考不兼容 ---
        CaseSpec(
            "D2-27", "K3.1 Pro · 工具调用 · 指定函数与 K3.1 Pro 始终思考不兼容", "chat", "tools", "tools", "必过", "doc2",
            _make_expect_400(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("查询北京天气"),
                    "tools": [WEATHER_TOOL],
                    "tool_choice": {"type": "function", "function": {"name": "get_weather"}},
                },
            ),
        ),
        # --- 28: 不传采样参数 ---
        CaseSpec(
            "D2-28", "K3.1 Pro · 参数约束 · 不传采样参数（应接受）", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_200(
                lambda m: {"model": m, "messages": basic_msg("简短回复 OK"), "max_completion_tokens": 128},
                validator=_validate_has_text,
            ),
        ),
        # --- 29-32: Workflow (Partial Mode & Predicted Output) ---
        CaseSpec(
            "D2-29", "K3.1 Pro · Partial Mode · assistant 前缀续写", "chat", "workflow", "boundaries", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": [
                        {"role": "user", "content": "请续写这句代码注释，以 JSON 结尾"},
                        {"role": "assistant", "content": '{"result":', "partial": True},
                    ],
                    "max_completion_tokens": 128,
                },
                validator=_validate_has_text,
            ),
        ),
        CaseSpec(
            "D2-30", "K3.1 Pro · Predicted Output · 非法 type 应拒绝", "chat", "workflow", "boundaries", "必过", "doc2",
            _make_expect_400(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("输出 hello world"),
                    "prediction": {"type": "invalid_prediction_type", "content": "hello world"},
                },
            ),
        ),
        CaseSpec(
            "D2-31", "K3.1 Pro · Predicted Output · content 字符串", "chat", "workflow", "boundaries", "容忍", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("将变量名 foo 改为 bar：const foo = 1;"),
                    "prediction": {"type": "content", "content": "const bar = 1;"},
                    "max_completion_tokens": 128,
                },
                level="容忍",
                validator=_validate_has_text,
            ),
        ),
        CaseSpec(
            "D2-32", "K3.1 Pro · Predicted Output · content 文本对象数组", "chat", "workflow", "boundaries", "容忍", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("将变量名 a 改为 b：let a = 2;"),
                    "prediction": {"type": "content", "content": [{"type": "text", "text": "let b = 2;"}]},
                    "max_completion_tokens": 128,
                },
                level="容忍",
                validator=_validate_has_text,
            ),
        ),
        # --- 33-34: 固定采样 presence_penalty ---
        CaseSpec(
            "D2-33", "K3.1 Pro · 固定采样 · presence_penalty=0.1 应拒绝", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": basic_msg(), "presence_penalty": 0.1}),
        ),
        CaseSpec(
            "D2-34", "K3.1 Pro · 固定采样 · presence_penalty=-0.1 应拒绝", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": basic_msg(), "presence_penalty": -0.1}),
        ),
        # --- 35: prompt_cache_key ---
        CaseSpec(
            "D2-35", "K3.1 Pro · 缓存键 · prompt_cache_key 字符串应接受", "chat", "cache", "boundaries", "容忍", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("简短回复 OK"),
                    "prompt_cache_key": "kimi-check-cache-key-001",
                    "max_completion_tokens": 128,
                },
                level="容忍",
                validator=_validate_has_text,
            ),
        ),
        # --- 36-39: 推理强度 ---
        CaseSpec(
            "D2-36", "K3.1 Pro · 推理强度 · reasoning_effort=high", "chat", "reasoning-parameters", "reasoning", "必过", "doc2",
            _make_expect_200(
                lambda m: {"model": m, "messages": basic_msg("23 * 17 等于多少？"), "reasoning_effort": "high", "max_completion_tokens": 256},
                validator=_validate_has_reasoning_and_text,
            ),
        ),
        CaseSpec(
            "D2-37", "K3.1 Pro · 推理强度 · reasoning_effort=medium 请求接受", "chat", "reasoning-parameters", "reasoning", "必过", "doc2",
            _make_expect_200(
                lambda m: {"model": m, "messages": basic_msg("19 * 13 等于多少？"), "reasoning_effort": "medium", "max_completion_tokens": 256},
                validator=_validate_has_text,
            ),
        ),
        CaseSpec(
            "D2-38", "K3.1 Pro · 推理强度 · reasoning_effort=low", "chat", "reasoning-parameters", "reasoning", "必过", "doc2",
            _make_expect_200(
                lambda m: {"model": m, "messages": basic_msg("11 + 22 等于多少？"), "reasoning_effort": "low", "max_completion_tokens": 256},
                validator=_validate_has_text,
            ),
        ),
        CaseSpec(
            "D2-39", "K3.1 Pro · 推理强度 · reasoning_effort=max", "chat", "reasoning-parameters", "reasoning", "必过", "doc2",
            _make_expect_200(
                lambda m: {"model": m, "messages": basic_msg("31 * 29 等于多少？"), "reasoning_effort": "max", "max_completion_tokens": 512},
                validator=_validate_has_reasoning_and_text,
            ),
        ),
        # --- 40: response_format 非法类型 ---
        CaseSpec(
            "D2-40", "K3.1 Pro · 结构化输出 · response_format 非法类型应拒绝", "chat", "structured-output", "structured_output", "必过", "doc2",
            _make_expect_400(
                lambda m: {"model": m, "messages": basic_msg(), "response_format": {"type": "xml_invalid"}},
            ),
        ),
        # --- 41: safety_identifier ---
        CaseSpec(
            "D2-41", "K3.1 Pro · 安全标识 · safety_identifier 字符串应接受", "chat", "safety", "boundaries", "容忍", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("简短回复 OK"),
                    "safety_identifier": "eval-safety-user-001",
                    "max_completion_tokens": 128,
                },
                level="容忍",
                validator=_validate_has_text,
            ),
        ),
        # --- 42-45: Stop 边界 ---
        CaseSpec(
            "D2-42", "K3.1 Pro · Stop · 5 个字符串上边界", "chat", "parameters", "sampling_budget", "容忍", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("简短回复 OK"),
                    "stop": ["S1", "S2", "S3", "S4", "S5"],
                    "max_completion_tokens": 128,
                },
                level="容忍",
                validator=_validate_has_text,
            ),
        ),
        CaseSpec(
            "D2-43", "K3.1 Pro · Stop · 单项 33 字节应拒绝", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": basic_msg(), "stop": ["A" * 33]}),
        ),
        CaseSpec(
            "D2-44", "K3.1 Pro · Stop · 单字符串 32 字节边界", "chat", "parameters", "sampling_budget", "容忍", "doc2",
            _make_expect_200(
                lambda m: {"model": m, "messages": basic_msg("简短回复 OK"), "stop": ["A" * 32], "max_completion_tokens": 128},
                level="容忍",
                validator=_validate_has_text,
            ),
        ),
        CaseSpec(
            "D2-45", "K3.1 Pro · Stop · 6 个字符串应拒绝", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": basic_msg(), "stop": ["S1", "S2", "S3", "S4", "S5", "S6"]}),
        ),
        # --- 46-47: 固定采样 temperature ---
        CaseSpec(
            "D2-46", "K3.1 Pro · 固定采样 · temperature=1.01 应拒绝", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": basic_msg(), "temperature": 1.01}),
        ),
        CaseSpec(
            "D2-47", "K3.1 Pro · 固定采样 · temperature=0.99 应拒绝", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": basic_msg(), "temperature": 0.99}),
        ),
        # --- 48-51: 工具定义 函数名边界 ---
        CaseSpec(
            "D2-48", "K3.1 Pro · 工具定义 · 函数名 128 字符上边界", "chat", "tools", "tools", "容忍", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("简短回复 OK，无需调用工具。"),
                    "tools": [{"type": "function", "function": {"name": "a" * 128, "parameters": {"type": "object", "properties": {}}}}],
                    "max_completion_tokens": 128,
                },
                level="容忍",
            ),
        ),
        CaseSpec(
            "D2-49", "K3.1 Pro · 工具定义 · 函数名 129 字符应拒绝", "chat", "tools", "tools", "必过", "doc2",
            _make_expect_400(
                lambda m: {
                    "model": m,
                    "messages": basic_msg(),
                    "tools": [{"type": "function", "function": {"name": "a" * 129, "parameters": {"type": "object", "properties": {}}}}],
                },
            ),
        ),
        CaseSpec(
            "D2-50", "K3.1 Pro · 工具定义 · 函数名数字开头应拒绝", "chat", "tools", "tools", "必过", "doc2",
            _make_expect_400(
                lambda m: {
                    "model": m,
                    "messages": basic_msg(),
                    "tools": [{"type": "function", "function": {"name": "1_invalid_fn", "parameters": {"type": "object", "properties": {}}}}],
                },
            ),
        ),
        CaseSpec(
            "D2-51", "K3.1 Pro · 工具定义 · 函数名 1 字符下边界", "chat", "tools", "tools", "容忍", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("简短回复 OK，无需调用工具。"),
                    "tools": [{"type": "function", "function": {"name": "f", "parameters": {"type": "object", "properties": {}}}}],
                    "max_completion_tokens": 128,
                },
                level="容忍",
            ),
        ),
        # --- 52-56: Logprobs 边界 ---
        CaseSpec(
            "D2-52", "K3.1 Pro · Logprobs · top_logprobs=21 应拒绝", "chat", "parameters", "boundaries", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": basic_msg(), "logprobs": True, "top_logprobs": 21}),
        ),
        CaseSpec(
            "D2-53", "K3.1 Pro · Logprobs · top_logprobs=-1 应拒绝", "chat", "parameters", "boundaries", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": basic_msg(), "logprobs": True, "top_logprobs": -1}),
        ),
        CaseSpec(
            "D2-54", "K3.1 Pro · Logprobs · top_logprobs=0 下边界", "chat", "parameters", "boundaries", "容忍", "doc2",
            _make_expect_200(
                lambda m: {"model": m, "messages": basic_msg("简短回复 OK"), "logprobs": True, "top_logprobs": 0, "max_completion_tokens": 128},
                level="容忍",
                validator=_validate_has_text,
            ),
        ),
        CaseSpec(
            "D2-55", "K3.1 Pro · Logprobs · top_logprobs 缺少 logprobs=true 应拒绝", "chat", "parameters", "boundaries", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": basic_msg(), "top_logprobs": 3}),
        ),
        CaseSpec(
            "D2-56", "K3.1 Pro · Logprobs · top_logprobs=20 上边界", "chat", "parameters", "boundaries", "容忍", "doc2",
            _make_expect_200(
                lambda m: {"model": m, "messages": basic_msg("简短回复 OK"), "logprobs": True, "top_logprobs": 20, "max_completion_tokens": 128},
                level="容忍",
                validator=_validate_has_text,
            ),
        ),
        # --- 57-58: 固定采样 top_p ---
        CaseSpec(
            "D2-57", "K3.1 Pro · 固定采样 · top_p=0.96 应拒绝", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": basic_msg(), "top_p": 0.96}),
        ),
        CaseSpec(
            "D2-58", "K3.1 Pro · 固定采样 · top_p=0.94 应拒绝", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": basic_msg(), "top_p": 0.94}),
        ),
        # --- 59-68: 多模态图像/视频与字段必填 ---
        CaseSpec(
            "D2-59", "K3.1 Pro · 多模态图像 · image_url 对象形式", "chat", "multimodal", "multimodal", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": "这张纯色图片是什么颜色？请只回答红色、蓝色或绿色之一。"},
                                {"type": "image_url", "image_url": {"url": png_url}},
                            ],
                        }
                    ],
                    "max_completion_tokens": 128,
                },
                validator=_validate_visual_red,
            ),
        ),
        CaseSpec(
            "D2-60", "K3.1 Pro · 多模态图像 · image_url 字符串形式", "chat", "multimodal", "multimodal", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": "这张图片是什么颜色？请回答红色、蓝色或绿色。"},
                                {"type": "image_url", "image_url": png_url},
                            ],
                        }
                    ],
                    "max_completion_tokens": 128,
                },
                validator=_validate_visual_red,
            ),
        ),
        CaseSpec(
            "D2-61", "K3.1 Pro · 多模态视频 · video_url 对象形式", "chat", "multimodal", "multimodal", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": "这段纯色短视频的画面是什么颜色？请只回答红色、蓝色或绿色之一。"},
                                {"type": "video_url", "video_url": {"url": mp4_url}},
                            ],
                        }
                    ],
                    "max_completion_tokens": 128,
                },
                validator=_validate_visual_red,
            ),
        ),
        CaseSpec(
            "D2-62", "K3.1 Pro · 多模态视频 · video_url 字符串形式", "chat", "multimodal", "multimodal", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": "这段视频画面是什么颜色？请回答红色、蓝色或绿色。"},
                                {"type": "video_url", "video_url": mp4_url},
                            ],
                        }
                    ],
                    "max_completion_tokens": 128,
                },
                validator=_validate_visual_red,
            ),
        ),
        CaseSpec(
            "D2-63", "K3.1 Pro · 多模态字段 · type 必填", "chat", "multimodal", "multimodal", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": [{"role": "user", "content": [{"text": "缺少 type"}]}]}),
        ),
        CaseSpec(
            "D2-64", "K3.1 Pro · 多模态字段 · type=text 时 text 必填", "chat", "multimodal", "multimodal", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": [{"role": "user", "content": [{"type": "text"}]}]}),
        ),
        CaseSpec(
            "D2-65", "K3.1 Pro · 多模态字段 · type=image_url 时 image_url 必填", "chat", "multimodal", "multimodal", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": [{"role": "user", "content": [{"type": "image_url"}]}]}),
        ),
        CaseSpec(
            "D2-66", "K3.1 Pro · 多模态字段 · type=video_url 时 video_url 必填", "chat", "multimodal", "multimodal", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": [{"role": "user", "content": [{"type": "video_url"}]}]}),
        ),
        CaseSpec(
            "D2-67", "K3.1 Pro · 多模态字段 · image_url 对象内 url 必填", "chat", "multimodal", "multimodal", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {}}]}]}),
        ),
        CaseSpec(
            "D2-68", "K3.1 Pro · 多模态字段 · video_url 对象内 url 必填", "chat", "multimodal", "multimodal", "必过", "doc2",
            _make_expect_400(lambda m: {"model": m, "messages": [{"role": "user", "content": [{"type": "video_url", "video_url": {}}]}]}),
        ),
        # --- 69-73: 官方固定采样值接受 ---
        CaseSpec(
            "D2-69", "K3.1 Pro · 参数约束 · temperature=1.0（官方固定值，应接受）", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_200(lambda m: {"model": m, "messages": basic_msg("简短回复 OK"), "temperature": 1.0, "max_completion_tokens": 128}, validator=_validate_has_text),
        ),
        CaseSpec(
            "D2-70", "K3.1 Pro · 参数约束 · top_p=0.95（官方固定值，应接受）", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_200(lambda m: {"model": m, "messages": basic_msg("简短回复 OK"), "top_p": 0.95, "max_completion_tokens": 128}, validator=_validate_has_text),
        ),
        CaseSpec(
            "D2-71", "K3.1 Pro · 参数约束 · n=1（官方固定值，应接受）", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_200(lambda m: {"model": m, "messages": basic_msg("简短回复 OK"), "n": 1, "max_completion_tokens": 128}, validator=_validate_has_text),
        ),
        CaseSpec(
            "D2-72", "K3.1 Pro · 参数约束 · presence_penalty=0（官方固定值，应接受）", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_200(lambda m: {"model": m, "messages": basic_msg("简短回复 OK"), "presence_penalty": 0, "max_completion_tokens": 128}, validator=_validate_has_text),
        ),
        CaseSpec(
            "D2-73", "K3.1 Pro · 参数约束 · frequency_penalty=0（官方固定值，应接受）", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_200(lambda m: {"model": m, "messages": basic_msg("简短回复 OK"), "frequency_penalty": 0, "max_completion_tokens": 128}, validator=_validate_has_text),
        ),
        # --- 74: Stop 运行时截断 ---
        CaseSpec(
            "D2-74", "K3.1 Pro · Stop · 运行时输出应在 stop 序列处截断", "chat", "parameters", "sampling_budget", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("请严格依次输出文本：ALPHA STOP_HERE OMEGA"),
                    "stop": ["STOP_HERE"],
                    "max_completion_tokens": 128,
                },
                validator=_validate_stop_truncated,
            ),
        ),
        # --- 75: 缓存 重复长前缀 ---
        CaseSpec(
            "D2-75", "K3.1 Pro · 缓存 · 重复长前缀应报告 cached_tokens", "chat", "cache", "usage_cache", "容忍", "doc2",
            _make_cache_hit_runner(ttl_option=None, level="容忍"),
        ),
        # --- 76: 显式 text 默认格式 ---
        CaseSpec(
            "D2-76", "K3.1 Pro · 结构化输出 · 显式 text 默认格式", "chat", "structured-output", "structured_output", "必过", "doc2",
            _make_expect_200(
                lambda m: {"model": m, "messages": basic_msg("简短回复 OK"), "response_format": {"type": "text"}, "max_completion_tokens": 128},
                validator=_validate_has_text,
            ),
        ),
        # --- 77: 显式 stream=false ---
        CaseSpec(
            "D2-77", "K3.1 Pro · 协议 · 显式 stream=false", "chat", "protocol", "protocols", "必过", "doc2",
            _make_expect_200(
                lambda m: {"model": m, "messages": basic_msg("简短回复 OK"), "stream": False, "max_completion_tokens": 128},
                validator=_validate_has_text,
            ),
        ),
        # --- 78: Logprobs 候选信息 ---
        CaseSpec(
            "D2-78", "K3.1 Pro · Logprobs · logprobs=true 返回候选信息", "chat", "parameters", "boundaries", "容忍", "doc2",
            _make_expect_200(
                lambda m: {"model": m, "messages": basic_msg("简短回复 OK"), "logprobs": True, "top_logprobs": 2, "max_completion_tokens": 64},
                level="容忍",
                validator=_validate_logprobs_present,
            ),
        ),
        # --- 79-84: 缓存选项与负例 ---
        CaseSpec(
            "D2-79", "K3.1 Pro · 缓存 · mode=implicit", "chat", "cache", "usage_cache", "容忍", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("简短回复 OK"),
                    "prompt_cache_options": {"mode": "implicit"},
                    "max_completion_tokens": 128,
                },
                level="容忍",
                validator=_validate_has_text,
            ),
        ),
        CaseSpec(
            "D2-80", "K3.1 Pro · 缓存 · TTL=5m", "chat", "cache", "usage_cache", "容忍", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("简短回复 OK"),
                    "prompt_cache_options": {"mode": "implicit", "ttl": "5m"},
                    "max_completion_tokens": 128,
                },
                level="容忍",
                validator=_validate_has_text,
            ),
        ),
        CaseSpec(
            "D2-81", "K3.1 Pro · 缓存 · TTL=1h", "chat", "cache", "usage_cache", "容忍", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("简短回复 OK"),
                    "prompt_cache_options": {"mode": "implicit", "ttl": "1h"},
                    "max_completion_tokens": 128,
                },
                level="容忍",
                validator=_validate_has_text,
            ),
        ),
        CaseSpec(
            "D2-82", "K3.1 Pro · 缓存 · prompt_cache_options.mode=explicit 官方接受", "chat", "cache", "usage_cache", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("简短回复 OK"),
                    "prompt_cache_options": {"mode": "explicit"},
                    "max_completion_tokens": 128,
                },
                validator=_validate_has_text,
            ),
        ),
        CaseSpec(
            "D2-83", "K3.1 Pro · 缓存 · 非法 TTL 应拒绝", "chat", "cache", "usage_cache", "必过", "doc2",
            _make_expect_400(
                lambda m: {"model": m, "messages": basic_msg(), "prompt_cache_options": {"mode": "implicit", "ttl": "999y"}},
            ),
        ),
        CaseSpec(
            "D2-84", "K3.1 Pro · 缓存 · 显式缓存断点应拒绝", "chat", "cache", "usage_cache", "必过", "doc2",
            _make_expect_400(
                lambda m: {
                    "model": m,
                    "messages": [
                        {
                            "role": "user",
                            "content": [{"type": "text", "text": "测试缓存断点", "cache_control": {"type": "ephemeral"}}],
                        }
                    ],
                },
            ),
        ),
        # --- 85-86: 多模态图像拒绝 ---
        CaseSpec(
            "D2-85", "K3.1 Pro · 多模态图像 · 公网 URL 应拒绝", "chat", "multimodal", "multimodal", "必过", "doc2",
            _make_expect_400(
                lambda m: {
                    "model": m,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": "描述图片"},
                                {"type": "image_url", "image_url": {"url": "https://example.com/sample.png"}},
                            ],
                        }
                    ],
                },
            ),
        ),
        CaseSpec(
            "D2-86", "K3.1 Pro · 多模态图像 · SVG 应拒绝", "chat", "multimodal", "multimodal", "必过", "doc2",
            _make_expect_400(
                lambda m: {
                    "model": m,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": "描述图片"},
                                {"type": "image_url", "image_url": {"url": svg_url}},
                            ],
                        }
                    ],
                },
            ),
        ),
        # --- 87-89: 工具定义 strict / 缺 parameters ---
        CaseSpec(
            "D2-87", "K3.1 Pro · 工具定义 · strict=true", "chat", "tools", "tools", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("请调用 get_weather 查询广州天气。"),
                    "tools": [{
                        "type": "function",
                        "function": {**WEATHER_TOOL["function"], "strict": True},
                    }],
                    "max_completion_tokens": 256,
                },
                validator=_validate_tool_called("get_weather"),
            ),
        ),
        CaseSpec(
            "D2-88", "K3.1 Pro · 工具定义 · strict=false", "chat", "tools", "tools", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("请调用 get_weather 查询南京天气。"),
                    "tools": [{
                        "type": "function",
                        "function": {**WEATHER_TOOL["function"], "strict": False},
                    }],
                    "max_completion_tokens": 256,
                },
                validator=_validate_tool_called("get_weather"),
            ),
        ),
        CaseSpec(
            "D2-89", "K3.1 Pro · 工具定义 · 缺少 parameters 官方接受", "chat", "tools", "tools", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("简短回复 OK，无需调用工具。"),
                    "tools": [{"type": "function", "function": {"name": "ping_service", "description": "健康检查"}}],
                    "max_completion_tokens": 128,
                },
            ),
        ),
        # --- 90-91: 结构化输出 嵌套与 strict=false ---
        CaseSpec(
            "D2-90", "K3.1 Pro · 结构化输出 · 嵌套数组与 anyOf", "chat", "structured-output", "structured_output", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("返回 2 个指标项（items 数组），每项含 name 和 value（整数或字符串）。"),
                    "response_format": {"type": "json_schema", "json_schema": nested_anyof_schema},
                    "max_completion_tokens": 256,
                },
                validator=_validate_json_schema_nested_anyof,
            ),
        ),
        CaseSpec(
            "D2-91", "K3.1 Pro · 结构化输出 · strict=false 保证合法 JSON", "chat", "structured-output", "structured_output", "必过", "doc2",
            _make_expect_200(
                lambda m: {
                    "model": m,
                    "messages": basic_msg("返回上海的城市名和常住人口（百万）。"),
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {**simple_schema, "strict": False},
                    },
                    "max_completion_tokens": 256,
                },
                validator=_validate_json_object,
            ),
        ),
        # --- 92: 缓存 1h 重复长前缀命中 ---
        CaseSpec(
            "D2-92", "K3.1 Pro · 缓存 · 1h 重复长前缀命中", "chat", "cache", "usage_cache", "容忍", "doc2",
            _make_cache_hit_runner(ttl_option="1h", level="容忍"),
        ),
    ]

    assert len(cases) == 92, f"Expected exactly 92 Doc 2 cases, got {len(cases)}"
    for c in cases:
        if c.case_id in DOC1_CORE_DOC2_IDS:
            c.doc1_core = True
    return cases
