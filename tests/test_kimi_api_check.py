"""Comprehensive unit and end-to-end tests for kimi-api-check (1:1 PDF baseline alignment)."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path

from kimi_api_check.baselines import CHECKLIST_ITEMS, COMPATIBILITY_GROUPS, TTFT_BUCKETS, VALIDATION_MODES
from kimi_api_check.cases_doc2 import DOC1_CORE_DOC2_IDS, SMOKE_CASE_IDS
from kimi_api_check.cases_protocols import build_doc1_extended_cases
from kimi_api_check.cli import (
    build_baseline_cases,
    build_parser,
    execute_verify,
    resolve_execution_plan,
)
from kimi_api_check.evaluator import evaluate_arxivmath
from kimi_api_check.media import make_solid_png_bytes, red_mp4_bytes, sample_svg_data_url
from kimi_api_check.mock_server import MockKimiServer
from kimi_api_check.redaction import Redactor, verify_no_secret_leak
from kimi_api_check.report import _svg_tpot_bar_chart, _svg_ttft_bar_chart
from kimi_api_check.yuanji_bridge import parse_arxivmath_eval


class TestSuiteDefinitions(unittest.TestCase):
    def test_baseline_suite_covers_all_14_pdf_items_and_3_protocols(self) -> None:
        cases = build_baseline_cases()
        self.assertEqual(len(DOC1_CORE_DOC2_IDS), 30)
        self.assertEqual(len(build_doc1_extended_cases()), 23)
        self.assertEqual(len(cases), 53)
        self.assertEqual(len({c.case_id for c in cases}), 53)
        expected_groups = {g["key"] for g in COMPATIBILITY_GROUPS}
        self.assertEqual({c.compat_group for c in cases}, expected_groups)
        self.assertEqual({c.compat_group for c in cases if c.protocol == "chat"}, expected_groups)
        self.assertEqual({c.protocol for c in cases}, {"chat", "responses", "messages"})
        self.assertTrue(SMOKE_CASE_IDS.issubset({c.case_id for c in cases}))

    def test_baseline_constants_match_pdf(self) -> None:
        self.assertEqual(len(CHECKLIST_ITEMS), 4)
        self.assertEqual(len(COMPATIBILITY_GROUPS), 14)
        self.assertEqual(len(TTFT_BUCKETS), 5)
        self.assertEqual(set(VALIDATION_MODES.keys()), {"baseline", "full-ttft", "compat-only", "perf-only", "smoke"})


class TestValidationPlansAndBridge(unittest.TestCase):
    def test_cli_defaults_and_plans(self) -> None:
        parser = build_parser()
        args = parser.parse_args(["verify", "--base-url", "https://opus.njsrd.com"])
        self.assertEqual(args.tier, "baseline")
        self.assertFalse(args.run_arxivmath)
        self.assertIsNone(args.arxivmath_eval_dir)

        p_base = resolve_execution_plan()
        self.assertEqual(p_base["preset"], "baseline")
        self.assertEqual(p_base["case_count"], 53)
        self.assertEqual(p_base["ttft_mode"], "quick")
        self.assertEqual(p_base["ttft_samples"], 10)
        self.assertTrue(p_base["modules"]["cache_70k"])

        p_full = resolve_execution_plan(tier="full-ttft")
        self.assertEqual(p_full["ttft_mode"], "full")

        p_compat = resolve_execution_plan(tier="compat-only")
        self.assertFalse(p_compat["modules"]["ttft_tpot"])
        self.assertFalse(p_compat["modules"]["cache_70k"])

        p_perf = resolve_execution_plan(tier="perf-only")
        self.assertEqual(p_perf["case_count"], 0)
        self.assertTrue(p_perf["modules"]["ttft_tpot"])
        self.assertTrue(p_perf["modules"]["cache_70k"])

    def test_arxivmath_evaluator_and_parser(self) -> None:
        self.assertEqual(evaluate_arxivmath(None)["status"], "NOT_RUN")
        self.assertEqual(evaluate_arxivmath(64.5)["status"], "PASS")
        self.assertEqual(evaluate_arxivmath(61.5561)["status"], "PASS")
        self.assertEqual(evaluate_arxivmath(60.0)["status"], "FAIL")

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "arxivmath"
            p.mkdir(parents=True)
            (p / "eval_summary.json").write_text(
                json.dumps(
                    {
                        "dataset": "arxivmath",
                        "success": True,
                        "score": 0.6505,
                        "num_samples": 103,
                        "skipped_count": 0,
                        "elapsed_seconds": 320.5,
                        "report_v2": "/tmp/arxivmath_report.html",
                    }
                ),
                encoding="utf-8",
            )
            parsed = parse_arxivmath_eval(td)
            self.assertTrue(parsed["available"])
            self.assertEqual(parsed["score"], 65.05)
            self.assertEqual(parsed["num_samples"], 103)
            self.assertEqual(parsed["report_v2_name"], "arxivmath_report.html")


class TestMediaAndRedaction(unittest.TestCase):
    def test_png_and_mp4_binary_signatures(self) -> None:
        png = make_solid_png_bytes(32, 32, (220, 30, 30))
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertIn(b"IHDR", png)
        mp4 = red_mp4_bytes()
        self.assertIn(b"ftyp", mp4[:32])
        self.assertTrue(sample_svg_data_url().startswith("data:image/svg+xml;base64,"))

    def test_redaction_strips_keys_and_paths(self) -> None:
        secret = "sk-test-secret-1234567890abcdef"
        red = Redactor(secrets=[secret])
        out = red.redact_text(f"Authorization: Bearer {secret} at /home/zhangzhao/secret")
        self.assertEqual(verify_no_secret_leak(out, [secret]), [])
        self.assertNotIn("zhangzhao", out)


class TestEndToEndMockVerification(unittest.TestCase):
    def test_passing_and_defect_reports_are_1to1_with_pdf(self) -> None:
        secret = "sk-e2e-mock-secret-999988887777"
        with tempfile.TemporaryDirectory() as td:
            for mode, expected_verdict in (("passing", "PASS"), ("defect", "FAIL")):
                out_dir = Path(td) / mode
                with MockKimiServer(api_key=secret, mode=mode) as srv:
                    run_data, out_path, _rep = execute_verify(
                        base_url=srv.base_url,
                        api_key=secret,
                        tier="baseline",
                        concurrency=6,
                        ttft_samples=2,
                        cache_wait=0.1,
                        token_scale=0.05,
                        arxivmath_score=64.5 if mode == "passing" else 55.0,
                        out_dir=out_dir,
                        generate_pdf=False,
                        quiet=True,
                    )

                ev = run_data["evaluation"]
                self.assertEqual(ev["overall_verdict"], expected_verdict)
                self.assertEqual(ev["compat_14_covered"], 14)
                self.assertEqual(len(ev["ttft_5_buckets"]), 5)
                self.assertEqual(len(ev["checklist_4"]), 4)

                for fn in ("report.md", "report.html"):
                    txt = (out_path / fn).read_text(encoding="utf-8")
                    self.assertEqual(verify_no_secret_leak(txt, [secret]), [])
                    chapters = [
                        "六、自测 Checklist",
                        "一、效果要求",
                        "二、功能兼容性要求",
                        "三、TTFT 基线",
                        "四、TPOT 基线",
                        "五、缓存基线",
                        "七、逐项检查详情",
                    ]
                    positions = [txt.find(c) for c in chapters]
                    self.assertTrue(all(p != -1 for p in positions), f"Missing chapter in {fn}: {positions}")
                    self.assertEqual(positions, sorted(positions), f"Chapter order wrong in {fn}: {positions}")
                    # Every one of the 14 items must appear in Chapter 7 details
                    for i in range(1, 15):
                        self.assertIn(f"#{i} ", txt)
                    # No extraneous Part 2 / 92-item clutter
                    self.assertNotIn("第二部分：我方深度能力", txt)
                    self.assertNotIn("92+ 项缺陷复测", txt)

    def test_ttft_and_tpot_svg_legend_matches_bar_colors(self) -> None:
        scenarios = [
            # All fail (like current quota/perf run)
            [
                {"executed": True, "label": "2k - 20k", "official_avg_ms": 2641, "pass_avg_ms": 3434, "actual_avg_ms": 16066, "actual_p90_ms": 17276, "pass_avg": False, "pass_p90": False},
                {"executed": True, "label": "50k - 80k", "official_avg_ms": 5775, "pass_avg_ms": 7508, "actual_avg_ms": 12178, "actual_p90_ms": 14807, "pass_avg": False, "pass_p90": False},
            ],
            # All pass
            [
                {"executed": True, "label": "2k - 20k", "official_avg_ms": 2641, "pass_avg_ms": 3434, "actual_avg_ms": 2500, "actual_p90_ms": 3100, "pass_avg": True, "pass_p90": True},
            ],
            # Mixed pass & fail
            [
                {"executed": True, "label": "2k - 20k", "official_avg_ms": 2641, "pass_avg_ms": 3434, "actual_avg_ms": 2500, "actual_p90_ms": 6000, "pass_avg": True, "pass_p90": False},
                {"executed": True, "label": "50k - 80k", "official_avg_ms": 5775, "pass_avg_ms": 7508, "actual_avg_ms": 9000, "actual_p90_ms": 7000, "pass_avg": False, "pass_p90": True},
            ],
        ]
        for buckets in scenarios:
            svg = _svg_ttft_bar_chart(buckets)
            bar_colors = set(re.findall(r'data-bar="ttft"[^>]*fill="([^"]+)"', svg))
            legend_colors = set(re.findall(r'data-legend="ttft"[^>]*fill="([^"]+)"', svg))
            self.assertTrue(bar_colors)
            self.assertEqual(bar_colors, legend_colors)

        for ok_avg, ok_p50, ok_p90 in [(True, True, True), (False, False, False), (True, False, True)]:
            svg = _svg_tpot_bar_chart(
                {
                    "executed": True,
                    "avg_ms": 20 if ok_avg else 50,
                    "p50_ms": 25 if ok_p50 else 55,
                    "p90_ms": 30 if ok_p90 else 60,
                    "pass_avg": ok_avg,
                    "pass_p50": ok_p50,
                    "pass_p90": ok_p90,
                }
            )
            bar_colors = set(re.findall(r'data-bar="tpot"[^>]*fill="([^"]+)"', svg))
            legend_colors = set(re.findall(r'data-legend="tpot"[^>]*fill="([^"]+)"', svg))
            self.assertEqual(bar_colors, legend_colors)


if __name__ == "__main__":
    unittest.main()
