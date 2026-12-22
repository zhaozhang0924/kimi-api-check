"""Pure stdlib HTTP + SSE streaming client for Chat, Responses, and Messages protocols."""

from __future__ import annotations

import http.client
import json
import socket
import ssl
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from .redaction import Redactor

REQUEST_ID_HEADERS = (
    "x-request-id",
    "msh-request-id",
    "x-msh-request-id",
    "request-id",
    "anthropic-request-id",
    "x-trace-id",
    "trace-id",
    "x-tt-logid",
    "x-amzn-requestid",
    "cf-ray",
)


@dataclass
class ApiResponse:
    protocol: str
    url: str
    status: int = 0
    headers: Dict[str, str] = field(default_factory=dict)
    request_ids: List[Dict[str, str]] = field(default_factory=list)
    body_json: Optional[Dict[str, Any]] = None
    body_text: str = ""
    raw_sse_events: List[Dict[str, Any]] = field(default_factory=list)
    stream_done: bool = False
    stream_error: Optional[str] = None
    http200_error_body: Optional[str] = None
    transport_error: Optional[str] = None
    e2e_ms: float = 0.0
    ttft_ms: Optional[float] = None
    tpot_ms: Optional[float] = None
    stream_chunks: int = 0
    # Reconstructed fields across protocols
    model_echo: Optional[str] = None
    text_content: str = ""
    reasoning_content: str = ""
    reasoning_signature: Optional[str] = None
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    finish_reason: Optional[str] = None
    usage: Dict[str, Any] = field(default_factory=dict)
    output_tokens: Optional[int] = None
    prompt_tokens: Optional[int] = None
    cached_tokens: Optional[int] = None
    cache_write_tokens: Optional[int] = None
    sse_event_types: List[str] = field(default_factory=list)

    def has_fatal_error(self) -> bool:
        return bool(self.transport_error or self.stream_error or self.http200_error_body or self.status >= 500)


def join_url(base_url: str, path: str) -> str:
    base = base_url.rstrip("/")
    p = path if path.startswith("/") else "/" + path
    # Avoid duplicating /v1 when base_url already ends with /v1 and path starts with /v1/
    if base.endswith("/v1") and p.startswith("/v1/"):
        return base + p[3:]
    if base.endswith("/anthropic/v1") and p.startswith("/anthropic/v1/"):
        return base + p[len("/anthropic/v1"):]
    if base.endswith("/v1") and p.startswith("/anthropic/v1/"):
        return base[:-3] + p
    return base + p


def _extract_request_ids(headers: Dict[str, str], body: Optional[Dict[str, Any]]) -> List[Dict[str, str]]:
    found: List[Dict[str, str]] = []
    lower_headers = {k.lower(): v for k, v in headers.items()}
    for hk in REQUEST_ID_HEADERS:
        if hk in lower_headers and lower_headers[hk]:
            found.append({"location": f"header:{hk}", "value": str(lower_headers[hk])})
    if isinstance(body, dict):
        for bk in ("id", "request_id", "trace_id"):
            val = body.get(bk)
            if isinstance(val, str) and val:
                found.append({"location": f"body:{bk}", "value": val})
        resp_obj = body.get("response")
        if isinstance(resp_obj, dict) and isinstance(resp_obj.get("id"), str):
            found.append({"location": "body:response.id", "value": resp_obj["id"]})
    return found


def _extract_usage(protocol: str, usage: Optional[Dict[str, Any]]) -> Tuple[Optional[int], Optional[int], Optional[int], Optional[int]]:
    """Return (prompt_tokens, output_tokens, cached_tokens, cache_write_tokens).
    Distinguishes missing (None) vs explicit 0.
    """
    if not isinstance(usage, dict):
        return None, None, None, None
    if protocol == "chat":
        pt = usage.get("prompt_tokens")
        ot = usage.get("completion_tokens")
        details = usage.get("prompt_tokens_details") if isinstance(usage.get("prompt_tokens_details"), dict) else {}
        cached = details.get("cached_tokens") if "cached_tokens" in details else usage.get("cached_tokens")
        cwrite = details.get("cache_write_tokens") if "cache_write_tokens" in details else usage.get("cache_write_tokens")
        return pt, ot, cached, cwrite
    if protocol == "responses":
        pt = usage.get("input_tokens")
        ot = usage.get("output_tokens")
        details = usage.get("input_tokens_details") if isinstance(usage.get("input_tokens_details"), dict) else {}
        cached = details.get("cached_tokens") if "cached_tokens" in details else usage.get("cached_tokens")
        cwrite = details.get("cache_write_tokens") if "cache_write_tokens" in details else usage.get("cache_write_tokens")
        return pt, ot, cached, cwrite
    if protocol == "messages":
        # Doc 1: Messages total input = input_tokens + cache_read_input_tokens + cache_creation_input_tokens
        inp = usage.get("input_tokens")
        ot = usage.get("output_tokens")
        cread = usage.get("cache_read_input_tokens")
        ccreate = usage.get("cache_creation_input_tokens")
        if inp is not None:
            total_in = int(inp) + int(cread or 0) + int(ccreate or 0)
        else:
            total_in = None
        return total_in, ot, cread, ccreate
    return None, None, None, None


