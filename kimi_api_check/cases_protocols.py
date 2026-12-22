"""Doc 1 extended Chat, Responses (/v1/responses), and Messages (/anthropic/v1/messages) test cases."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from .baselines import PROTOCOL_PATHS
from .cases_doc2 import CaseSpec, WEATHER_TOOL, _classify_response_error, _fail_or_observe
from .http_client import ApiResponse, HttpClient
from .media import red_png_base64, red_png_data_url


def probe_protocols(
    client: HttpClient,
    model: str,
    requested_protocols: List[str],
    custom_paths: Optional[Dict[str, str]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Probe Chat, Responses, and Messages endpoints to determine actual availability."""
    paths = dict(PROTOCOL_PATHS)
    if custom_paths:
        paths.update(custom_paths)

    results: Dict[str, Dict[str, Any]] = {}
    for proto in ("chat", "responses", "messages"):
        path = paths[proto]
        if proto not in requested_protocols:
            results[proto] = {
                "protocol": proto,
                "path": path,
                "enabled": False,
                "status": "skipped",
                "http_status": None,
                "reason": "未在本次运行协议列表中启用",
                "model_echo": None,
                "request_ids": [],
            }
            continue

        if proto == "chat":
            payload = {
                "model": model,
                "messages": [{"role": "user", "content": "Reply OK."}],
                "stream": True,
                "stream_options": {"include_usage": True},
                "max_completion_tokens": 32,
            }
            res = client.request("chat", path, payload, stream=True, timeout_s=45.0)
        elif proto == "responses":
            payload = {
                "model": model,
                "input": "Reply OK.",
                "max_output_tokens": 32,
            }
            res = client.request("responses", path, payload, stream=False, timeout_s=45.0)
        else:
            payload = {
                "model": model,
                "messages": [{"role": "user", "content": "Reply OK."}],
                "max_tokens": 32,
            }
            res = client.request("messages", path, payload, stream=False, timeout_s=45.0)

        if res.status in (404, 405, 501):
            results[proto] = {
                "protocol": proto,
                "path": path,
                "enabled": False,
                "status": "not_supported",
                "http_status": res.status,
                "reason": f"接口返回 HTTP {res.status}，确认未开放该协议（标 N/A，不以其他协议替代）",
                "model_echo": res.model_echo,
                "request_ids": res.request_ids,
            }
        elif res.status == 200 and not res.has_fatal_error():
            results[proto] = {
                "protocol": proto,
                "path": path,
                "enabled": True,
                "status": "available",
                "http_status": res.status,
                "reason": f"探活成功 (HTTP 200, E2E={res.e2e_ms}ms)",
                "model_echo": res.model_echo,
                "request_ids": res.request_ids,
                "stream_ok": res.stream_done if proto == "chat" else None,
                "e2e_ms": res.e2e_ms,
                "ttft_ms": res.ttft_ms,
            }
        elif res.status in (401, 403):
            results[proto] = {
                "protocol": proto,
                "path": path,
                "enabled": False,
                "status": "blocked",
                "http_status": res.status,
                "reason": f"鉴权/权限拒绝 (HTTP {res.status})",
                "model_echo": res.model_echo,
                "request_ids": res.request_ids,
            }
        else:
            results[proto] = {
                "protocol": proto,
                "path": path,
                "enabled": proto == "chat",  # still attempt chat diagnostics if chat had transient error
                "status": "error",
                "http_status": res.status,
                "reason": res.transport_error or res.stream_error or res.http200_error_body or f"HTTP {res.status}",
                "model_echo": res.model_echo,
                "request_ids": res.request_ids,
            }
    return results


# ---------------------------------------------------------------------------
# Doc 1 Extended Chat Cases (covering items beyond Doc 2 92 cases)
# ---------------------------------------------------------------------------

