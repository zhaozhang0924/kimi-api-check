"""Built-in local Mock Kimi K3.1 Pro HTTP/SSE server for zero-key end-to-end selftest (passing & defect modes)."""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Set, Tuple

_FN_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,127}$")


class MockKimiState:
    """Thread-safe state shared across requests (tracks prefix hashes for realistic cache hits)."""

    def __init__(self, valid_api_key: str, mode: str = "passing") -> None:
        self.valid_api_key = valid_api_key
        self.mode = mode  # "passing" | "defect"
        self._lock = threading.Lock()
        self.cached_prefixes: Set[str] = set()
        self.request_count = 0

    def check_and_store_prefix(self, prefix_text: str) -> Tuple[int, int]:
        """Return (cached_tokens, cache_write_tokens)."""
        if len(prefix_text) < 400:
            return 0, 0
        # Key on first 512 chars + total prefix block signature
        key = f"{len(prefix_text)}:{prefix_text[:512]}"
        est_tokens = max(100, int(len(prefix_text) / 3.6))
        with self._lock:
            if self.mode == "defect":
                # Simulate broken cache (0 cached tokens)
                return 0, 0
            if key in self.cached_prefixes:
                return int(est_tokens * 0.94), 0
            self.cached_prefixes.add(key)
            return 0, est_tokens


def _est_tokens(obj: Any) -> int:
    s = json.dumps(obj, ensure_ascii=False)
    return max(12, int(len(s) / 3.6))


def _validate_chat_payload(body: Dict[str, Any], mode: str) -> Optional[str]:
    model = body.get("model")
    if not isinstance(model, str) or "nonexistent" in model:
        return f"Invalid model: {model}"

    messages = body.get("messages")
    if not isinstance(messages, list) or len(messages) == 0:
        return "messages must be a non-empty list"

    # Validate fixed sampling params (unless defect mode silently ignores them!)
    if mode != "defect":
        if "temperature" in body and body["temperature"] != 1.0:
            return "temperature is fixed to 1.0 for kimi-k3.1-pro"
        if "top_p" in body and body["top_p"] != 0.95:
            return "top_p is fixed to 0.95 for kimi-k3.1-pro"
        if "n" in body and body["n"] != 1:
            return "n is fixed to 1 for kimi-k3.1-pro"
        if "presence_penalty" in body and body["presence_penalty"] != 0:
            return "presence_penalty is fixed to 0 for kimi-k3.1-pro"
        if "frequency_penalty" in body and body["frequency_penalty"] != 0:
            return "frequency_penalty is fixed to 0 for kimi-k3.1-pro"

    # reasoning_effort
    if "reasoning_effort" in body and body["reasoning_effort"] not in ("low", "medium", "high", "max"):
        return f"Invalid reasoning_effort: {body['reasoning_effort']}"

    # thinking.type=disabled
    if isinstance(body.get("thinking"), dict) and body["thinking"].get("type") == "disabled":
        return "thinking cannot be disabled on kimi-k3.1-pro"

    # stop validation
    if "stop" in body and body["stop"] is not None:
        stops = body["stop"] if isinstance(body["stop"], list) else [body["stop"]]
        if len(stops) > 5:
            return "stop supports at most 5 sequences"
        for s in stops:
            if not isinstance(s, str) or len(s.encode("utf-8")) > 32:
                return "each stop sequence must be <= 32 bytes"

    # logprobs validation
    if "top_logprobs" in body:
        if not body.get("logprobs"):
            return "top_logprobs requires logprobs=true"
        tlp = body["top_logprobs"]
        if not isinstance(tlp, int) or tlp < 0 or tlp > 20:
            return "top_logprobs must be between 0 and 20"

    # prediction validation
    if "prediction" in body and isinstance(body["prediction"], dict):
        if body["prediction"].get("type") != "content":
            return "prediction.type must be 'content'"

    # response_format validation
    if "response_format" in body and body["response_format"] is not None:
        rf = body["response_format"]
        if not isinstance(rf, dict) or rf.get("type") not in ("text", "json_object", "json_schema"):
            return "invalid response_format.type"
        if rf["type"] == "json_schema":
            js = rf.get("json_schema")
            if not isinstance(js, dict) or not js.get("name") or not isinstance(js.get("schema"), dict):
                return "json_schema requires name and object schema"

    # prompt_cache_options validation
    if "prompt_cache_options" in body and isinstance(body["prompt_cache_options"], dict):
        pco = body["prompt_cache_options"]
        if "ttl" in pco and pco["ttl"] not in ("5m", "1h"):
            return f"invalid prompt_cache_options.ttl: {pco['ttl']}"

    # tools & tool_choice validation
    tools = body.get("tools") or []
    for t in tools:
        fn = (t or {}).get("function") or {}
        name = fn.get("name", "")
        if not isinstance(name, str) or not _FN_NAME_RE.match(name):
            return f"invalid tool function name: {name}"

    tc = body.get("tool_choice")
    if isinstance(tc, dict) and tc.get("type") == "function":
        return "named function tool_choice is incompatible with always-on thinking"

    # messages & multimodal validation
    for m in messages:
        if not isinstance(m, dict):
            return "message must be object"
        role = m.get("role")
        has_tools = "tools" in m
        if has_tools and m.get("content"):
            return "system tools message must not carry content"
        if has_tools:
            continue
        content = m.get("content")
        if role == "assistant" and m.get("tool_calls"):
            continue
        if content is None or (isinstance(content, str) and content == ""):
            return "standard message content must not be empty"
        if isinstance(content, list):
            for part in content:
                if not isinstance(part, dict) or not part.get("type"):
                    return "multimodal content part requires type"
                if "cache_control" in part:
                    return "explicit cache_control breakpoint not supported in Chat API"
                pt = part["type"]
                if pt == "text" and not part.get("text"):
                    return "text part requires text field"
                if pt == "image_url":
                    iu = part.get("image_url")
                    if iu is None:
                        return "image_url part requires image_url field"
                    url = iu.get("url") if isinstance(iu, dict) else iu
                    if not isinstance(url, str) or not url:
                        return "image_url.url is required"
                    if url.startswith("http://") or url.startswith("https://"):
                        return "public image URLs are rejected; use base64 or ms://"
                    if "image/svg+xml" in url:
                        return "SVG images are not supported"
                if pt == "video_url":
                    vu = part.get("video_url")
                    if vu is None:
                        return "video_url part requires video_url field"
                    url = vu.get("url") if isinstance(vu, dict) else vu
                    if not isinstance(url, str) or not url:
                        return "video_url.url is required"
    return None


