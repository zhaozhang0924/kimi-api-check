---
name: kimi-api-check
description: 1-to-1 automated verification toolkit for 《Kimi-K3.1-Pro 供应商自测基线标准》 (arxivmath via yuanji-bench, 14 compatibility items across Chat/Responses/Messages, cold TTFT/TPOT baselines, 70k Warm->30s->Probe cache verification, and 4-item exit checklist) outputting strictly aligned Markdown, HTML, and PDF reports with per-item details.
---

# Kimi-K3.1-Pro 供应商自测基线验收 Skill

## 标准执行流程

1. **先用 `yuanji-bench` 评测 `arxivmath`（效果要求，原厂 `64.7959`，差异 ≤ 5% 即 ≥ `61.5561`）**：
   ```bash
   yuanji-bench eval bench arxivmath \
     --url "<BASE_URL>/v1/chat/completions" \
     --api-key "$KIMI_API_KEY" \
     --model "kimi-k3.1-pro"
   ```
2. **执行 `kimi_check.py verify` 完成其余全部项目并合并 `arxivmath` 结果**：
   ```bash
   KIMI_API_KEY="$KIMI_API_KEY" python3 kimi_check.py verify \
     --base-url "<BASE_URL>" \
     --model "kimi-k3.1-pro" \
     --arxivmath-eval-dir "<YUANJI_EVAL_RUN_DIR>"
   ```
   （也可直接传入 `--run-arxivmath` 让脚本自动先调用 `yuanji-bench eval bench arxivmath` 再跑其余项。）
3. **产物**：`report.md`、`report.html`（离线单文件 + 一键复制按钮）、`report.pdf`、`run.json`、`events.jsonl`，章节严格与标准文档 一～六章一一对应，第七章为逐项检查详情。