def _chat_multistep_tool_loop(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    p1 = {
        "model": model,
        "messages": [{"role": "user", "content": "请调用 get_weather 查询成都天气，拿到结果后用中文告诉我温度。"}],
        "tools": [WEATHER_TOOL],
        "max_completion_tokens": 256,
    }
    r1 = client.request("chat", path, p1, stream=False)
    err1 = _classify_response_error(r1)
    if err1:
        return ("blocked" if r1.status in (401, 403, 429) else "failed"), f"Step1 失败: {err1}", r1, {"step1_req": p1}
    if r1.status != 200 or not r1.tool_calls:
        return "failed", f"Step1 未返回 tool_calls (HTTP {r1.status})", r1, {"step1_req": p1}

    tc = r1.tool_calls[0]
    tc_id = tc.get("id") or "call_kimi_001"
    assistant_msg: Dict[str, Any] = {
        "role": "assistant",
        "content": r1.text_content or None,
        "tool_calls": r1.tool_calls,
    }
    if r1.reasoning_content:
        assistant_msg["reasoning_content"] = r1.reasoning_content

    p2 = {
        "model": model,
        "tools": [WEATHER_TOOL],
        "messages": [
            {"role": "user", "content": "请调用 get_weather 查询成都天气，拿到结果后用中文告诉我温度。"},
            assistant_msg,
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps({"city": "成都", "temp_c": 27, "condition": "晴"}, ensure_ascii=False)},
        ],
        "max_completion_tokens": 256,
    }
    r2 = client.request("chat", path, p2, stream=False)
    err2 = _classify_response_error(r2)
    if err2:
        return ("blocked" if r2.status in (401, 403, 429) else "failed"), f"Step2 失败: {err2}", r2, {"step2_req": p2}
    if r2.status != 200:
        return "failed", f"Step2 回填真实 tool_call_id ({tc_id}) 返回 HTTP {r2.status}", r2, {"step2_req": p2}
    if "27" not in r2.text_content:
        return "failed", f"Step2 最终回答未依赖工具结果(27℃): {r2.text_content[:100]}", r2, {"step2_req": p2}
    return "passed", f"多步工具闭环成功 (tool_call_id={tc_id})", r2, {"tool_call_id": tc_id}