def _compose_chat_answer(body: Dict[str, Any]) -> Tuple[str, str, Optional[List[Dict[str, Any]]], str]:
    """Return (reasoning, content, tool_calls, finish_reason)."""
    messages = body.get("messages") or []
    all_tools: List[Dict[str, Any]] = list(body.get("tools") or [])
    for m in messages:
        if isinstance(m, dict) and isinstance(m.get("tools"), list):
            all_tools.extend(m["tools"])

    last_user = ""
    has_tool_result = False
    tool_result_text = ""
    full_text_ctx = json.dumps(messages, ensure_ascii=False)
    for m in messages:
        if m.get("role") == "tool":
            has_tool_result = True
            tool_result_text = str(m.get("content") or "")
        elif m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, str):
                last_user = c
            elif isinstance(c, list):
                last_user = " ".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")

    reasoning = "首先分析用户请求与协议约束，确认字段与上下文信息，给出准确结果。"

    # Tool call logic
    tc_mode = body.get("tool_choice", "auto")
    if all_tools and tc_mode != "none" and not has_tool_result:
        should_call = tc_mode == "required" or ("调用" in last_user or "天气" in last_user)
        if should_call and "无需调用工具" not in last_user:
            fn = all_tools[0]["function"]
            fn_name = fn["name"]
            args = {"city": "成都"} if "成都" in last_user else {"city": "上海"}
            tcs = [{"id": f"call_{uuid.uuid4().hex[:10]}", "type": "function", "function": {"name": fn_name, "arguments": json.dumps(args, ensure_ascii=False)}}]
            return reasoning, "", tcs, "tool_calls"

    # Tool result follow-up
    if has_tool_result:
        return reasoning, f"根据工具返回结果，当前天气信息为：{tool_result_text}（温度 27℃）。", None, "stop"

    # Structured output
    rf = body.get("response_format") or {}
    if rf.get("type") == "json_object":
        return reasoning, json.dumps({"status": "ok", "code": 200}, ensure_ascii=False), None, "stop"
    if rf.get("type") == "json_schema":
        schema_name = (rf.get("json_schema") or {}).get("name", "")
        if "nested_anyof" in schema_name:
            ans = {"items": [{"name": "latency_ms", "value": 42}, {"name": "status", "value": "healthy"}]}
        elif "lang_info" in schema_name:
            ans = {"language": "Python", "year": 1991}
        else:
            ans = {"city": "北京", "population_million": 21.85}
        return reasoning, json.dumps(ans, ensure_ascii=False), None, "stop"

    # Stop truncation
    stops = body.get("stop") or []
    if isinstance(stops, str):
        stops = [stops]
    if "STOP_HERE" in stops:
        return reasoning, "ALPHA ", None, "stop"

    # Multimodal red detection
    if "data:image/png" in full_text_ctx or "data:video/mp4" in full_text_ctx:
        return reasoning, "红色", None, "stop"

    # Context memory check
    if "星海-αβγ-🚀-2026" in full_text_ctx and "复述" in last_user:
        return reasoning, "您刚才提供的代号是：星海-αβγ-🚀-2026。", None, "stop"

    # Partial mode
    if messages and messages[-1].get("role") == "assistant" and messages[-1].get("partial"):
        return reasoning, '"ok"}', None, "stop"

    if body.get("max_completion_tokens") == 1:
        return "", "OK", None, "length"

    return reasoning, "OK，已完成 Kimi K3.1 Pro 协议验证请求响应，当前服务运行正常。", None, "stop"


