"""Comprehensive unit and integration tests for kimi-api-check."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from kimi_api_check.baselines import CHECKLIST_ITEMS, COMPATIBILITY_GROUPS, DOC2_DIMENSIONS, TTFT_BUCKETS, VALIDATION_MODES
from kimi_api_check.cases_doc2 import DOC1_CORE_DOC2_IDS, SMOKE_CASE_IDS, build_doc2_cases
from kimi_api_check.cases_protocols import build_doc1_extended_cases
from kimi_api_check.cli import (
    _build_remote_verify_args,
    build_parser,
    execute_verify,
    main as cli_main,
    resolve_execution_plan,
)
from kimi_api_check.evaluator import evaluate_arxivmath
from kimi_api_check.media import make_solid_png_bytes, red_mp4_bytes, sample_svg_data_url
from kimi_api_check.mock_server import MockKimiServer
from kimi_api_check.redaction import Redactor, verify_no_secret_leak
from kimi_api_check.report import find_chrome_binary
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
        self.assertEqual(len(ext), 23)
        self.assertTrue(all(c.doc1_core for c in ext))

    def test_doc1_core_suite_covers_all_14_compat_groups(self) -> None:
        all_cases = build_doc2_cases() + build_doc1_extended_cases()
        core = [c for c in all_cases if c.doc1_core]
        self.assertEqual(len(DOC1_CORE_DOC2_IDS), 21)
        self.assertEqual(len(core), 44)
        expected_groups = {g["key"] for g in COMPATIBILITY_GROUPS}
        self.assertEqual({c.compat_group for c in core}, expected_groups)
        # Even Chat-only vendors cover all 14 Doc 1 compatibility groups!
        self.assertEqual({c.compat_group for c in core if c.protocol == "chat"}, expected_groups)
        # Smoke is a strict subset of Doc 1 core
        self.assertTrue(SMOKE_CASE_IDS.issubset({c.case_id for c in core}))

    def test_baseline_constants(self) -> None:
        self.assertEqual(len(CHECKLIST_ITEMS), 4)
        self.assertEqual(len(COMPATIBILITY_GROUPS), 14)
        self.assertEqual(len(TTFT_BUCKETS), 5)
        self.assertEqual(len(DOC2_DIMENSIONS), 11)
        self.assertEqual(set(VALIDATION_MODES.keys()), {"baseline", "all", "compat-only", "perf-only", "retest92", "smoke"})


class TestValidationModesAndSwitches(unittest.TestCase):
    def test_cli_default_tier_is_baseline(self) -> None:
        parser = build_parser()
        for subcmd in ("remote-run", "verify"):
            args = parser.parse_args([subcmd, "--base-url", "https://api.example.com"])
            self.assertEqual(args.tier, "baseline")
            self.assertFalse(args.run_all)
            self.assertIsNone(args.with_retest92)
            self.assertIsNone(args.with_stress)
            self.assertIsNone(args.with_ttft)
            self.assertIsNone(args.with_cache)

    def test_preset_execution_plans(self) -> None:
        p_base = resolve_execution_plan()
        self.assertEqual(p_base["preset"], "baseline")
        self.assertEqual(p_base["case_suite"], "doc1_core")
        self.assertEqual(p_base["case_count"], 44)
        self.assertFalse(p_base["modules"]["retest92"])
        self.assertFalse(p_base["modules"]["stress"])
        self.assertTrue(p_base["modules"]["ttft_tpot"])
        self.assertEqual(p_base["ttft_mode"], "quick")
        self.assertEqual(p_base["ttft_samples"], 10)
        self.assertTrue(p_base["modules"]["cache_70k"])

        for kw in ({"tier": "all"}, {"tier": "full"}, {"run_all": True}):
            p_all = resolve_execution_plan(**kw)
            self.assertEqual(p_all["preset"], "all")
            self.assertEqual(p_all["case_suite"], "all")
            self.assertEqual(p_all["case_count"], 115)
            self.assertTrue(p_all["modules"]["retest92"])
            self.assertTrue(p_all["modules"]["stress"])
            self.assertEqual(p_all["stress_levels"], [1, 4, 8])

        p_compat = resolve_execution_plan(tier="compat-only")
        self.assertEqual(p_compat["case_suite"], "doc1_core")
        self.assertFalse(p_compat["modules"]["ttft_tpot"])
        self.assertFalse(p_compat["modules"]["cache_70k"])
        self.assertFalse(p_compat["modules"]["stress"])
        self.assertLess(p_compat["estimated_tokens_max"], 50_000)

        p_perf = resolve_execution_plan(tier="perf-only")
        self.assertEqual(p_perf["case_suite"], "none")
        self.assertEqual(p_perf["case_count"], 0)
        self.assertTrue(p_perf["modules"]["ttft_tpot"])
        self.assertTrue(p_perf["modules"]["cache_70k"])

        p_r92 = resolve_execution_plan(tier="retest92")
        self.assertEqual(p_r92["case_suite"], "retest92")
        self.assertEqual(p_r92["case_count"], 92)
        self.assertTrue(p_r92["modules"]["retest92"])
        self.assertFalse(p_r92["modules"]["ttft_tpot"])
        self.assertFalse(p_r92["modules"]["cache_70k"])

        p_smoke = resolve_execution_plan(tier="smoke")
        self.assertEqual(p_smoke["case_suite"], "smoke")
        self.assertEqual(p_smoke["ttft_samples"], 2)
        self.assertFalse(p_smoke["modules"]["cache_70k"])

    def test_composable_switch_overrides_and_remote_passthrough(self) -> None:
        # baseline + --with-stress
        p1 = resolve_execution_plan(tier="baseline", with_stress=True)
        self.assertFalse(p1["modules"]["retest92"])
        self.assertTrue(p1["modules"]["stress"])
        self.assertEqual(p1["stress_levels"], [1, 4, 8])

        # --all --no-stress --no-retest92 -> falls back to doc1_core without stress
        p2 = resolve_execution_plan(run_all=True, with_stress=False, with_retest92=False)
        self.assertEqual(p2["case_suite"], "doc1_core")
        self.assertFalse(p2["modules"]["retest92"])
        self.assertFalse(p2["modules"]["stress"])

        # compat-only + --with-cache
        p3 = resolve_execution_plan(tier="compat-only", with_cache=True)
        self.assertTrue(p3["modules"]["cache_70k"])
        self.assertFalse(p3["modules"]["ttft_tpot"])

        # Verify remote-run -> verify passthrough preserves all new flags
        parser = build_parser()
        rem_args = parser.parse_args([
            "remote-run", "--base-url", "https://api.example.com",
            "--all", "--no-stress", "--with-retest92", "--no-cache", "--with-ttft",
            "--ttft-mode", "full", "--yuanji-run",
        ])
        fwd = _build_remote_verify_args(rem_args)
        for flag in ("--all", "--no-stress", "--with-retest92", "--no-cache", "--with-ttft", "--ttft-mode", "full", "--yuanji-run"):
            self.assertIn(flag, fwd)
        # Must parse cleanly as `verify` CLI args!
        ver_args = parser.parse_args(["verify", *fwd])
        self.assertTrue(ver_args.run_all)
        self.assertFalse(ver_args.with_stress)
        self.assertTrue(ver_args.with_retest92)
        self.assertFalse(ver_args.with_cache)
        self.assertTrue(ver_args.with_ttft)
        self.assertEqual(ver_args.ttft_mode, "full")
        self.assertTrue(ver_args.yuanji_run)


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
    def test_default_baseline_mode_passing_and_report_ordering(self) -> None:
        secret = "sk-unittest-kimi-secret-baseline-112233"
        has_chrome = find_chrome_binary() is not None
        with tempfile.TemporaryDirectory() as td, MockKimiServer(api_key=secret, mode="passing") as srv:
            out_dir = Path(td) / "baseline-pass"
            # Omit tier -> MUST default to baseline (Doc 1 ONLY!)
            run_data, out_path, rep = execute_verify(
                base_url=srv.base_url,
                api_key=secret,
                model="kimi-k3.1-pro",
                protocols_arg="auto",
                concurrency=6,
                ttft_samples=2,
                cache_wait=0.1,
                token_scale=0.04,
                arxivmath_score=64.6,
                node_label="knl-pc",
                out_dir=out_dir,
                generate_pdf=has_chrome,
                quiet=True,
            )
            self.assertEqual(run_data["meta"]["tier"], "baseline")
            self.assertEqual(len(run_data["cases"]), 44)
            ev = run_data["evaluation"]
            # Optional Part 2 modules are OFF, yet overall_verdict MUST be PASS (never penalized!)
            self.assertEqual(ev["overall_verdict"], "PASS")
            self.assertFalse(ev["retest92_executed"])
            self.assertFalse(ev["stress_executed"])
            self.assertEqual(ev["compat_14_covered"], 14)
            self.assertTrue(all(x["status"] == "PASS" for x in ev["checklist_4"]))
            self.assertEqual(ev["counts_all"]["failed"], 0)
            self.assertTrue(ev["defect_profile"]["model_echo_consistent"])
            self.assertTrue(ev["defect_profile"]["permanent_thinking_verified"])

            # Verify startup plan event recorded in events.jsonl
            events_txt = (out_path / "events.jsonl").read_text(encoding="utf-8")
            self.assertEqual(verify_no_secret_leak(events_txt, [secret]), [])
            self.assertIn('"phase": "plan"', events_txt)
            self.assertIn("estimated_tokens_label", events_txt)

            # Verify strict Part 1 < Part 2 ordering and Part 2 disabled-module CLI hints
            for fn in ("report.md", "report.html"):
                txt = (out_path / fn).read_text(encoding="utf-8")
                self.assertEqual(verify_no_secret_leak(txt, [secret]), [])
                p1 = txt.find("第一部分：供应商自测基线标准验收")
                p2 = txt.find("第二部分：我方深度能力、92+ 项缺陷复测与 SLA 压测数据")
                self.assertGreater(p1, 0)
                self.assertGreater(p2, p1)
                self.assertIn("--all", txt)
                self.assertIn("--with-retest92", txt)
                self.assertIn("--with-stress", txt)

            if has_chrome:
                self.assertTrue(rep["pdf_ok"], f"PDF failed: {rep['pdf_message']}")
                self.assertTrue(Path(rep["report_pdf"]).exists())

    def test_composable_overrides_baseline_with_stress_and_compat_only(self) -> None:
        secret = "sk-unittest-kimi-secret-compose-445566"
        with tempfile.TemporaryDirectory() as td, MockKimiServer(api_key=secret, mode="passing") as srv:
            # 1) baseline + --with-stress (runs 44 Doc 1 cases + stress, no 92 retest)
            run_s, out_s, _ = execute_verify(
                base_url=srv.base_url,
                api_key=secret,
                model="kimi-k3.1-pro",
                tier="baseline",
                with_stress=True,
                stress_concurrency="1,2",
                stress_requests=2,
                ttft_samples=1,
                cache_wait=0.05,
                token_scale=0.04,
                arxivmath_score=64.0,
                out_dir=Path(td) / "base-stress",
                generate_pdf=False,
                quiet=True,
            )
            self.assertEqual(len(run_s["cases"]), 44)
            self.assertFalse(run_s["evaluation"]["retest92_executed"])
            self.assertTrue(run_s["evaluation"]["stress_executed"])
            self.assertEqual(run_s["evaluation"]["overall_verdict"], "PASS")
            self.assertEqual(verify_no_secret_leak((out_s / "run.json").read_text(encoding="utf-8"), [secret]), [])

            # 2) compat-only (44 cases, skips TTFT & cache -> INCOMPLETE because perf/cache gates not run)
            run_c, out_c, _ = execute_verify(
                base_url=srv.base_url,
                api_key=secret,
                model="kimi-k3.1-pro",
                tier="compat-only",
                out_dir=Path(td) / "compat-only",
                generate_pdf=False,
                quiet=True,
            )
            self.assertEqual(len(run_c["cases"]), 44)
            self.assertFalse(run_c["ttft_tpot"]["executed"])
            self.assertFalse(run_c["cache"]["executed"])
            self.assertFalse(run_c["stress"]["executed"])
            self.assertEqual(run_c["evaluation"]["compat_14_covered"], 14)
            self.assertEqual(run_c["evaluation"]["overall_verdict"], "INCOMPLETE")
            self.assertEqual(verify_no_secret_leak((out_c / "report.md").read_text(encoding="utf-8"), [secret]), [])

    def test_passing_mock_all_suite_and_report_ordering(self) -> None:
        secret = "sk-unittest-kimi-secret-pass-123456"
        with tempfile.TemporaryDirectory() as td, MockKimiServer(api_key=secret, mode="passing") as srv:
            out_dir = Path(td) / "pass-run"
            run_data, out_path, rep = execute_verify(
                base_url=srv.base_url,
                api_key=secret,
                model="kimi-k3.1-pro",
                run_all=True,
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
            self.assertEqual(run_data["meta"]["tier"], "all")
            self.assertEqual(len(run_data["cases"]), 115)
            self.assertTrue(ev["retest92_executed"])
            self.assertTrue(ev["stress_executed"])
            # Without arxivmath score, strict rule gives CONDITIONAL_PASS (never full PASS without evidence)
            self.assertEqual(ev["overall_verdict"], "CONDITIONAL_PASS")
            self.assertEqual(ev["counts_doc2"]["passed"], 92)
            self.assertEqual(ev["counts_doc2"]["failed"], 0)
            self.assertTrue(all(x["status"] == "PASS" for x in ev["checklist_4"]))
            self.assertEqual(len(ev["compat_14"]), 14)
            self.assertTrue(ev["defect_profile"]["model_echo_consistent"])
            self.assertTrue(ev["defect_profile"]["permanent_thinking_verified"])
            self.assertEqual(ev["defect_profile"]["silent_param_ignore_count"], 0)

            # Verify strict ordering in both MD and HTML: Part 1 BEFORE Part 2 + 11-dim radar present
            for fn in ("report.md", "report.html"):
                txt = (out_path / fn).read_text(encoding="utf-8")
                self.assertEqual(verify_no_secret_leak(txt, [secret]), [])
                p1 = txt.find("第一部分：供应商自测基线标准验收")
                p2 = txt.find("第二部分：我方深度能力、92+ 项缺陷复测与 SLA 压测数据")
                self.assertGreater(p1, 0)
                self.assertGreater(p2, p1)
            html_txt = (out_path / "report.html").read_text(encoding="utf-8")
            self.assertIn("11维度兼容性雷达图", html_txt)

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
