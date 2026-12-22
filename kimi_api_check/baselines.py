"""Doc 1 (供应商自测基线标准) & Doc 2 (92 项复测报告) baseline constants and specifications."""

from __future__ import annotations

from typing import Any, Dict, List

DEFAULT_MODEL = "kimi-k3.1-pro"

PROTOCOL_PATHS: Dict[str, str] = {
    "chat": "/v1/chat/completions",
    "responses": "/v1/responses",
    "messages": "/anthropic/v1/messages",
}

# Doc 1 Section 1: 效果要求
ARXIVMATH_BASELINE: Dict[str, Any] = {
    "dataset": "arxivmath",
    "official_score": 64.7959,
    "max_diff_pct": 5.0,
    "min_pass_score": round(64.7959 * 0.95, 4),  # 61.5561
    "required": True,
    "url": "https://matharena.ai/arxivmath/",
}

# Doc 1 Section 3: TTFT 基线（按输入长度分档）
# 测试条件: stream=true, max_tokens=256, 无缓存命中（冷请求）
TTFT_BUCKETS: List[Dict[str, Any]] = [
    {
        "id": "2k-20k",
        "label": "2k - 20k",
        "min_tokens": 2_000,
        "max_tokens": 20_000,
        "target_tokens": 16_000,
        "quick_tier": True,
        "official_avg_ms": 2641.0,
        "official_p90_ms": 3848.0,
        "pass_avg_ms": 3434.0,  # <= baseline * 1.3
        "pass_p90_ms": 5772.0,  # <= baseline * 1.5
    },
    {
        "id": "20k-50k",
        "label": "20k - 50k",
        "min_tokens": 20_000,
        "max_tokens": 50_000,
        "target_tokens": 35_000,
        "quick_tier": False,
        "official_avg_ms": 3910.0,
        "official_p90_ms": 6218.0,
        "pass_avg_ms": 5083.0,
        "pass_p90_ms": 9327.0,
    },
    {
        "id": "50k-80k",
        "label": "50k - 80k",
        "min_tokens": 50_000,
        "max_tokens": 80_000,
        "target_tokens": 64_000,
        "quick_tier": True,
        "official_avg_ms": 5775.0,
        "official_p90_ms": 8115.0,
        "pass_avg_ms": 7508.0,
        "pass_p90_ms": 12173.0,
    },
    {
        "id": "80k-130k",
        "label": "80k - 130k",
        "min_tokens": 80_000,
        "max_tokens": 130_000,
        "target_tokens": 100_000,
        "quick_tier": True,
        "official_avg_ms": 7451.0,
        "official_p90_ms": 10357.0,
        "pass_avg_ms": 9687.0,
        "pass_p90_ms": 15536.0,
    },
    {
        "id": "130k+",
        "label": "130k+",
        "min_tokens": 130_000,
        "max_tokens": 200_000,
        "target_tokens": 140_000,
        "quick_tier": False,
        "official_avg_ms": 11017.0,
        "official_p90_ms": 14508.0,
        "pass_avg_ms": 14323.0,
        "pass_p90_ms": 21762.0,
    },
]

# Doc 1 Section 4: TPOT 基线
TPOT_BASELINE: Dict[str, Dict[str, float]] = {
    "avg": {"official_ms": 25.0, "pass_ms": 33.0},
    "p50": {"official_ms": 29.0, "pass_ms": 38.0},
    "p90": {"official_ms": 35.0, "pass_ms": 46.0},
}

# Doc 1 Section 5: 缓存基线
CACHE_BASELINE: Dict[str, Any] = {
    "official_hit_rate_pct": 89.4,
    "min_hit_rate_pct": 85.0,          # 达标线 >= 85% (Checklist <= 5% diff => >= 84.4%)
    "checklist_max_diff_pct": 5.0,     # Checklist #4: 实际命中率 vs 89.4% <= 5%
    "probe_min_hit_rate_pct": 80.0,    # 缓存测试方法: cached_tokens / prompt_tokens >= 80%
    "official_ttl_s": 50.0,
    "min_ttl_s": 30.0,
    "warm_target_tokens": 70_000,
    "wait_seconds": 30,
}