def _parse_non_stream_body(protocol: str, res: ApiResponse, data: Dict[str, Any]) -> None:
    # Detect HTTP 200 error body
    if res.status == 200 and (
        ("error" in data and data["error"])
        or (data.get("type") == "error")
        or (data.get("status") == "failed" and protocol == "responses")
    ):
        res.http200_error_body = json.dumps(data.get("error", data), ensure_ascii=False)[:400]

    res.model_echo = data.get("model") if isinstance(data.get("model"), str) else None
    usage = data.get("usage")
    if isinstance(usage, dict):
        res.usage = usage
        res.prompt_tokens, res.output_tokens, res.cached_tokens, res.cache_write_tokens = _extract_usage(protocol, usage)

    if protocol == "chat":
        choices = data.get("choices")
        if isinstance(choices, list) and choices:
            ch = choices[0] if isinstance(choices[0], dict) else {}
            res.finish_reason = ch.get("finish_reason")
            msg = ch.get("message") if isinstance(ch.get("message"), dict) else {}
            if isinstance(msg.get("content"), str):
                res.text_content = msg["content"]
            elif isinstance(msg.get("content"), list):
                res.text_content = "".join(
                    p.get("text", "") for p in msg["content"] if isinstance(p, dict) and isinstance(p.get("text"), str)
                )
            rc = msg.get("reasoning_content") or msg.get("reasoning")
            if isinstance(rc, str):
                res.reasoning_content = rc
            tcs = msg.get("tool_calls")
            if isinstance(tcs, list):
                res.tool_calls = tcs
    elif protocol == "responses":
        res.finish_reason = data.get("status")
        output = data.get("output")
        if isinstance(output, list):
            texts: List[str] = []
            reasonings: List[str] = []
            for item in output:
                if not isinstance(item, dict):
                    continue
                itype = item.get("type")
                if itype == "message":
                    for part in item.get("content") or []:
                        if isinstance(part, dict) and part.get("type") in ("output_text", "text"):
                            texts.append(str(part.get("text") or ""))
                elif itype == "reasoning":
                    for s in item.get("summary") or []:
                        if isinstance(s, dict) and isinstance(s.get("text"), str):
                            reasonings.append(s["text"])
                    for c in item.get("content") or []:
                        if isinstance(c, dict) and isinstance(c.get("text"), str):
                            reasonings.append(c["text"])
                    if isinstance(item.get("text"), str):
                        reasonings.append(item["text"])
                elif itype in ("function_call", "custom_tool_call"):
                    res.tool_calls.append(item)
            res.text_content = "".join(texts)
            res.reasoning_content = "\n".join(reasonings)
        if not res.text_content and isinstance(data.get("output_text"), str):
            res.text_content = data["output_text"]
    elif protocol == "messages":
        res.finish_reason = data.get("stop_reason")
        content = data.get("content")
        if isinstance(content, list):
            texts = []
            reasonings = []
            for blk in content:
                if not isinstance(blk, dict):
                    continue
                btype = blk.get("type")
                if btype == "text" and isinstance(blk.get("text"), str):
                    texts.append(blk["text"])
                elif btype == "thinking":
                    if isinstance(blk.get("thinking"), str):
                        reasonings.append(blk["thinking"])
                    if isinstance(blk.get("signature"), str):
                        res.reasoning_signature = blk["signature"]
                elif btype == "tool_use":
                    res.tool_calls.append(blk)
            res.text_content = "".join(texts)
            res.reasoning_content = "\n".join(reasonings)


