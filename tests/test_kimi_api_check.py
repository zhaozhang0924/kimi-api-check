"""Comprehensive unit and integration tests for kimi-api-check."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from kimi_api_check.baselines import CHECKLIST_ITEMS, COMPATIBILITY_GROUPS, DOC2_DIMENSIONS, TTFT_BUCKETS
from kimi_api_check.cases_doc2 import build_doc2_cases
from kimi_api_check.cases_protocols import build_doc1_extended_cases
from kimi_api_check.cli import execute_verify, main as cli_main
from kimi_api_check.evaluator import evaluate_arxivmath
from kimi_api_check.media import make_solid_png_bytes, red_mp4_bytes, sample_svg_data_url
from kimi_api_check.mock_server import MockKimiServer
from kimi_api_check.redaction import Redactor, verify_no_secret_leak
from kimi_api_check.yuanji_bridge import parse_yuanji_summary


class TestSuiteDefinitions(unittest.TestCase):
    def test_doc2_has_exact_92_cases(self) -> None:
        cases = build_doc2_cases()
        self.assertEqual(len(cases), 92)
        ids = [c.case_id for c in cases]
        self.assertEqual(len(set(ids)), 92)
        dims = {c.dimension for c in cases}
        expected_dims = {d["key"] for d in DOC2_DIMENSIONS}
        self.assertEqual(dims, expected_dims)

    def test_doc1_extended_cases_cover_three_protocols(self) -> None:
        ext = build_doc1_extended_cases()
        protos = {c.protocol for c in ext}
        self.assertEqual(protos, {"chat", "responses", "messages"})
        self.assertGreaterEqual(len(ext), 20)

    def test_baseline_constants(self) -> None:
        self.assertEqual(len(CHECKLIST_ITEMS), 4)
        self.assertEqual(len(COMPATIBILITY_GROUPS), 14)
        self.assertEqual(len(TTFT_BUCKETS), 5)
        self.assertEqual(len(DOC2_DIMENSIONS), 11)


class TestMediaAndRedaction(unittest.TestCase):
    def test_png_and_mp4_binary_signatures(self) -> None:
        png = make_solid_png_bytes(32, 32, (220, 30, 30))
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertIn(b"IHDR", png)
        self.assertIn(b"IEND", png)

        mp4 = red_mp4_bytes()
        self.assertGreater(len(mp4), 1000)
        self.assertIn(b"ftyp", mp4[:32])
        self.assertIn(b"moov", mp4)
        self.assertIn(b"mdat", mp4)

        self.assertTrue(sample_svg_data_url().startswith("data:image/svg+xml;base64,"))

    def test_redaction_blocks_secrets_and_paths(self) -> None:
        secret = "sk-super-secret-kimi-token-99998888"
        red = Redactor(secrets=[secret])
        sample = f"Authorization: Bearer {secret} path=/home/alice/work/secret.txt"
        cleaned = red.redact_text(sample)
        self.assertNotIn(secret, cleaned)
        self.assertNotIn("/home/alice", cleaned)
        self.assertEqual(verify_no_secret_leak(cleaned, [secret]), [])

        hdrs = red.redact_headers({"Authorization": f"Bearer {secret}", "x-api-key": secret, "x-request-id": "req-123"})
        self.assertEqual(hdrs["Authorization"], "***REDACTED***")
        self.assertEqual(hdrs["x-api-key"], "***REDACTED***")
        self.assertEqual(hdrs["x-request-id"], "req-123")


class TestArxivmathEvaluation(unittest.TestCase):
    def test_arxivmath_strict_rules(self) -> None:
        missing = evaluate_arxivmath(None)
        self.assertEqual(missing["status"], "NOT_RUN")
        self.assertFalse(missing["executed"])

        passed = evaluate_arxivmath(64.0)
        self.assertEqual(passed["status"], "PASS")

        failed = evaluate_arxivmath(58.0)
        self.assertEqual(failed["status"], "FAIL")


class TestYuanjiBridge(unittest.TestCase):
    def test_parse_yuanji_perf_summary(self) -> None:
        sample = {
            "model": "kimi-k3.1-pro",
            "admission_model": "kimi-k3.1-pro",
            "admission_ratio": "60%",
            "overall": {
                "total_groups": 2,
                "total_requests": 40,
                "success_requests": 40,
                "failed_requests": 0,
                "success_rate": 1.0,
                "sla_pass": True,
                "sla_failed_groups": 0,
                "failure_reasons": {},
            },
            "results": [
                {
                    "bucket": "16k",
                    "parallel": 4,
                    "success_rate": 1.0,
                    "ttft_avg_s": 1.8,
                    "ttft_p50_s": 1.7,
                    "ttft_p90_s": 2.4,
                    "rate_avg_tps": 52.3,
                    "itl_p50_s": 0.019,
                    "output_tps": 209.2,
                    "output_tpm": 12552.0,
                    "cache_hit_ratio": 0.89,
                    "sla_pass": True,
                    "sla_violations": [],
                }
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "perf_summary.json"
            p.write_text(json.dumps(sample), encoding="utf-8")
            parsed = parse_yuanji_summary(str(p))
            self.assertTrue(parsed["available"])
            self.assertEqual(parsed["overall"]["success_rate_pct"], 100.0)
            self.assertEqual(parsed["results"][0]["ttft_avg_ms"], 1800.0)
            self.assertEqual(parsed["results"][0]["cache_hit_pct"], 89.0)


class TestEndToEndMockVerification(unittest.TestCase):
    def test_passing_mock_full_suite_and_report_ordering(self) -> None:
        secret = "sk-unittest-kimi-secret-pass-123456"
        with tempfile.TemporaryDirectory() as td, MockKimiServer(api_key=secret, mode="passing") as srv:
            out_dir = Path(td) / "pass-run"
            run_data, out_path, rep = execute_verify(
                base_url=srv.base_url,
                api_key=secret,
                model="kimi-k3.1-pro",
                tier="full",
                protocols_arg="auto",
                concurrency=6,
                ttft_mode="quick",
                ttft_samples=2,
                cache_wait=0.1,
                stress_concurrency="1,4",
                stress_requests=4,
                token_scale=0.04,
                arxivmath_score=None,
                node_label="knl-pc",
                out_dir=out_dir,
                generate_pdf=False,
                quiet=True,
            )
            ev = run_data["evaluation"]
            # Without arxivmath score, strict rule gives CONDITIONAL_PASS (never full PASS without evidence)
            self.assertEqual(ev["overall_verdict"], "CONDITIONAL_PASS")
            self.assertEqual(ev["counts_doc2"]["passed"], 92)
            self.assertEqual(ev["counts_doc2"]["failed"], 0)
            self.assertTrue(all(x["status"] == "PASS" for x in ev["checklist_4"]))
            self.assertEqual(len(ev["compat_14"]), 14)
            self.assertTrue(ev["defect_profile"]["model_echo_consistent"])
            self.assertTrue(ev["defect_profile"]["permanent_thinking_verified"])
            self.assertEqual(ev["defect_profile"]["silent_param_ignore_count"], 0)

            # Verify strict ordering in both MD and HTML: Part 1 BEFORE Part 2
            for fn in ("report.md", "report.html"):
                txt = (out_path / fn).read_text(encoding="utf-8")
                self.assertEqual(verify_no_secret_leak(txt, [secret]), [])
                p1 = txt.find("第一部分：供应商自测基线标准验收")
                p2 = txt.find("第二部分：我方深度能力、92+ 项缺陷复测与 SLA 压测数据")
                self.assertGreater(p1, 0)
                self.assertGreater(p2, p1)

            # Re-render via `report` CLI injecting arxivmath_score -> transitions to PASS
            rc = cli_main(["report", str(out_path / "run.json"), "--arxivmath-score", "64.8", "--no-pdf"])
            self.assertEqual(rc, 0)
            updated = json.loads((out_path / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(updated["evaluation"]["overall_verdict"], "PASS")

    def test_defect_mock_detects_p0_and_silent_ignores(self) -> None:
        secret = "sk-unittest-kimi-secret-defect-654321"
        with tempfile.TemporaryDirectory() as td, MockKimiServer(api_key=secret, mode="defect") as srv:
            out_dir = Path(td) / "defect-run"
            run_data, out_path, _ = execute_verify(
                base_url=srv.base_url,
                api_key=secret,
                model="kimi-k3.1-pro",
                tier="full",
                protocols_arg="chat",
                concurrency=6,
                ttft_mode="quick",
                ttft_samples=2,
                cache_wait=0.1,
                stress_concurrency="1,2",
                stress_requests=2,
                token_scale=0.04,
                arxivmath_score=50.0,
                node_label="knl-pc",
                out_dir=out_dir,
                generate_pdf=False,
                quiet=True,
            )
            ev = run_data["evaluation"]
            self.assertEqual(ev["overall_verdict"], "FAIL")
            dp = ev["defect_profile"]
            self.assertFalse(dp["model_echo_consistent"])
            self.assertFalse(dp["permanent_thinking_verified"])
            self.assertGreaterEqual(dp["silent_param_ignore_count"], 8)
            self.assertGreaterEqual(dp["defect_counts"]["P0"], 3)
            # Responses & Messages were not enabled -> skipped cleanly, never substituted
            self.assertEqual(run_data["protocols"]["responses"]["status"], "skipped")
            self.assertEqual(run_data["protocols"]["messages"]["status"], "skipped")
            self.assertEqual(verify_no_secret_leak((out_path / "run.json").read_text(encoding="utf-8"), [secret]), [])


if __name__ == "__main__":
    unittest.main()