# Doc 1 Section 6: 自测 Checklist 4 项准出关口
CHECKLIST_ITEMS: List[Dict[str, Any]] = [
    {
        "id": 1,
        "name": "基础连通",
        "standard": "HTTP 200，stream 正常出流",
    },
    {
        "id": 2,
        "name": "调用和原厂行为完全保持一致（不做任何参数处理）",
        "standard": "采样参数、输出控制、流式与计量、结构化输出、思考模式、工具调用、可观测性/追踪、异常参数校验",
    },
    {
        "id": 3,
        "name": "TTFT/TPOT 自测",
        "standard": "16k/64k/100k 输入各跑 10 次，avg vs 基线 ≤ 30%（TPOT ≤ 基线 ×1.3）",
    },
    {
        "id": 4,
        "name": "缓存验证",
        "standard": "70k Warm → 30s → byte-exact Probe，90% 预期命中率实际命中率 vs 89.4% 基线 ≤ 5%，TTL ≥ 30s",
    },
]

# Doc 1 Section 2: 14 项功能兼容性要求
COMPATIBILITY_GROUPS: List[Dict[str, Any]] = [
    {
        "id": 1,
        "key": "protocols",
        "name": "三协议与响应格式",
        "requirement": "Chat(/v1/chat/completions)、Responses(/v1/responses)、Messages(/anthropic/v1/messages) 流式与非流式响应结构、角色、内容类型与终态对齐，不混用包装，未开放协议显式标 N/A。",
    },
    {
        "id": 2,
        "key": "usage_cache",
        "name": "usage 与缓存计量",
        "requirement": "Chat/Responses 总输入含缓存不重复加；Messages 三项之和(input+cache_read+cache_creation)及 5m/1h ephemeral 拆分；缺失与 0 分开记录。",
    },
    {
        "id": 3,
        "key": "reasoning",
        "name": "常驻思考与推理强度",
        "requirement": "始终开启思考；reasoning_effort / reasoning.effort / output_config.effort 覆盖省略/low/medium/high/max/非法枚举；thinking.type=disabled 仅记录接受/拒绝不把 200 写成生效；校验原生思考字段与有效最终回答。",
    },
    {
        "id": 4,
        "key": "sampling_budget",
        "name": "采样与输出预算",
        "requirement": "Chat 固定值 temperature=1.0/top_p=0.95/n=1/presence_penalty=0/frequency_penalty=0 及偏离值拒收；分协议预算字段 max_completion_tokens/max_output_tokens/max_tokens、边界 1/1048576/1048577、stop 与 stop_sequences。",
    },
    {
        "id": 5,
        "key": "streaming",
        "name": "流式状态机与完整性",
        "requirement": "Chat delta/finish_reason/[DONE]/stream_options.include_usage=true；Messages 与 Responses 完整事件状态机；分片重组、索引与流内错误阻断。",
    },
    {
        "id": 6,
        "key": "structured_output",
        "name": "结构化输出",
        "requirement": "Chat json_object/json_schema；Responses text.format.type=json_schema(及 json_object 已知差异标注)；Messages output_config.format.type=json_schema；实校验 JSON 结构、嵌套/anyOf 与流式。",
    },
    {
        "id": 7,
        "key": "tools",
        "name": "工具调用与多步闭环",
        "requirement": "tools[]、tool_choice(auto/none/required/default/指定函数预期400)、动态 system tools、函数名 1/128/129/数字开头、strict/缺 parameters 及真实 tool_call_id 回填多步闭环。",
    },
    {
        "id": 8,
        "key": "errors",
        "name": "错误码与异常响应",
        "requirement": "非法参数、错模型名、独立 401 鉴权负例、429/5xx/HTTP 200 错误体/SSE 流内错误阻断，保留原始脱敏错误结构。",
    },
    {
        "id": 9,
        "key": "boundaries",
        "name": "参数及输入边界",
        "requirement": "缺/空 messages、空 content、logprobs/top_logprobs 0/20/-1/21/缺 logprobs、Partial Mode、Predicted Output、safety_identifier、prompt_cache_key。",
    },
    {
        "id": 10,
        "key": "observability",
        "name": "可观测性与复现证据",
        "requirement": "每次请求记录可追溯请求 ID（头/体位置）、model 回显、实际路径、采集时间与脱敏复现原文，不暴露密钥与个人机器信息。",
    },
    {
        "id": 11,
        "key": "long_task",
        "name": "超时与长任务",
        "requirement": "模型单次请求最长返回时长 1 小时要求；支持可选长思考/长输出探针，短样本明确声明不代表 1 小时链路已验收。",
    },
    {
        "id": 12,
        "key": "multimodal",
        "name": "图片／视频与多模态",
        "requirement": "合法 base64 PNG/MP4 依赖视觉内容的语义校验、对象/字符串形态、公网 URL 拒绝、SVG 拒绝及必填字段 400 校验。",
    },
    {
        "id": 13,
        "key": "token_alignment",
        "name": "输入 Token 专项对齐",
        "requirement": "同协议有效输入绝对计数与成对增量校验；Messages 独立核对 input/cache_read/cache_creation 三项原始计量。",
    },
    {
        "id": 14,
        "key": "history_backfill",
        "name": "消息历史与思考回填",
        "requirement": "多轮、连续同角色、Unicode、原样回填 reasoning_content / thinking+signature / Responses 输出项及缺失/篡改边界。",
    },
]