class HttpClient:
    """Thread-safe pure-stdlib HTTP/SSE client."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        redactor: Optional[Redactor] = None,
        extra_headers: Optional[Dict[str, str]] = None,
        timeout_s: float = 180.0,
        verify_ssl: bool = True,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.redactor = redactor or Redactor(secrets=[api_key])
        self.extra_headers = dict(extra_headers or {})
        self.timeout_s = timeout_s
        self.verify_ssl = verify_ssl

    def _build_headers(self, protocol: str, api_key_override: Optional[str] = None, stream: bool = False) -> Dict[str, str]:
        key = self.api_key if api_key_override is None else api_key_override
        headers: Dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if stream else "application/json",
            "User-Agent": "kimi-api-check/1.0",
        }
        if key:
            if protocol == "messages":
                headers["x-api-key"] = key
                headers["Authorization"] = f"Bearer {key}"
                headers["anthropic-version"] = "2023-06-01"
            else:
                headers["Authorization"] = f"Bearer {key}"
        elif protocol == "messages":
            headers["anthropic-version"] = "2023-06-01"
        headers.update(self.extra_headers)
        return headers

    def request(
        self,
        protocol: str,
        path: str,
        payload: Dict[str, Any],
        *,
        stream: bool = False,
        timeout_s: Optional[float] = None,
        api_key_override: Optional[str] = None,
        method: str = "POST",
    ) -> ApiResponse:
        full_url = join_url(self.base_url, path)
        parsed = urlparse(full_url)
        host = parsed.hostname or ""
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        req_path = parsed.path or "/"
        if parsed.query:
            req_path += "?" + parsed.query

        res = ApiResponse(protocol=protocol, url=self.redactor.mask_url(full_url))
        headers = self._build_headers(protocol, api_key_override=api_key_override, stream=stream)
        body_bytes = b"" if method == "GET" else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        to = timeout_s if timeout_s is not None else self.timeout_s

        t0 = time.perf_counter()
        conn: Optional[http.client.HTTPConnection] = None
        try:
            if parsed.scheme == "https":
                ctx = ssl.create_default_context() if self.verify_ssl else ssl._create_unverified_context()
                conn = http.client.HTTPSConnection(host, port, timeout=to, context=ctx)
            else:
                conn = http.client.HTTPConnection(host, port, timeout=to)

            conn.request(method, req_path, body=body_bytes if method != "GET" else None, headers=headers)
            resp = conn.getresponse()
            res.status = resp.status
            res.headers = {k: v for k, v in resp.getheaders()}
            ctype = (resp.getheader("Content-Type") or "").lower()

            if stream and resp.status == 200 and ("event-stream" in ctype or payload.get("stream")):
                self._consume_sse(protocol, resp, res, t0)
            else:
                raw = resp.read()
                res.e2e_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                text = raw.decode("utf-8", errors="replace")
                res.body_text = text
                try:
                    parsed_body = json.loads(text)
                    if isinstance(parsed_body, dict):
                        res.body_json = parsed_body
                        _parse_non_stream_body(protocol, res, parsed_body)
                except json.JSONDecodeError:
                    if res.status == 200 and text.strip():
                        res.http200_error_body = f"Non-JSON 200 response: {text[:200]}"
            res.request_ids = _extract_request_ids(res.headers, res.body_json)
        except (socket.timeout, TimeoutError) as exc:
            res.e2e_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            res.transport_error = f"Timeout after {to}s: {exc}"
        except Exception as exc:
            res.e2e_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            res.transport_error = f"{type(exc).__name__}: {self.redactor.redact_text(str(exc), 300)}"
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        return res

    def _consume_sse(
        self,
        protocol: str,
        resp: http.client.HTTPResponse,
        res: ApiResponse,
        t0: float,
    ) -> None:
        text_parts: List[str] = []
        reasoning_parts: List[str] = []
        tool_acc: Dict[int, Dict[str, Any]] = {}
        msg_blocks: Dict[int, Dict[str, Any]] = {}
        cur_event: Optional[str] = None
        first_token_t: Optional[float] = None
        last_token_t: Optional[float] = None
        content_chunk_count = 0
        raw_lines: List[str] = []

        while True:
            line_b = resp.readline()
            if not line_b:
                break
            line = line_b.decode("utf-8", errors="replace").rstrip("\r\n")
            if len(raw_lines) < 40:
                raw_lines.append(line)
            if not line:
                cur_event = None
                continue
            if line.startswith(":"):
                continue
            if line.startswith("event:"):
                cur_event = line[6:].strip()
                res.sse_event_types.append(cur_event)
                if cur_event == "error":
                    res.stream_error = "SSE event: error"
                continue
            if not line.startswith("data:"):
                # Could be raw JSON error body returned with 200 despite stream=true
                if line.startswith("{"):
                    try:
                        maybe = json.loads(line)
                        if isinstance(maybe, dict) and ("error" in maybe or maybe.get("type") == "error"):
                            res.stream_error = json.dumps(maybe, ensure_ascii=False)[:300]
                    except Exception:
                        pass
                continue

            data_str = line[5:].strip()
            if data_str == "[DONE]":
                res.stream_done = True
                continue

            try:
                ev = json.loads(data_str)
            except json.JSONDecodeError:
                continue
            if not isinstance(ev, dict):
                continue

            res.stream_chunks += 1
            if len(res.raw_sse_events) < 25:
                res.raw_sse_events.append(ev)

            ev_type = cur_event or ev.get("type") or ""
            if ev_type and (not res.sse_event_types or res.sse_event_types[-1] != ev_type):
                res.sse_event_types.append(str(ev_type))

            # Detect in-stream errors across all protocols
            if ev.get("error") or ev_type in ("error", "response.failed"):
                res.stream_error = json.dumps(ev.get("error") or ev, ensure_ascii=False)[:400]

            if isinstance(ev.get("model"), str) and not res.model_echo:
                res.model_echo = ev["model"]
            if isinstance(ev.get("id"), str) and res.body_json is None:
                res.body_json = {"id": ev["id"], "model": res.model_echo}

            now = time.perf_counter()
            got_token = False

            if protocol == "chat":
                if isinstance(ev.get("usage"), dict):
                    res.usage = ev["usage"]
                    res.prompt_tokens, res.output_tokens, res.cached_tokens, res.cache_write_tokens = _extract_usage("chat", ev["usage"])
                choices = ev.get("choices")
                if isinstance(choices, list) and choices:
                    ch = choices[0] if isinstance(choices[0], dict) else {}
                    if ch.get("finish_reason"):
                        res.finish_reason = ch["finish_reason"]
                    delta = ch.get("delta") if isinstance(ch.get("delta"), dict) else {}
                    c_delta = delta.get("content")
                    r_delta = delta.get("reasoning_content") or delta.get("reasoning")
                    if isinstance(c_delta, str) and c_delta:
                        text_parts.append(c_delta)
                        got_token = True
                    if isinstance(r_delta, str) and r_delta:
                        reasoning_parts.append(r_delta)
                        got_token = True
                    tcs = delta.get("tool_calls")
                    if isinstance(tcs, list):
                        for tc in tcs:
                            if not isinstance(tc, dict):
                                continue
                            idx = int(tc.get("index", 0))
                            acc = tool_acc.setdefault(idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                            if tc.get("id"):
                                acc["id"] = tc["id"]
                            if tc.get("type"):
                                acc["type"] = tc["type"]
                            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                            if fn.get("name"):
                                acc["function"]["name"] += str(fn["name"])
                            if fn.get("arguments"):
                                acc["function"]["arguments"] += str(fn["arguments"])
                            got_token = True

            elif protocol == "responses":
                if ev_type == "response.created" and isinstance(ev.get("response"), dict):
                    resp_obj = ev["response"]
                    res.model_echo = resp_obj.get("model") or res.model_echo
                    res.body_json = resp_obj
                elif ev_type in ("response.output_text.delta", "response.text.delta"):
                    d = ev.get("delta")
                    if isinstance(d, str) and d:
                        text_parts.append(d)
                        got_token = True
                elif "reasoning" in ev_type and ev_type.endswith(".delta"):
                    d = ev.get("delta")
                    if isinstance(d, str) and d:
                        reasoning_parts.append(d)
                        got_token = True
                elif ev_type == "response.function_call_arguments.delta":
                    idx = int(ev.get("output_index", 0))
                    acc = tool_acc.setdefault(idx, {"type": "function_call", "call_id": ev.get("item_id", ""), "name": "", "arguments": ""})
                    acc["arguments"] += str(ev.get("delta") or "")
                    got_token = True
                elif ev_type == "response.output_item.added" and isinstance(ev.get("item"), dict):
                    item = ev["item"]
                    if item.get("type") == "function_call":
                        idx = int(ev.get("output_index", 0))
                        tool_acc[idx] = {
                            "type": "function_call",
                            "call_id": item.get("call_id", item.get("id", "")),
                            "name": item.get("name", ""),
                            "arguments": item.get("arguments", ""),
                        }
                elif ev_type in ("response.completed", "response.incomplete", "response.failed"):
                    res.stream_done = True
                    resp_obj = ev.get("response") if isinstance(ev.get("response"), dict) else ev
                    res.body_json = resp_obj
                    res.finish_reason = resp_obj.get("status") or ev_type.split(".")[-1]
                    if isinstance(resp_obj.get("usage"), dict):
                        res.usage = resp_obj["usage"]
                        res.prompt_tokens, res.output_tokens, res.cached_tokens, res.cache_write_tokens = _extract_usage("responses", resp_obj["usage"])
                    if not text_parts and isinstance(resp_obj.get("output"), list):
                        _parse_non_stream_body("responses", res, resp_obj)

            elif protocol == "messages":
                if ev_type == "message_start" and isinstance(ev.get("message"), dict):
                    msg_obj = ev["message"]
                    res.model_echo = msg_obj.get("model") or res.model_echo
                    res.body_json = msg_obj
                    if isinstance(msg_obj.get("usage"), dict):
                        res.usage.update(msg_obj["usage"])
                elif ev_type == "content_block_start" and isinstance(ev.get("content_block"), dict):
                    idx = int(ev.get("index", 0))
                    cb = ev["content_block"]
                    msg_blocks[idx] = dict(cb)
                    if cb.get("type") == "tool_use":
                        msg_blocks[idx]["_input_json"] = ""
                elif ev_type == "content_block_delta" and isinstance(ev.get("delta"), dict):
                    idx = int(ev.get("index", 0))
                    d = ev["delta"]
                    dtype = d.get("type")
                    if dtype == "text_delta" and isinstance(d.get("text"), str):
                        text_parts.append(d["text"])
                        got_token = True
                    elif dtype == "thinking_delta" and isinstance(d.get("thinking"), str):
                        reasoning_parts.append(d["thinking"])
                        got_token = True
                    elif dtype == "signature_delta" and isinstance(d.get("signature"), str):
                        res.reasoning_signature = (res.reasoning_signature or "") + d["signature"]
                    elif dtype == "input_json_delta" and isinstance(d.get("partial_json"), str):
                        blk = msg_blocks.setdefault(idx, {"type": "tool_use", "id": "", "name": "", "_input_json": ""})
                        blk["_input_json"] = blk.get("_input_json", "") + d["partial_json"]
                        got_token = True
                elif ev_type == "message_delta":
                    delta = ev.get("delta") if isinstance(ev.get("delta"), dict) else {}
                    if delta.get("stop_reason"):
                        res.finish_reason = delta["stop_reason"]
                    if isinstance(ev.get("usage"), dict):
                        res.usage.update(ev["usage"])
                elif ev_type == "message_stop":
                    res.stream_done = True

            if got_token:
                if first_token_t is None:
                    first_token_t = now
                last_token_t = now
                content_chunk_count += 1

        t_end = time.perf_counter()
        res.e2e_ms = round((t_end - t0) * 1000.0, 2)
        if first_token_t is not None:
            res.ttft_ms = round((first_token_t - t0) * 1000.0, 2)

        if text_parts:
            res.text_content = "".join(text_parts)
        if reasoning_parts:
            res.reasoning_content = "".join(reasoning_parts)
        if tool_acc:
            res.tool_calls = [tool_acc[k] for k in sorted(tool_acc.keys())]
        elif protocol == "messages" and msg_blocks:
            for idx in sorted(msg_blocks.keys()):
                blk = msg_blocks[idx]
                if blk.get("type") == "tool_use":
                    raw_in = blk.pop("_input_json", "")
                    if raw_in:
                        try:
                            blk["input"] = json.loads(raw_in)
                        except Exception:
                            blk["input"] = {"_raw": raw_in}
                    res.tool_calls.append(blk)

        if protocol == "messages" and res.usage:
            res.prompt_tokens, res.output_tokens, res.cached_tokens, res.cache_write_tokens = _extract_usage("messages", res.usage)

        # Compute TPOT: (decode_duration_ms) / (output_tokens - 1)
        if res.ttft_ms is not None and last_token_t is not None and first_token_t is not None:
            decode_ms = max(0.0, (last_token_t - first_token_t) * 1000.0)
            denom = (res.output_tokens - 1) if (res.output_tokens and res.output_tokens >= 2) else max(0, content_chunk_count - 1)
            if denom > 0 and decode_ms > 0:
                res.tpot_ms = round(decode_ms / denom, 2)

        res.body_text = "\n".join(raw_lines)