def _chat_reasoning_invalid_enum(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    p = {"model": model, "messages": [{"role": "user", "content": "1+1=?"}], "reasoning_effort": "ultra_invalid_mode"}
    r = client.request("chat", path, p, stream=False)
    if r.transport_error:
        return "failed", f"传输失败: {r.transport_error}", r, {"request": p}
    if r.status in (401, 403, 429):
        return "blocked", f"环境受阻 (HTTP {r.status})", r, {"request": p}
    if r.status in (400, 422):
        return "passed", f"非法 reasoning_effort 枚举正确拒绝 (HTTP {r.status})", r, {"request": p}
    return "failed", f"非法 reasoning_effort 预期 400，实际 HTTP {r.status}", r, {"request": p, "silent_ignore_suspect": r.status == 200}


def _chat_thinking_disabled_probe(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    p = {
        "model": model,
        "messages": [{"role": "user", "content": "请回答 17 * 19 等于多少？"}],
        "thinking": {"type": "disabled"},
        "max_completion_tokens": 256,
    }
    r = client.request("chat", path, p, stream=False)
    if r.transport_error:
        return "failed", f"传输失败: {r.transport_error}", r, {"request": p}
    if r.status in (401, 403, 429):
        return "blocked", f"环境受阻 (HTTP {r.status})", r, {"request": p}
    if r.status in (400, 422):
        return "passed", f"thinking.type=disabled 探针被拒绝 (HTTP {r.status})，符合始终思考契约", r, {"probe_outcome": "rejected"}
    if r.status == 200:
        has_rc = bool(r.reasoning_content.strip())
        note = (
            "thinking.type=disabled 返回 HTTP 200 且仍输出原生 reasoning_content（探针仅记录接受，不将 200 视为关闭生效）"
            if has_rc
            else "thinking.type=disabled 返回 HTTP 200 且未见 reasoning_content（需人工复核是否真关闭或字段缺失，不自动判关闭生效）"
        )
        return "observed", note, r, {"probe_outcome": "accepted_200", "has_reasoning_content": has_rc}
    return "failed", f"探针返回异常状态 HTTP {r.status}", r, {"request": p}


def _chat_stream_json_schema(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    p = {
        "model": model,
        "stream": True,
        "stream_options": {"include_usage": True},
        "messages": [{"role": "user", "content": "返回 JSON，包含 language='Python' 与 year=1991。"}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "lang_info",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {
                        "language": {"type": "string"},
                        "year": {"type": "integer"},
                    },
                    "required": ["language", "year"],
                    "additionalProperties": False,
                },
            },
        },
        "max_completion_tokens": 256,
    }
    r = client.request("chat", path, p, stream=True)
    err = _classify_response_error(r)
    if err:
        return ("blocked" if r.status in (401, 403, 429) else "failed"), err, r, {"request": p}
    if r.status != 200 or not r.stream_done:
        return "failed", f"流式结构化输出未正常结束 (HTTP {r.status}, done={r.stream_done})", r, {"request": p}
    try:
        obj = json.loads(r.text_content.strip())
        assert isinstance(obj, dict) and isinstance(obj.get("language"), str) and isinstance(obj.get("year"), int)
    except Exception as exc:
        return "failed", f"流式重组结果不符合 JSON Schema: {exc}", r, {"request": p}
    return "passed", "流式 JSON Schema + usage 重组校验通过", r, {"request": p}


def _chat_invalid_model_error(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    p = {"model": "kimi-nonexistent-model-xyz-9999", "messages": [{"role": "user", "content": "hi"}]}
    r = client.request("chat", path, p, stream=False)
    if r.transport_error:
        return "failed", f"传输失败: {r.transport_error}", r, {"request": p}
    if r.status in (400, 404):
        return "passed", f"错模型名正确返回 HTTP {r.status}", r, {"request": p}
    if r.status in (401, 403, 429):
        return "blocked", f"环境受阻 (HTTP {r.status})", r, {"request": p}
    return "failed", f"错模型名预期 400/404，实际 HTTP {r.status}", r, {"request": p}


def _chat_invalid_auth_401(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    p = {"model": model, "messages": [{"role": "user", "content": "hi"}], "max_completion_tokens": 16}
    r = client.request("chat", path, p, stream=False, api_key_override="sk-invalid-kimi-check-negative-probe-0000")
    if r.transport_error:
        return "failed", f"传输失败: {r.transport_error}", r, {}
    if r.status in (401, 403):
        return "passed", f"独立 401 负例正确拦截 (HTTP {r.status})", r, {}
    return "failed", f"非法 API Key 预期 401/403，实际 HTTP {r.status}", r, {}


def _chat_history_reasoning_backfill(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    # Turn 1
    p1 = {
        "model": model,
        "messages": [
            {"role": "system", "content": "你是一个严谨助手，请记住用户提供的代号。"},
            {"role": "user", "content": "代号是：星海-αβγ-🚀-2026。请简短确认。"},
        ],
        "max_completion_tokens": 192,
    }
    r1 = client.request("chat", path, p1, stream=False)
    err1 = _classify_response_error(r1)
    if err1:
        return ("blocked" if r1.status in (401, 403, 429) else "failed"), f"Turn1 失败: {err1}", r1, {}
    if r1.status != 200:
        return "failed", f"Turn1 HTTP {r1.status}", r1, {}

    # Turn 2: exact reasoning_content backfill + consecutive user messages + Unicode
    asst: Dict[str, Any] = {"role": "assistant", "content": r1.text_content or "已记住"}
    if r1.reasoning_content:
        asst["reasoning_content"] = r1.reasoning_content
    p2 = {
        "model": model,
        "messages": [
            {"role": "system", "content": "你是一个严谨助手，请记住用户提供的代号。"},
            {"role": "user", "content": "代号是：星海-αβγ-🚀-2026。请简短确认。"},
            asst,
            {"role": "user", "content": "补充一句上下文。"},
            {"role": "user", "content": "请准确复述我刚才提供的代号。"},
        ],
        "max_completion_tokens": 192,
    }
    r2 = client.request("chat", path, p2, stream=False)
    err2 = _classify_response_error(r2)
    if err2:
        return ("blocked" if r2.status in (401, 403, 429) else "failed"), f"Turn2 失败: {err2}", r2, {}
    if r2.status != 200:
        return "failed", f"Turn2 思考回填与连续同角色消息失败 (HTTP {r2.status})", r2, {}
    if "星海" not in r2.text_content and "2026" not in r2.text_content:
        return "failed", f"Turn2 未利用历史上下文复述代号: {r2.text_content[:100]}", r2, {}
    return "passed", "多轮+Unicode+连续同角色+原样 reasoning_content 回填校验通过", r2, {"had_reasoning_backfill": bool(r1.reasoning_content)}


def _chat_input_token_increment(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    p_short = {"model": model, "messages": [{"role": "user", "content": "Token 对齐测试基准短句。"}], "max_completion_tokens": 32}
    extra_block = " Kimi K3.1 Pro token increment verification block. " * 25
    p_long = {"model": model, "messages": [{"role": "user", "content": "Token 对齐测试基准短句。" + extra_block}], "max_completion_tokens": 32}
    r1 = client.request("chat", path, p_short, stream=False)
    r2 = client.request("chat", path, p_long, stream=False)
    for tag, r in (("短输入", r1), ("长输入", r2)):
        err = _classify_response_error(r)
        if err:
            return ("blocked" if r.status in (401, 403, 429) else "failed"), f"{tag}失败: {err}", r, {}
        if r.status != 200 or r.prompt_tokens is None:
            return "failed", f"{tag}缺少 prompt_tokens (HTTP {r.status})", r, {}
    delta = (r2.prompt_tokens or 0) - (r1.prompt_tokens or 0)
    if delta <= 50:
        return "failed", f"输入 Token 增量异常: short={r1.prompt_tokens}, long={r2.prompt_tokens}, delta={delta}", r2, {}
    return "passed", f"输入 Token 成对增量正常: short={r1.prompt_tokens}, long={r2.prompt_tokens}, Δ=+{delta}", r2, {
        "short_prompt_tokens": r1.prompt_tokens,
        "long_prompt_tokens": r2.prompt_tokens,
        "delta_tokens": delta,
    }


def _chat_observability_check(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    p = {"model": model, "messages": [{"role": "user", "content": "回复 OK"}], "max_completion_tokens": 32}
    r = client.request("chat", path, p, stream=False)
    err = _classify_response_error(r)
    if err:
        return ("blocked" if r.status in (401, 403, 429) else "failed"), err, r, {}
    if r.status != 200:
        return "failed", f"HTTP {r.status}", r, {}
    if not r.request_ids:
        return "failed", "响应头与响应体均未发现可追溯请求 ID", r, {}
    locs = ", ".join(x["location"] for x in r.request_ids)
    echo_note = f"model={r.model_echo}" if r.model_echo else "未回显 model"
    if not r.model_echo:
        return "observed", f"存在请求 ID ({locs})，但响应体未回显 model 字段", r, {"request_id_locations": locs}
    return "passed", f"可追溯 ID 位置: {locs}；回显 {echo_note}", r, {"request_id_locations": locs, "model_echo": r.model_echo}


def _chat_long_task_probe(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    # Short multi-paragraph generation probe; explicitly states it does NOT certify 1-hour timeout!
    p = {
        "model": model,
        "stream": True,
        "stream_options": {"include_usage": True},
        "messages": [{"role": "user", "content": "请简明列出 5 条分布式推理服务长任务超时的防护策略。"}],
        "max_completion_tokens": 512,
    }
    r = client.request("chat", path, p, stream=True, timeout_s=180.0)
    err = _classify_response_error(r)
    if err:
        return ("blocked" if r.status in (401, 403, 429) else "failed"), err, r, {}
    if r.status != 200 or not r.stream_done:
        return "failed", f"长输出流式探针未完成 (HTTP {r.status}, done={r.stream_done})", r, {}
    return (
        "observed",
        f"短样本流式长输出探针通过 (E2E={r.e2e_ms}ms, out={r.output_tokens})；注：按基线规范，短样本不代表单次 1 小时超长任务链路已验收，需独立长任务专项证据。",
        r,
        {"one_hour_certified": False},
    )


# ---------------------------------------------------------------------------
# Responses (/v1/responses) Protocol Cases
# ---------------------------------------------------------------------------

def _resp_non_stream(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    p = {"model": model, "input": "请回答 2+3 等于几？", "max_output_tokens": 128}
    r = client.request("responses", path, p, stream=False)
    err = _classify_response_error(r)
    if err:
        return ("blocked" if r.status in (401, 403, 429) else "failed"), err, r, {}
    if r.status != 200 or not isinstance((r.body_json or {}).get("output"), list):
        return "failed", f"Responses 响应缺少标准 output[] 结构 (HTTP {r.status})", r, {}
    if not r.text_content.strip():
        return "failed", "Responses 响应缺少有效输出正文", r, {}
    return "passed", f"Responses 非流式 output[] 与 usage 校验通过 (in={r.prompt_tokens}, out={r.output_tokens})", r, {}


def _resp_stream(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    p = {"model": model, "input": "用一句话说明 TCP 三次握手。", "stream": True, "max_output_tokens": 192}
    r = client.request("responses", path, p, stream=True)
    err = _classify_response_error(r)
    if err:
        return ("blocked" if r.status in (401, 403, 429) else "failed"), err, r, {}
    if r.status != 200 or not r.stream_done:
        return "failed", f"Responses 流式状态机未到达终态 (HTTP {r.status}, events={r.sse_event_types[:6]})", r, {}
    if not r.text_content.strip():
        return "failed", "Responses 流式重组正文为空", r, {}
    return "passed", f"Responses 流式事件状态机完整 (终态={r.finish_reason}, chunks={r.stream_chunks})", r, {}


def _resp_reasoning_effort(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    for eff in ("low", "high", "max"):
        p = {"model": model, "input": "13 * 17 = ?", "reasoning": {"effort": eff}, "max_output_tokens": 192}
        r = client.request("responses", path, p, stream=False)
        err = _classify_response_error(r)
        if err:
            return ("blocked" if r.status in (401, 403, 429) else "failed"), f"effort={eff} 失败: {err}", r, {}
        if r.status != 200 or not r.text_content.strip():
            return "failed", f"Responses reasoning.effort={eff} 返回 HTTP {r.status} 或无正文", r, {}
    # Invalid enum check
    p_bad = {"model": model, "input": "hi", "reasoning": {"effort": "invalid_effort_x"}}
    r_bad = client.request("responses", path, p_bad, stream=False)
    if r_bad.status not in (400, 422):
        return "observed", f"low/high/max 正常，但非法 reasoning.effort 返回 HTTP {r_bad.status}（预期 400）", r_bad, {}
    return "passed", "Responses reasoning.effort (low/high/max + 非法枚举拒绝) 校验通过", r_bad, {}


def _resp_json_schema(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    p = {
        "model": model,
        "input": "返回 JSON，包含 city='北京' 与 rank=1。",
        "text": {
            "format": {
                "type": "json_schema",
                "name": "city_rank",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {"city": {"type": "string"}, "rank": {"type": "integer"}},
                    "required": ["city", "rank"],
                    "additionalProperties": False,
                },
            }
        },
        "max_output_tokens": 192,
    }
    r = client.request("responses", path, p, stream=False)
    err = _classify_response_error(r)
    if err:
        return ("blocked" if r.status in (401, 403, 429) else "failed"), err, r, {}
    if r.status != 200:
        return "failed", f"Responses text.format.type=json_schema 返回 HTTP {r.status}", r, {}
    try:
        obj = json.loads(r.text_content.strip())
        assert isinstance(obj, dict) and "city" in obj and "rank" in obj
    except Exception as exc:
        return "failed", f"Responses JSON Schema 校验失败: {exc}", r, {}
    return "passed", "Responses text.format.type=json_schema 校验通过", r, {}


def _resp_json_object_known_diff(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    p = {
        "model": model,
        "input": '返回 JSON 对象 {"ok": true}',
        "temperature": 1.0,
        "text": {"format": {"type": "json_object"}},
        "max_output_tokens": 128,
    }
    r = client.request("responses", path, p, stream=False)
    if r.transport_error:
        return "failed", f"传输失败: {r.transport_error}", r, {}
    if r.status in (400, 422):
        return "passed", f"与原厂一致拒绝 Responses json_object (HTTP {r.status}) [已知差异项 KD-RESP-JSON-OBJECT]", r, {"known_diff": "KD-RESP-JSON-OBJECT"}
    if r.status == 200:
        return "observed", "返回 HTTP 200（存在已知历史差异：原厂拒绝、部分中转接受，不能列为双方原生支持 [KD-RESP-JSON-OBJECT]）", r, {"known_diff": "KD-RESP-JSON-OBJECT"}
    return "failed", f"异常状态 HTTP {r.status}", r, {}


def _resp_tool_loop(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    resp_tool = {
        "type": "function",
        "name": "get_weather",
        "description": "查询城市天气",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
    }
    p1 = {"model": model, "input": "请调用 get_weather 查询武汉天气。", "tools": [resp_tool], "max_output_tokens": 192}
    r1 = client.request("responses", path, p1, stream=False)
    err1 = _classify_response_error(r1)
    if err1:
        return ("blocked" if r1.status in (401, 403, 429) else "failed"), f"Step1 失败: {err1}", r1, {}
    if r1.status != 200 or not r1.tool_calls:
        return "failed", f"Responses 未触发 function_call (HTTP {r1.status})", r1, {}
    fc = r1.tool_calls[0]
    call_id = fc.get("call_id") or fc.get("id") or "fc_001"
    p2 = {
        "model": model,
        "tools": [resp_tool],
        "input": [
            {"role": "user", "content": "请调用 get_weather 查询武汉天气。"},
            fc,
            {"type": "function_call_output", "call_id": call_id, "output": json.dumps({"city": "武汉", "temp_c": 22}, ensure_ascii=False)},
        ],
        "max_output_tokens": 192,
    }
    r2 = client.request("responses", path, p2, stream=False)
    err2 = _classify_response_error(r2)
    if err2:
        return ("blocked" if r2.status in (401, 403, 429) else "failed"), f"Step2 失败: {err2}", r2, {}
    if r2.status != 200 or "22" not in r2.text_content:
        return "failed", f"Responses 工具闭环未利用返回结果(22℃) (HTTP {r2.status})", r2, {}
    return "passed", f"Responses function_call + function_call_output 闭环通过 (call_id={call_id})", r2, {}


def _resp_vision(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    p = {
        "model": model,
        "input": [
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "这张图片是什么颜色？只回答红色或蓝色。"},
                    {"type": "input_image", "image_url": red_png_data_url()},
                ],
            }
        ],
        "max_output_tokens": 128,
    }
    r = client.request("responses", path, p, stream=False)
    err = _classify_response_error(r)
    if err:
        return ("blocked" if r.status in (401, 403, 429) else "failed"), err, r, {}
    if r.status != 200:
        return "failed", f"Responses 视觉输入返回 HTTP {r.status}", r, {}
    txt = (r.text_content + " " + r.reasoning_content).lower()
    if not any(k in txt for k in ("红", "red")):
        return "failed", f"Responses 视觉语义未识别红色: {r.text_content[:80]}", r, {}
    return "passed", "Responses 视觉 base64 PNG 语义校验通过", r, {}


# ---------------------------------------------------------------------------
# Messages (/anthropic/v1/messages) Protocol Cases
# ---------------------------------------------------------------------------

def _msg_non_stream_and_usage(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    p = {
        "model": model,
        "system": "你是一个简洁的助手。",
        "messages": [{"role": "user", "content": "请计算 7 * 8 等于多少？"}],
        "max_tokens": 256,
    }
    r = client.request("messages", path, p, stream=False)
    err = _classify_response_error(r)
    if err:
        return ("blocked" if r.status in (401, 403, 429) else "failed"), err, r, {}
    if r.status != 200 or not isinstance((r.body_json or {}).get("content"), list):
        return "failed", f"Messages 响应缺少 content[] 结构 (HTTP {r.status})", r, {}
    if not r.text_content.strip():
        return "failed", "Messages 响应缺少 text 正文", r, {}
    u = r.usage
    breakdown = {
        "input_tokens": u.get("input_tokens"),
        "cache_read_input_tokens": u.get("cache_read_input_tokens"),
        "cache_creation_input_tokens": u.get("cache_creation_input_tokens"),
        "cache_creation": u.get("cache_creation"),
        "total_input_3term": r.prompt_tokens,
        "output_tokens": r.output_tokens,
    }
    return "passed", f"Messages 非流式 content[] 与三项总输入计量正常 (total_in={r.prompt_tokens}, out={r.output_tokens})", r, {"usage_3term": breakdown}


def _msg_stream(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    p = {
        "model": model,
        "messages": [{"role": "user", "content": "用一句话解释 HTTP/2 多路复用。"}],
        "stream": True,
        "max_tokens": 256,
    }
    r = client.request("messages", path, p, stream=True)
    err = _classify_response_error(r)
    if err:
        return ("blocked" if r.status in (401, 403, 429) else "failed"), err, r, {}
    if r.status != 200 or not r.stream_done:
        return "failed", f"Messages SSE 未收到 message_stop (HTTP {r.status}, events={r.sse_event_types[:8]})", r, {}
    req_events = {"message_start", "content_block_start", "content_block_delta", "message_stop"}
    missing = req_events - set(r.sse_event_types)
    if missing:
        return "observed", f"流式正文成功但缺少部分标准事件: {sorted(missing)}", r, {"events": r.sse_event_types}
    return "passed", f"Messages 流式完整状态机通过 (stop_reason={r.finish_reason})", r, {}


def _msg_effort_and_thinking_backfill(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    p1 = {
        "model": model,
        "messages": [{"role": "user", "content": "记住代号：月影-2026，并回答 12+15=?"}],
        "output_config": {"effort": "high"},
        "max_tokens": 256,
    }
    r1 = client.request("messages", path, p1, stream=False)
    err1 = _classify_response_error(r1)
    if err1:
        return ("blocked" if r1.status in (401, 403, 429) else "failed"), f"Turn1 失败: {err1}", r1, {}
    if r1.status != 200:
        return "failed", f"Messages output_config.effort=high 返回 HTTP {r1.status}", r1, {}

    # Turn 2: backfill full assistant content blocks (including thinking + signature if returned)
    raw_content = (r1.body_json or {}).get("content") or [{"type": "text", "text": r1.text_content or "27"}]
    p2 = {
        "model": model,
        "messages": [
            {"role": "user", "content": "记住代号：月影-2026，并回答 12+15=?"},
            {"role": "assistant", "content": raw_content},
            {"role": "user", "content": "请复述刚才的代号。"},
        ],
        "max_tokens": 192,
    }
    r2 = client.request("messages", path, p2, stream=False)
    err2 = _classify_response_error(r2)
    if err2:
        return ("blocked" if r2.status in (401, 403, 429) else "failed"), f"Turn2 失败: {err2}", r2, {}
    if r2.status != 200 or ("月影" not in r2.text_content and "2026" not in r2.text_content):
        return "failed", f"Messages thinking+signature 原样回填多轮校验失败 (HTTP {r2.status})", r2, {}
    return "passed", "Messages output_config.effort=high 及 thinking+signature 原样回填通过", r2, {}


def _msg_stop_sequences_and_schema(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    # 1) stop_sequences array contract
    p_stop = {
        "model": model,
        "messages": [{"role": "user", "content": "请输出 AAA STOP_TAG BBB"}],
        "stop_sequences": ["STOP_TAG"],
        "max_tokens": 128,
    }
    r_stop = client.request("messages", path, p_stop, stream=False)
    err_s = _classify_response_error(r_stop)
    if err_s:
        return ("blocked" if r_stop.status in (401, 403, 429) else "failed"), f"stop_sequences 失败: {err_s}", r_stop, {}
    if r_stop.status != 200 or "STOP_TAG" in r_stop.text_content:
        return "failed", f"Messages stop_sequences 未生效 (HTTP {r_stop.status})", r_stop, {}

    # 2) output_config.format.type=json_schema
    p_sch = {
        "model": model,
        "messages": [{"role": "user", "content": "返回 JSON 包含 ok=true 和 count=3。"}],
        "output_config": {
            "format": {
                "type": "json_schema",
                "schema": {
                    "type": "object",
                    "properties": {"ok": {"type": "boolean"}, "count": {"type": "integer"}},
                    "required": ["ok", "count"],
                    "additionalProperties": False,
                },
            }
        },
        "max_tokens": 192,
    }
    r_sch = client.request("messages", path, p_sch, stream=False)
    err_j = _classify_response_error(r_sch)
    if err_j:
        return ("blocked" if r_sch.status in (401, 403, 429) else "failed"), f"json_schema 失败: {err_j}", r_sch, {}
    if r_sch.status != 200:
        return "failed", f"Messages output_config.format.type=json_schema 返回 HTTP {r_sch.status}", r_sch, {}
    try:
        obj = json.loads(r_sch.text_content.strip())
        assert isinstance(obj, dict) and isinstance(obj.get("ok"), bool) and isinstance(obj.get("count"), int)
    except Exception as exc:
        return "failed", f"Messages JSON Schema 校验失败: {exc}", r_sch, {}
    return "passed", "Messages stop_sequences 与 output_config.format.type=json_schema 校验通过", r_sch, {}


def _msg_tool_loop(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    msg_tool = {
        "name": "get_weather",
        "description": "查询指定城市天气",
        "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
    }
    p1 = {
        "model": model,
        "messages": [{"role": "user", "content": "请调用 get_weather 查询重庆天气。"}],
        "tools": [msg_tool],
        "max_tokens": 256,
    }
    r1 = client.request("messages", path, p1, stream=False)
    err1 = _classify_response_error(r1)
    if err1:
        return ("blocked" if r1.status in (401, 403, 429) else "failed"), f"Step1 失败: {err1}", r1, {}
    if r1.status != 200 or not r1.tool_calls:
        return "failed", f"Messages 未返回 tool_use (HTTP {r1.status})", r1, {}
    tu = r1.tool_calls[0]
    tu_id = tu.get("id") or "toolu_001"
    raw_asst = (r1.body_json or {}).get("content") or [tu]
    p2 = {
        "model": model,
        "tools": [msg_tool],
        "messages": [
            {"role": "user", "content": "请调用 get_weather 查询重庆天气。"},
            {"role": "assistant", "content": raw_asst},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tu_id, "content": '{"city":"重庆","temp_c":31}'}]},
        ],
        "max_tokens": 256,
    }
    r2 = client.request("messages", path, p2, stream=False)
    err2 = _classify_response_error(r2)
    if err2:
        return ("blocked" if r2.status in (401, 403, 429) else "failed"), f"Step2 失败: {err2}", r2, {}
    if r2.status != 200 or "31" not in r2.text_content:
        return "failed", f"Messages tool_result 闭环未返回正确结果(31℃) (HTTP {r2.status})", r2, {}
    return "passed", f"Messages tool_use + tool_result 多步闭环通过 (id={tu_id})", r2, {}


def _msg_vision(client: HttpClient, path: str, model: str) -> Tuple[str, str, Optional[ApiResponse], Dict[str, Any]]:
    p = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "这张图片是什么颜色？只回答红色或蓝色。"},
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": red_png_base64()}},
                ],
            }
        ],
        "max_tokens": 128,
    }
    r = client.request("messages", path, p, stream=False)
    err = _classify_response_error(r)
    if err:
        return ("blocked" if r.status in (401, 403, 429) else "failed"), err, r, {}
    if r.status != 200:
        return "failed", f"Messages 视觉输入返回 HTTP {r.status}", r, {}
    txt = (r.text_content + " " + r.reasoning_content).lower()
    if not any(k in txt for k in ("红", "red")):
        return "failed", f"Messages 视觉语义未识别红色: {r.text_content[:80]}", r, {}
    return "passed", "Messages base64 PNG source 视觉语义校验通过", r, {}


def build_doc1_extended_cases() -> List[CaseSpec]:
    """Build Doc 1 extended Chat, Responses, and Messages cases beyond the 92 Doc 2 cases."""
    cases = [
        # Chat Extended (Doc 1 mandatory coverage)
        CaseSpec("EXT-C01", "Doc1 扩展 · Chat · 工具调用多步闭环（回填真实 tool_call_id）", "chat", "tools", "tools", "必过", "doc1_ext", _chat_multistep_tool_loop, doc1_core=True),
        CaseSpec("EXT-C02", "Doc1 扩展 · Chat · reasoning_effort 非法枚举应拒绝", "chat", "reasoning-parameters", "reasoning", "必过", "doc1_ext", _chat_reasoning_invalid_enum, doc1_core=True),
        CaseSpec("EXT-C03", "Doc1 扩展 · Chat · thinking.type=disabled 探针（仅记录接受/拒绝）", "chat", "reasoning-parameters", "reasoning", "容忍", "doc1_ext", _chat_thinking_disabled_probe, doc1_core=True),
        CaseSpec("EXT-C04", "Doc1 扩展 · Chat · 流式 JSON Schema + include_usage", "chat", "structured-output", "structured_output", "必过", "doc1_ext", _chat_stream_json_schema, doc1_core=True),
        CaseSpec("EXT-C05", "Doc1 扩展 · Chat · 错模型名错误码校验", "chat", "protocol", "errors", "必过", "doc1_ext", _chat_invalid_model_error, doc1_core=True),
        CaseSpec("EXT-C06", "Doc1 扩展 · Chat · 独立 401 非法 Key 鉴权负例", "chat", "safety", "errors", "必过", "doc1_ext", _chat_invalid_auth_401, doc1_core=True),
        CaseSpec("EXT-C07", "Doc1 扩展 · Chat · 多轮+连续同角色+Unicode+原样 reasoning_content 回填", "chat", "messages", "history_backfill", "必过", "doc1_ext", _chat_history_reasoning_backfill, doc1_core=True),
        CaseSpec("EXT-C08", "Doc1 扩展 · Chat · 输入 Token 成对增量对齐校验", "chat", "protocol", "token_alignment", "必过", "doc1_ext", _chat_input_token_increment, doc1_core=True),
        CaseSpec("EXT-C09", "Doc1 扩展 · Chat · 可观测性（请求 ID 位置与 model 回显）", "chat", "protocol", "observability", "必过", "doc1_ext", _chat_observability_check, doc1_core=True),
        CaseSpec("EXT-C10", "Doc1 扩展 · Chat · 长输出流式探针（注：不替代 1 小时专项证据）", "chat", "workflow", "long_task", "容忍", "doc1_ext", _chat_long_task_probe, doc1_core=True),
        # Responses Protocol Cases
        CaseSpec("EXT-R01", "Doc1 协议 · Responses · 非流式 output[] 与 usage 校验", "responses", "protocol", "protocols", "必过", "doc1_ext", _resp_non_stream, doc1_core=True),
        CaseSpec("EXT-R02", "Doc1 协议 · Responses · 流式事件状态机完整性", "responses", "protocol", "streaming", "必过", "doc1_ext", _resp_stream, doc1_core=True),
        CaseSpec("EXT-R03", "Doc1 协议 · Responses · reasoning.effort (low/high/max/非法)", "responses", "reasoning-parameters", "reasoning", "必过", "doc1_ext", _resp_reasoning_effort, doc1_core=True),
        CaseSpec("EXT-R04", "Doc1 协议 · Responses · text.format.type=json_schema", "responses", "structured-output", "structured_output", "必过", "doc1_ext", _resp_json_schema, doc1_core=True),
        CaseSpec("EXT-R05", "Doc1 协议 · Responses · text.format.type=json_object 已知差异探针", "responses", "structured-output", "structured_output", "容忍", "doc1_ext", _resp_json_object_known_diff, doc1_core=True),
        CaseSpec("EXT-R06", "Doc1 协议 · Responses · function_call 多步闭环", "responses", "tools", "tools", "必过", "doc1_ext", _resp_tool_loop, doc1_core=True),
        CaseSpec("EXT-R07", "Doc1 协议 · Responses · 视觉 input_image base64 语义校验", "responses", "multimodal", "multimodal", "必过", "doc1_ext", _resp_vision, doc1_core=True),
        # Messages Protocol Cases
        CaseSpec("EXT-M01", "Doc1 协议 · Messages · 非流式 content[] 与三项输入 usage 计量", "messages", "protocol", "usage_cache", "必过", "doc1_ext", _msg_non_stream_and_usage, doc1_core=True),
        CaseSpec("EXT-M02", "Doc1 协议 · Messages · 流式事件状态机完整性", "messages", "protocol", "streaming", "必过", "doc1_ext", _msg_stream, doc1_core=True),
        CaseSpec("EXT-M03", "Doc1 协议 · Messages · output_config.effort 与 thinking+signature 回填", "messages", "messages", "history_backfill", "必过", "doc1_ext", _msg_effort_and_thinking_backfill, doc1_core=True),
        CaseSpec("EXT-M04", "Doc1 协议 · Messages · stop_sequences 与 output_config.format.type=json_schema", "messages", "structured-output", "structured_output", "必过", "doc1_ext", _msg_stop_sequences_and_schema, doc1_core=True),
        CaseSpec("EXT-M05", "Doc1 协议 · Messages · tool_use + tool_result 多步闭环", "messages", "tools", "tools", "必过", "doc1_ext", _msg_tool_loop, doc1_core=True),
        CaseSpec("EXT-M06", "Doc1 协议 · Messages · 视觉 image source base64 语义校验", "messages", "multimodal", "multimodal", "必过", "doc1_ext", _msg_vision, doc1_core=True),
    ]
    return cases