# Doc 2: 11 个维度（用于雷达图与维度兼容性统计）
DOC2_DIMENSIONS: List[Dict[str, str]] = [
    {"key": "cache", "label": "缓存"},
    {"key": "messages", "label": "消息"},
    {"key": "multimodal", "label": "多模态"},
    {"key": "parameters", "label": "参数"},
    {"key": "protocol", "label": "协议"},
    {"key": "reasoning", "label": "推理"},
    {"key": "reasoning-parameters", "label": "推理参数"},
    {"key": "safety", "label": "安全"},
    {"key": "structured-output", "label": "结构化输出"},
    {"key": "tools", "label": "工具调用"},
    {"key": "workflow", "label": "工作流"},
]

# Official fixed Chat sampling params
FIXED_SAMPLING_PARAMS: Dict[str, float | int] = {
    "temperature": 1.0,
    "top_p": 0.95,
    "n": 1,
    "presence_penalty": 0,
    "frequency_penalty": 0,
}

# Known historical protocol differences from Doc 1
KNOWN_DIFFERENCES: List[Dict[str, str]] = [
    {
        "id": "KD-RESP-JSON-OBJECT",
        "protocol": "responses",
        "scope": "text.format.type=json_object (temperature=1, omit thinking)",
        "description": "Responses 的 text.format.type=json_object 存在原厂 400 拒绝、部分中转/方舟接受的历史差异，不能列为双方原生支持。",
    },
    {
        "id": "KD-RESP-THINKING-DISABLED",
        "protocol": "responses",
        "scope": "thinking.type=disabled + temperature=0.6",
        "description": "Responses 传入 thinking.type=disabled + temperature=0.6 时原厂返回 400；Messages 若返回 200 仅代表组合被接受，不证明关闭思考或采样生效。",
    },
    {
        "id": "KD-CHAT-NAMED-TOOL",
        "protocol": "chat",
        "scope": "tool_choice={type:function,function:{name:...}}",
        "description": "Chat 指定函数对象与 K3.1 Pro 始终开启思考不兼容，原厂预期返回 400。",
    },
]

# Validation mode presets metadata (Doc 1 baseline is the default!)
VALIDATION_MODES: Dict[str, Dict[str, str]] = {
    "baseline": {
        "label": "默认 · 仅客户文档一基线标准",
        "summary": "三协议探活 + Doc 1 14项核心兼容(44用例) + TTFT/TPOT(16k/64k/100k×10) + 70k缓存 + 4项Checklist",
        "est_tokens": "~1.91M - 2.16M",
    },
    "all": {
        "label": "全量 · 文档一基线 + 92项复测 + 并发压测",
        "summary": "Doc 1基线 + Doc 2完整92项 + 三协议扩展(共115用例) + TTFT/TPOT + 70k缓存 + 阶梯并发SLA压测(c=1,4,8)",
        "est_tokens": "~2.00M - 2.29M",
    },
    "compat-only": {
        "label": "仅文档一核心兼容性 · 极省 Token",
        "summary": "三协议探活 + Doc 1 14项核心兼容(44用例)，跳过长文本TTFT与70k缓存",
        "est_tokens": "~15k - 25k",
    },
    "perf-only": {
        "label": "仅文档一性能与缓存",
        "summary": "三协议连通探活 + TTFT/TPOT(16k/64k/100k×10) + 70k Warm→30s→Probe 缓存验证",
        "est_tokens": "~1.90M - 2.13M",
    },
    "retest92": {
        "label": "仅报告二 92 项缺陷复测",
        "summary": "三协议连通探活 + Doc 2 完整92项Chat缺陷与边界复测，跳过TTFT/缓存/并发压测",
        "est_tokens": "~45k - 65k",
    },
    "smoke": {
        "label": "快速冒烟",
        "summary": "三协议探活 + Doc 1核心子集(18用例) + 快速TTFT(16k/64k/100k×2)，跳过缓存与压测",
        "est_tokens": "~359k - 408k",
    },
}