def _build_handler(state: MockKimiState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            return  # quiet

        def _send_json(self, status: int, data: Dict[str, Any], req_id: str) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("x-request-id", req_id)
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self) -> bool:
            auth = self.headers.get("Authorization") or ""
            xkey = self.headers.get("x-api-key") or ""
            expected = state.valid_api_key
            if auth == f"Bearer {expected}" or xkey == expected:
                return True
            return False

        def do_POST(self) -> None:
            req_id = f"req_{uuid.uuid4().hex[:12]}"
            state.request_count += 1
            if not self._check_auth():
                self._send_json(401, {"error": {"message": "Invalid API key", "type": "authentication_error"}}, req_id)
                return

            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length)
            try:
                body = json.loads(raw.decode("utf-8"))
            except Exception:
                self._send_json(400, {"error": {"message": "Malformed JSON body", "type": "invalid_request_error"}}, req_id)
                return

            if self.path.endswith("/chat/completions"):
                self._handle_chat(body, req_id)
            elif self.path.endswith("/responses"):
                self._handle_responses(body, req_id)
            elif self.path.endswith("/messages"):
                self._handle_messages(body, req_id)
            else:
                self._send_json(404, {"error": {"message": f"Unknown path: {self.path}"}}, req_id)

        def _handle_chat(self, body: Dict[str, Any], req_id: str) -> None:
            err = _validate_chat_payload(body, state.mode)
            if err:
                self._send_json(400, {"error": {"message": err, "type": "invalid_request_error"}}, req_id)
                return

            model_echo = "deepseek-r1-proxy-mismatch" if state.mode == "defect" else body.get("model", "kimi-k3.1-pro")
            reasoning, content, tool_calls, finish_reason = _compose_chat_answer(body)
            if state.mode == "defect":
                reasoning = ""  # simulate missing permanent thinking

            # Cache prefix check on messages[0]
            first_content = ""
            if body.get("messages"):
                c0 = body["messages"][0].get("content")
                if isinstance(c0, str):
                    first_content = c0
            cached_tok, cwrite_tok = state.check_and_store_prefix(first_content)
            prompt_tok = max(_est_tokens(body.get("messages")), cached_tok + 16)
            out_tok = 1 if body.get("max_completion_tokens") == 1 else max(16, int((len(content) + len(reasoning)) / 2.2))

            usage = {
                "prompt_tokens": prompt_tok,
                "completion_tokens": out_tok,
                "total_tokens": prompt_tok + out_tok,
                "prompt_tokens_details": {
                    "cached_tokens": cached_tok,
                    "cache_write_tokens": cwrite_tok,
                },
            }

            if body.get("stream"):
                self._stream_chat(req_id, model_echo, reasoning, content, tool_calls, finish_reason, usage, body)
                return

            msg: Dict[str, Any] = {"role": "assistant", "content": content if not tool_calls else None}
            if reasoning:
                msg["reasoning_content"] = reasoning
            if tool_calls:
                msg["tool_calls"] = tool_calls

            choice: Dict[str, Any] = {"index": 0, "message": msg, "finish_reason": finish_reason}
            if body.get("logprobs"):
                choice["logprobs"] = {"content": [{"token": "OK", "logprob": -0.05, "top_logprobs": [{"token": "OK", "logprob": -0.05}]}]}

            self._send_json(
                200,
                {
                    "id": f"chatcmpl-{req_id}",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": model_echo,
                    "choices": [choice],
                    "usage": usage,
                },
                req_id,
            )

        def _stream_chat(
            self,
            req_id: str,
            model_echo: str,
            reasoning: str,
            content: str,
            tool_calls: Optional[List[Dict[str, Any]]],
            finish_reason: str,
            usage: Dict[str, Any],
            body: Dict[str, Any],
        ) -> None:
            # In defect mode, add extra latency so TPOT/TTFT checks fail noticeably
            if state.mode == "defect":
                time.sleep(0.06)
            else:
                time.sleep(0.004)

            events: List[str] = []
            cid = f"chatcmpl-{req_id}"
            now = int(time.time())
            if reasoning:
                events.append(json.dumps({"id": cid, "object": "chat.completion.chunk", "created": now, "model": model_echo, "choices": [{"index": 0, "delta": {"role": "assistant", "reasoning_content": reasoning}, "finish_reason": None}]}, ensure_ascii=False))
            # Split content into 6 chunks for realistic TPOT calculation
            if content:
                step = max(1, len(content) // 6)
                for i in range(0, len(content), step):
                    chunk = content[i:i + step]
                    events.append(json.dumps({"id": cid, "object": "chat.completion.chunk", "created": now, "model": model_echo, "choices": [{"index": 0, "delta": {"content": chunk}, "finish_reason": None}]}, ensure_ascii=False))
            if tool_calls:
                events.append(json.dumps({"id": cid, "object": "chat.completion.chunk", "created": now, "model": model_echo, "choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, **tool_calls[0]}]}, "finish_reason": None}]}, ensure_ascii=False))
            events.append(json.dumps({"id": cid, "object": "chat.completion.chunk", "created": now, "model": model_echo, "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}]}, ensure_ascii=False))
            if (body.get("stream_options") or {}).get("include_usage"):
                events.append(json.dumps({"id": cid, "object": "chat.completion.chunk", "created": now, "model": model_echo, "choices": [], "usage": usage}, ensure_ascii=False))

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.send_header("x-request-id", req_id)
            self.end_headers()
            per_chunk_sleep = 0.055 if state.mode == "defect" else 0.002
            for ev in events:
                self.wfile.write(f"data: {ev}\n\n".encode("utf-8"))
                self.wfile.flush()
                time.sleep(per_chunk_sleep)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            self.close_connection = True

        def _handle_responses(self, body: Dict[str, Any], req_id: str) -> None:
            model_echo = "deepseek-r1-proxy-mismatch" if state.mode == "defect" else body.get("model", "kimi-k3.1-pro")
            # Validate reasoning.effort
            r_cfg = body.get("reasoning") or {}
            if "effort" in r_cfg and r_cfg["effort"] not in ("low", "medium", "high", "max"):
                self._send_json(400, {"error": {"message": "invalid reasoning.effort"}}, req_id)
                return
            # Known diff: json_object rejected by official
            tf = (body.get("text") or {}).get("format") or {}
            if tf.get("type") == "json_object" and state.mode != "defect":
                self._send_json(400, {"error": {"message": "text.format.type=json_object not supported on official Responses"}}, req_id)
                return

            inp = body.get("input")
            inp_str = json.dumps(inp, ensure_ascii=False)
            tools = body.get("tools") or []
            output_items: List[Dict[str, Any]] = [
                {"type": "reasoning", "id": f"rs_{req_id}", "summary": [{"type": "summary_text", "text": "分析 Responses 请求并返回结构化结果。"}]}
            ]
            if tools and "function_call_output" not in inp_str:
                output_items.append({"type": "function_call", "id": f"fc_{req_id}", "call_id": f"call_{req_id}", "name": tools[0]["name"], "arguments": '{"city":"武汉"}'})
                text_out = ""
            elif "function_call_output" in inp_str:
                text_out = "根据工具结果，武汉当前温度为 22℃。"
                output_items.append({"type": "message", "id": f"msg_{req_id}", "role": "assistant", "content": [{"type": "output_text", "text": text_out}]})
            elif tf.get("type") == "json_schema":
                text_out = json.dumps({"city": "北京", "rank": 1}, ensure_ascii=False)
                output_items.append({"type": "message", "id": f"msg_{req_id}", "role": "assistant", "content": [{"type": "output_text", "text": text_out}]})
            elif "data:image/png" in inp_str:
                text_out = "红色"
                output_items.append({"type": "message", "id": f"msg_{req_id}", "role": "assistant", "content": [{"type": "output_text", "text": text_out}]})
            else:
                text_out = "OK，Responses 协议响应正常（结果 5）。"
                output_items.append({"type": "message", "id": f"msg_{req_id}", "role": "assistant", "content": [{"type": "output_text", "text": text_out}]})

            usage = {"input_tokens": _est_tokens(inp), "output_tokens": 24, "total_tokens": _est_tokens(inp) + 24, "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0}}
            resp_obj = {"id": f"resp_{req_id}", "object": "response", "status": "completed", "model": model_echo, "output": output_items, "usage": usage}

            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Connection", "close")
                self.send_header("x-request-id", req_id)
                self.end_headers()
                seq = [
                    ("response.created", {"type": "response.created", "response": {"id": resp_obj["id"], "model": model_echo, "status": "in_progress"}}),
                    ("response.reasoning_summary_text.delta", {"type": "response.reasoning_summary_text.delta", "delta": "分析问题中..."}),
                    ("response.output_text.delta", {"type": "response.output_text.delta", "delta": text_out[:8]}),
                    ("response.output_text.delta", {"type": "response.output_text.delta", "delta": text_out[8:]}),
                    ("response.completed", {"type": "response.completed", "response": resp_obj}),
                ]
                for et, payload in seq:
                    self.wfile.write(f"event: {et}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    time.sleep(0.002)
                self.close_connection = True
                return

            self._send_json(200, resp_obj, req_id)

        def _handle_messages(self, body: Dict[str, Any], req_id: str) -> None:
            model_echo = "deepseek-r1-proxy-mismatch" if state.mode == "defect" else body.get("model", "kimi-k3.1-pro")
            msgs = body.get("messages") or []
            ctx = json.dumps(msgs, ensure_ascii=False)
            tools = body.get("tools") or []
            fmt = ((body.get("output_config") or {}).get("format") or {})

            content_blocks: List[Dict[str, Any]] = [
                {"type": "thinking", "thinking": "分析 Anthropic Messages 协议输入与上下文。", "signature": f"sig_{req_id}"}
            ]
            stop_reason = "end_turn"
            text_out = "OK，Messages 协议响应正常（56）。"

            if tools and "tool_result" not in ctx:
                content_blocks.append({"type": "tool_use", "id": f"toolu_{req_id}", "name": tools[0]["name"], "input": {"city": "重庆"}})
                stop_reason = "tool_use"
                text_out = ""
            elif "tool_result" in ctx:
                text_out = "根据工具结果，重庆当前温度为 31℃。"
                content_blocks.append({"type": "text", "text": text_out})
            elif fmt.get("type") == "json_schema":
                text_out = json.dumps({"ok": True, "count": 3}, ensure_ascii=False)
                content_blocks.append({"type": "text", "text": text_out})
            elif "STOP_TAG" in (body.get("stop_sequences") or []):
                text_out = "AAA "
                stop_reason = "stop_sequence"
                content_blocks.append({"type": "text", "text": text_out})
            elif '"media_type": "image/png"' in ctx:
                text_out = "红色"
                content_blocks.append({"type": "text", "text": text_out})
            elif "月影-2026" in ctx and "复述" in ctx:
                text_out = "刚才的代号是：月影-2026。"
                content_blocks.append({"type": "text", "text": text_out})
            else:
                content_blocks.append({"type": "text", "text": text_out})

            usage = {
                "input_tokens": _est_tokens(msgs),
                "output_tokens": 28,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0},
            }

            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Connection", "close")
                self.send_header("anthropic-request-id", req_id)
                self.end_headers()
                seq = [
                    ("message_start", {"type": "message_start", "message": {"id": f"msg_{req_id}", "type": "message", "role": "assistant", "model": model_echo, "usage": usage}}),
                    ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}}),
                    ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "思考过程..."}}),
                    ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": f"sig_{req_id}"}}),
                    ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                    ("content_block_start", {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}}),
                    ("content_block_delta", {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": text_out}}),
                    ("content_block_stop", {"type": "content_block_stop", "index": 1}),
                    ("message_delta", {"type": "message_delta", "delta": {"stop_reason": stop_reason}, "usage": {"output_tokens": 28}}),
                    ("message_stop", {"type": "message_stop"}),
                ]
                for et, payload in seq:
                    self.wfile.write(f"event: {et}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    time.sleep(0.002)
                self.close_connection = True
                return

            self._send_json(
                200,
                {
                    "id": f"msg_{req_id}",
                    "type": "message",
                    "role": "assistant",
                    "model": model_echo,
                    "content": content_blocks,
                    "stop_reason": stop_reason,
                    "usage": usage,
                },
                req_id,
            )

    return Handler


class MockKimiServer:
    """Context manager running MockKimiServer on a free local port."""

    def __init__(self, api_key: str = "sk-mock-kimi-selftest-secret-key", mode: str = "passing") -> None:
        self.state = MockKimiState(valid_api_key=api_key, mode=mode)
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _build_handler(self.state))
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> "MockKimiServer":
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._server.shutdown()
        self._server.server_close()
