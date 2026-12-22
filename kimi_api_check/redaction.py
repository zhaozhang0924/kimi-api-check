"""Strict secret, header, hostname, and local-path redaction utilities."""

from __future__ import annotations

import os
import re
import socket
from typing import Any, Iterable, Set
from urllib.parse import urlparse

_SENSITIVE_HEADER_KEYS = {
    "authorization",
    "x-api-key",
    "api-key",
    "apikey",
    "cookie",
    "set-cookie",
    "proxy-authorization",
    "x-auth-token",
}

_TOKEN_PATTERNS = [
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]{8,}", re.IGNORECASE),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b"),
    re.compile(r"\bms-[A-Za-z0-9_\-]{8,}\b"),
    re.compile(r"\bak-[A-Za-z0-9_\-]{8,}\b"),
    re.compile(r'("(?:api_key|apiKey|authorization|x-api-key|secret|token)"\s*:\s*")[^"]+(")', re.IGNORECASE),
]

_PATH_PATTERNS = [
    re.compile(r"/home/[A-Za-z0-9._\-]+"),
    re.compile(r"/Users/[A-Za-z0-9._\-]+"),
]


class Redactor:
    """Redacts API keys, auth tokens, local usernames/hostnames, and oversized payloads."""

    def __init__(self, secrets: Iterable[str] = (), extra_hosts: Iterable[str] = ()) -> None:
        self._secrets: Set[str] = set()
        for s in secrets:
            if s and len(s.strip()) >= 4:
                self._secrets.add(s.strip())
        self._hosts: Set[str] = set()
        for h in extra_hosts:
            if h and len(h.strip()) >= 3:
                self._hosts.add(h.strip())
        try:
            hn = socket.gethostname()
            if hn and hn not in ("localhost", "knl", "knl-pc"):
                self._hosts.add(hn)
        except Exception:
            pass
        user = os.environ.get("USER") or os.environ.get("USERNAME") or ""
        self._user = user if user and user not in ("root", "ubuntu", "knl") else ""

    def add_secret(self, secret: str) -> None:
        if secret and len(secret.strip()) >= 4:
            self._secrets.add(secret.strip())

    def mask_url(self, url: str) -> str:
        """Keep scheme + host + path while stripping query secrets and credentials."""
        if not url:
            return ""
        try:
            p = urlparse(url)
            host = p.hostname or ""
            port = f":{p.port}" if p.port else ""
            path = p.path or ""
            return f"{p.scheme}://{host}{port}{path}"
        except Exception:
            return self.redact_text(url)

    def redact_text(self, text: str, max_len: int = 0) -> str:
        if not isinstance(text, str):
            text = str(text)
        out = text
        for sec in sorted(self._secrets, key=len, reverse=True):
            if sec in out:
                out = out.replace(sec, "***REDACTED***")
        for pat in _TOKEN_PATTERNS:
            if pat.groups == 2:
                out = pat.sub(r"\1***REDACTED***\2", out)
            elif pat.groups == 1:
                out = pat.sub(r"\1***REDACTED***", out)
            else:
                out = pat.sub("***REDACTED***", out)
        for pat in _PATH_PATTERNS:
            out = pat.sub("<HOME>", out)
        for h in self._hosts:
            if h in out:
                out = out.replace(h, "<HOST>")
        if max_len > 0 and len(out) > max_len:
            out = out[:max_len] + f"... [truncated {len(text) - max_len} chars]"
        return out

    def redact_headers(self, headers: dict[str, Any] | None) -> dict[str, str]:
        if not headers:
            return {}
        clean: dict[str, str] = {}
        for k, v in headers.items():
            kl = str(k).lower()
            if kl in _SENSITIVE_HEADER_KEYS or "secret" in kl or "token" in kl or "key" in kl:
                clean[str(k)] = "***REDACTED***"
            else:
                clean[str(k)] = self.redact_text(str(v), max_len=256)
        return clean

    def redact_obj(self, obj: Any, max_str_len: int = 800, _depth: int = 0) -> Any:
        if _depth > 10:
            return "<max-depth>"
        if obj is None or isinstance(obj, (bool, int, float)):
            return obj
        if isinstance(obj, str):
            # Truncate huge data URLs or long synthetic prefixes cleanly
            if obj.startswith("data:") and ";base64," in obj and len(obj) > 120:
                prefix = obj.split(";base64,", 1)[0]
                return f"{prefix};base64,<{len(obj)} chars omitted>"
            return self.redact_text(obj, max_len=max_str_len)
        if isinstance(obj, list):
            if len(obj) > 30:
                head = [self.redact_obj(x, max_str_len, _depth + 1) for x in obj[:10]]
                head.append(f"... ({len(obj) - 10} more items)")
                return head
            return [self.redact_obj(x, max_str_len, _depth + 1) for x in obj]
        if isinstance(obj, dict):
            out: dict[str, Any] = {}
            for k, v in obj.items():
                kl = str(k).lower()
                if kl in _SENSITIVE_HEADER_KEYS or kl in ("api_key", "apikey", "secret"):
                    out[str(k)] = "***REDACTED***"
                else:
                    out[str(k)] = self.redact_obj(v, max_str_len, _depth + 1)
            return out
        return self.redact_text(str(obj), max_len=max_str_len)


def verify_no_secret_leak(text: str, secrets: Iterable[str]) -> list[str]:
    """Return any secret substrings found in text (for self-tests & pre-save checks)."""
    leaked: list[str] = []
    for s in secrets:
        if s and len(s.strip()) >= 6 and s.strip() in text:
            leaked.append(s.strip()[:4] + "***")
    return leaked
