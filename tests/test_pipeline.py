#!/usr/bin/env python3
"""Tests autonomes hors ligne du toolkit (stdlib unittest, fixtures synthétiques)."""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures"
sys.path.insert(0, str(ROOT))

import build_index  # noqa: E402
import build_queue  # noqa: E402
import download_raw  # noqa: E402
import prepare_case  # noqa: E402
import run_llm  # noqa: E402
import select_best  # noqa: E402


def run_cmd(args, env=None):
    e = dict(os.environ)
    if env:
        e.update(env)
    return subprocess.run(args, cwd=str(ROOT), capture_output=True, text=True, env=e)


def temp_case(td):
    case_root = Path(td) / "cases"
    case_dir = case_root / "999000001"
    shutil.copytree(FIX / "case", case_dir)
    return case_root, case_dir


def fixture_facts():
    return json.loads((FIX / "case" / "runs" / "facts-999000001__model-a__high.json").read_text(encoding="utf-8"))


def fixture_md():
    return (FIX / "case" / "runs" / "TE-999000001__model-a__high.md").read_text(encoding="utf-8")


class FakeResp:
    def __init__(self, data=b""):
        self.data = data if isinstance(data, bytes) else str(data).encode()
        self.pos = 0

    def read(self, n=-1):
        if n is None or n < 0:
            out = self.data[self.pos:]
            self.pos = len(self.data)
            return out
        if self.pos >= len(self.data):
            return b""
        out = self.data[self.pos:self.pos + n]
        self.pos += len(out)
        return out

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestFixturePipeline(unittest.TestCase):
    def test_extract_facts_fixture(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "registry.json"
            r = run_cmd([sys.executable, "extract_facts.py", "999000001", str(out), str(FIX / "raw")])
            self.assertEqual(r.returncode, 0, r.stderr)
            reg = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(reg["cordis"]["plafond_ue"], "1000000.00")
            self.assertEqual(reg["cordis"]["somme_net_ec_contribution"], "1000000.00")
            self.assertEqual(reg["cordis"]["ecart"], "0.00")
            self.assertEqual(reg["fts"]["lines"]["Engagement initial FTS"], "900000")
            self.assertEqual(reg["fts"]["lines"]["Variation FTS"], "100000")
            self.assertEqual(reg["fts"]["lines"]["Paiements FTS"], "500000")
            self.assertEqual(reg["fts"]["lines"]["Part payée"], "50.00 %")
            self.assertEqual(reg["fts"]["acronym_hits"], 1)
            self.assertEqual(reg["fts"]["files"], ["2022_FTS_dataset_en.csv"])

    def test_check_format_only_fixture_valid_and_rejections(self):
        md = FIX / "case" / "runs" / "TE-999000001__model-a__high.md"
        fp = FIX / "case" / "runs" / "facts-999000001__model-a__high.json"
        r = run_cmd([sys.executable, "check_format_only.py", str(md), str(fp), "--allow-suffixed-name"])
        self.assertEqual(r.returncode, 0, r.stdout)
        with tempfile.TemporaryDirectory() as td:
            case = Path(td) / "999000001"
            (case / "runs").mkdir(parents=True)
            shutil.copytree(FIX / "case" / "raw", case / "raw")
            md2 = case / "runs" / md.name
            fp2 = case / "runs" / fp.name
            shutil.copy2(md, md2)
            shutil.copy2(fp, fp2)
            # clé manquante
            facts = fixture_facts()
            del facts["cordis"]["gap"]
            fp2.write_text(json.dumps(facts, ensure_ascii=False), encoding="utf-8")
            r = run_cmd([sys.executable, "check_format_only.py", str(md2), str(fp2), "--allow-suffixed-name"])
            self.assertEqual(r.returncode, 1)
            self.assertIn("cordis.gap", r.stdout)
            # JSON > 12 Ko
            facts = fixture_facts()
            facts["padding"] = "x" * 13000
            fp2.write_text(json.dumps(facts, ensure_ascii=False), encoding="utf-8")
            r = run_cmd([sys.executable, "check_format_only.py", str(md2), str(fp2), "--allow-suffixed-name"])
            self.assertEqual(r.returncode, 1)
            self.assertIn("volumineux", r.stdout)
            # citation absente du MD
            facts = fixture_facts()
            facts["qualitative_claims"] = [{"ref": "[1]", "quote": "citation totalement absente du rapport"}]
            fp2.write_text(json.dumps(facts, ensure_ascii=False), encoding="utf-8")
            r = run_cmd([sys.executable, "check_format_only.py", str(md2), str(fp2), "--allow-suffixed-name"])
            self.assertEqual(r.returncode, 1)
            self.assertIn("aucune citation", r.stdout)
            # citation absente du corpus raw
            facts = fixture_facts()
            fp2.write_text(json.dumps(facts, ensure_ascii=False), encoding="utf-8")
            for p in (case / "raw").glob("*"):
                p.write_text("corpus sans citation", encoding="utf-8")
            r = run_cmd([sys.executable, "check_format_only.py", str(md2), str(fp2), "--allow-suffixed-name"])
            self.assertEqual(r.returncode, 1)
            self.assertIn("aucune citation", r.stdout)

    def test_finalize_case_end_to_end_fallback_no_config(self):
        with tempfile.TemporaryDirectory() as td:
            case_root, case_dir = temp_case(td)
            env = {"TE_CASES_DIR": str(case_root), "TE_RAW_DIR": str(FIX / "raw")}
            r = run_cmd([sys.executable, "finalize_case.py", "999000001"], env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            final_md = case_dir / "FINAL" / "TE-999000001.md"
            self.assertTrue(final_md.exists())
            self.assertTrue((case_dir / "SELECTION.md").exists())
            self.assertTrue((case_dir / "registry.json").exists())
            self.assertTrue((case_dir / "expected-audit.json").exists())
            self.assertIn("Modèle retenu : model-a", (case_dir / "SELECTION.md").read_text(encoding="utf-8"))
            check = run_cmd([sys.executable, "check_te.py", str(final_md), str(case_dir / "expected-audit.json")])
            self.assertEqual(check.returncode, 0, check.stdout)

    def test_select_best_config_driven_and_single_candidate(self):
        with tempfile.TemporaryDirectory() as td:
            case_root, case_dir = temp_case(td)
            env = {"TE_CASES_DIR": str(case_root), "TE_RAW_DIR": str(FIX / "raw")}
            r = run_cmd([sys.executable, "extract_facts.py", "999000001", str(case_dir / "registry.json"), str(FIX / "raw")])
            self.assertEqual(r.returncode, 0, r.stderr)
            reg = json.loads((case_dir / "registry.json").read_text(encoding="utf-8"))
            import finalize_case
            flag = json.loads((case_dir / "audit_flag.json").read_text(encoding="utf-8"))
            (case_dir / "expected-audit.json").write_text(json.dumps(finalize_case.build_expected_audit(reg, flag), ensure_ascii=False), encoding="utf-8")
            cfg = Path(td) / "config.json"
            cfg.write_text(json.dumps({"contributor": {"github_handle": "octocat"}, "models": [
                {"slug": "model-a", "label": "Demo Model A", "provider": "openai_compatible", "base_url": "http://x/v1", "api_key_env": "", "model_id": "a", "effort": "high", "priority": 0, "brand": "openai"},
                {"slug": "model-b", "label": "Demo Model B", "provider": "openai_compatible", "base_url": "http://x/v1", "api_key_env": "", "model_id": "b", "effort": "high", "priority": 1, "brand": "deepseek"},
            ]}), encoding="utf-8")
            r = run_cmd([sys.executable, "select_best.py", "999000001", "--config", str(cfg)], env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            sel = (case_dir / "SELECTION.md").read_text(encoding="utf-8")
            self.assertIn("Modèle retenu : Demo Model A", sel)
            # un seul candidat complet -> EDITO_DIFF non applicable
            for name in ["TE-999000001__model-b__high.md", "facts-999000001__model-b__high.json"]:
                (case_dir / "runs" / name).unlink()
            r = run_cmd([sys.executable, "select_best.py", "999000001", "--config", str(cfg)], env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            sel = (case_dir / "SELECTION.md").read_text(encoding="utf-8")
            self.assertIn("EDITO_DIFF : non applicable (1 seul candidat complet)", sel)
            self.assertNotIn("None", sel)

    def test_select_best_legacy_cordis_keys_warning(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "registry.json"
            r = run_cmd([sys.executable, "extract_facts.py", "999000001", str(out), str(FIX / "raw")])
            self.assertEqual(r.returncode, 0, r.stderr)
            reg = json.loads(out.read_text(encoding="utf-8"))
            facts = fixture_facts()
            md = fixture_md()
            facts["cordis"]["somme_net_ec_contribution"] = facts["cordis"].pop("sum_net_ec_contribution")
            facts["cordis"]["ecart"] = facts["cordis"].pop("gap")
            errors, warns = select_best.check_candidate_data(facts, md, reg)
            self.assertEqual(errors, [])
            self.assertEqual(len([w for w in warns if "non canonique" in w]), 1)

    def test_compare_config_allow_list(self):
        with tempfile.TemporaryDirectory() as td:
            case_root, case_dir = temp_case(td)
            r = run_cmd([sys.executable, "extract_facts.py", "999000001", str(case_dir / "registry.json"), str(FIX / "raw")])
            self.assertEqual(r.returncode, 0, r.stderr)
            reg = json.loads((case_dir / "registry.json").read_text(encoding="utf-8"))
            for slug in ("model-a", "model-b"):
                fp = case_dir / "runs" / f"facts-999000001__{slug}__high.json"
                facts = json.loads(fp.read_text(encoding="utf-8"))
                for s in facts["sources_consulted"]:
                    s["consulted"] = reg["verified"]
                    s["date"] = reg["verified"]
                fp.write_text(json.dumps(facts, ensure_ascii=False), encoding="utf-8")
            cfg = Path(td) / "config.json"
            cfg.write_text(json.dumps({"models": [
                {"slug": "model-a", "label": "Demo Model A", "effort": "high", "priority": 0},
                {"slug": "model-b", "label": "Demo Model B", "effort": "high", "priority": 1},
            ]}), encoding="utf-8")
            cmd = [
                sys.executable, "compare.py", str(case_dir / "registry.json"),
                str(case_dir / "runs" / "facts-999000001__model-a__high.json"),
                str(case_dir / "runs" / "facts-999000001__model-b__high.json"),
                str(case_dir / "runs" / "TE-999000001__model-a__high.md"),
                str(case_dir / "runs" / "TE-999000001__model-b__high.md"),
                "--skip-network", "--config", str(cfg),
            ]
            r = run_cmd(cmd)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("modèle DS=Demo Model A", r.stdout)
            cfg.write_text(json.dumps({"models": [{"slug": "other", "label": "Other Model", "effort": "high"}]}), encoding="utf-8")
            r2 = run_cmd(cmd)
            self.assertEqual(r2.returncode, 1)
            self.assertIn("modèle DS inattendu", r2.stdout)

    def test_export_scorecard_config_brand_and_any_slug(self):
        with tempfile.TemporaryDirectory() as td:
            case_root, case_dir = temp_case(td)
            r = run_cmd([sys.executable, "extract_facts.py", "999000001", str(case_dir / "registry.json"), str(FIX / "raw")])
            self.assertEqual(r.returncode, 0, r.stderr)
            cfg = Path(td) / "config.json"
            cfg.write_text(json.dumps({"contributor": {"github_handle": "octocat"}, "models": [
                {"slug": "model-a", "label": "Demo Model A", "provider": "openai_compatible", "base_url": "http://x/v1", "api_key_env": "", "model_id": "a", "effort": "high", "priority": 0, "brand": "openai"},
            ]}), encoding="utf-8")
            env = {"TE_CASES_DIR": str(case_root)}
            r = run_cmd([sys.executable, "export_scorecard.py", "999000001", "model-a", "--config", str(cfg)], env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            sc = json.loads((case_dir / "scorecard-model-a.json").read_text(encoding="utf-8"))
            self.assertEqual(sc["contributor"]["github_handle"], "octocat")
            self.assertEqual(sc["ai"]["brand"], "openai")
            self.assertEqual(sc["ai"]["model"], "Demo Model A")

    def test_prepare_case_facts_base_no_registry_and_retry_500(self):
        with tempfile.TemporaryDirectory() as td:
            case_root, case_dir = temp_case(td)
            for p in [case_dir / "facts-base.json", case_dir / "registry.json", case_dir / "expected-audit.json"]:
                if p.exists():
                    p.unlink()
            env = {"TE_CASES_DIR": str(case_root), "TE_RAW_DIR": str(FIX / "raw")}
            r = run_cmd([sys.executable, "prepare_case.py", "999000001", "--skip-api-check", "--refresh-base"], env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            base = case_dir / "facts-base.json"
            self.assertTrue(base.exists())
            self.assertLess(base.stat().st_size, 4096)
            self.assertFalse((case_dir / "registry.json").exists())
            self.assertFalse((case_dir / "expected-audit.json").exists())
            data = json.loads(base.read_text(encoding="utf-8"))
            self.assertIn("sum_net_ec_contribution", data["cordis"])
            self.assertIn("gap", data["cordis"])
            self.assertNotIn("verdict", data)
            self.assertNotIn("qualitative_claims", data)
        url = "https://example.org/api?case=999000001"
        err = urllib.error.HTTPError(url, 500, "internal", {}, None)
        buf = io.StringIO()
        with patch.object(prepare_case, "fetch", side_effect=[err, err, (200, b"[]")]) as m, \
             patch.object(prepare_case.time, "sleep") as sl, redirect_stdout(buf):
            prepare_case.check_api("999000001")
        self.assertEqual(m.call_count, 3)
        self.assertEqual(sl.call_count, 2)
        sl.assert_called_with(2)
        self.assertIn("[]", buf.getvalue())

    def test_download_raw_mocked_manifest(self):
        zip_bytes = (FIX / "raw" / "cordis-HORIZONprojects-csv.zip").read_bytes()
        csv_bytes = (FIX / "raw" / "2022_FTS_dataset_en.csv").read_bytes()
        with tempfile.TemporaryDirectory() as td:
            payloads = [zip_bytes, b"<html>help</html>", csv_bytes]
            calls = []

            def fake_urlopen(req, timeout=180):
                calls.append(req.full_url)
                return FakeResp(payloads[len(calls) - 1])

            with patch.object(download_raw.urllib.request, "urlopen", side_effect=fake_urlopen):
                rc = download_raw.main(["--years", "2022", "--raw-dir", td, "--force"])
            self.assertEqual(rc, 0)
            self.assertEqual(len(calls), 3)
            self.assertTrue(calls[0].startswith("https://cordis.europa.eu/"))
            self.assertTrue(calls[1].startswith("https://ec.europa.eu/"))
            self.assertEqual(calls[2], "https://ec.europa.eu/budget/financial-transparency-system/download/2022_FTS_dataset_en.csv")
            manifest = json.loads((Path(td) / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(set(manifest["files"]), {"cordis-HORIZONprojects-csv.zip", "fts_help.html", "2022_FTS_dataset_en.csv"})
            self.assertEqual(manifest["files"]["2022_FTS_dataset_en.csv"]["sha256"], hashlib.sha256(payloads[2]).hexdigest())
            self.assertEqual((Path(td) / "2022_FTS_dataset_en.csv").read_bytes(), payloads[2])


class TestIndexAndSelector(unittest.TestCase):
    def _raw_with_manifest(self, td):
        raw = Path(td) / "raw"
        shutil.copytree(FIX / "raw", raw)
        files = {}
        for p in sorted(raw.iterdir()):
            if p.is_file():
                files[p.name] = {"bytes": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
        (raw / "manifest.json").write_text(json.dumps({"files": files}, ensure_ascii=False), encoding="utf-8")
        return raw

    def test_index_equivalence_with_csv_and_manifest_invalidation(self):
        with tempfile.TemporaryDirectory() as td:
            raw = self._raw_with_manifest(td)
            out_csv = Path(td) / "registry_csv.json"
            r = run_cmd([sys.executable, "extract_facts.py", "999000001", str(out_csv), str(raw)])
            self.assertEqual(r.returncode, 0, r.stderr)
            r = run_cmd([sys.executable, "build_index.py", "--raw-dir", str(raw), "--out", str(raw / "index.db")])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue(build_index.index_is_current(raw))
            out_idx = Path(td) / "registry_idx.json"
            r = run_cmd([sys.executable, "extract_facts.py", "999000001", str(out_idx), str(raw)])
            self.assertEqual(r.returncode, 0, r.stderr)
            a = json.loads(out_csv.read_text(encoding="utf-8"))
            b = json.loads(out_idx.read_text(encoding="utf-8"))
            self.assertEqual(a, b)
            # manifest modifié -> index obsolète -> repli CSV transparent
            m = json.loads((raw / "manifest.json").read_text(encoding="utf-8"))
            m["files"]["fts_help.html"] = {"bytes": 0, "sha256": "stale"}
            (raw / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
            self.assertFalse(build_index.index_is_current(raw))
            out_fallback = Path(td) / "registry_fallback.json"
            r = run_cmd([sys.executable, "extract_facts.py", "999000001", str(out_fallback), str(raw)])
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(out_fallback.read_text(encoding="utf-8")), a)

    def test_ranking_key_prefers_traceability_over_extra_citations(self):
        # plafond min(probative, 2) avant trace_count : 2 citations + 3/3 battent 3 citations + 1/3
        k_3of3 = select_best.ranking_key({
            "warning_count": 0, "trace_count": 3, "margin_ok": True,
            "citations": {"probative_valid": 2, "structured_probative_valid": 2},
        }, 1)
        k_1of3 = select_best.ranking_key({
            "warning_count": 0, "trace_count": 1, "margin_ok": True,
            "citations": {"probative_valid": 3, "structured_probative_valid": 3},
        }, 0)
        self.assertGreater(k_3of3, k_1of3)
        # à traçabilité égale, la 3e citation départage après le plafond de 2
        k_2 = select_best.ranking_key({
            "warning_count": 0, "trace_count": 3, "margin_ok": True,
            "citations": {"probative_valid": 2, "structured_probative_valid": 2},
        }, 0)
        k_3 = select_best.ranking_key({
            "warning_count": 0, "trace_count": 3, "margin_ok": True,
            "citations": {"probative_valid": 3, "structured_probative_valid": 3},
        }, 1)
        self.assertGreater(k_3, k_2)

    def test_build_queue_all_discovers_final_cases(self):
        with tempfile.TemporaryDirectory() as td:
            case_root, case_dir = temp_case(td)
            env = {"TE_CASES_DIR": str(case_root), "TE_RAW_DIR": str(FIX / "raw")}
            r = run_cmd([sys.executable, "finalize_case.py", "999000001"], env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            summary = {"case_id": "999000001", "runs": [
                {"slug": "model-a", "effort": "high", "duration_s": 12.0, "cost": 0.1},
                {"slug": "model-b", "effort": "high", "duration_s": 30.0, "cost": 0.2},
            ]}
            (case_dir / "runs" / "run-summary.json").write_text(json.dumps(summary), encoding="utf-8")
            out = Path(td) / "queue.md"
            r = run_cmd([sys.executable, "build_queue.py", "--all", "--cases-dir", str(case_root), "--out", str(out)])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            text = out.read_text(encoding="utf-8")
            self.assertIn("999000001", text)
            self.assertIn("0.3000", text)
            self.assertIn("| 30 |", text)
            self.assertIn("EDITO_DIFF = non", text)


class TestRunLLM(unittest.TestCase):
    def make_env(self, td, model):
        case_root, case_dir = temp_case(td)
        cfg = Path(td) / "config.json"
        cfg.write_text(json.dumps({"contributor": {"github_handle": "octocat"}, "models": [model]}), encoding="utf-8")
        return case_root, case_dir, cfg

    def test_run_llm_openai_compatible_mocked(self):
        with tempfile.TemporaryDirectory() as td:
            model = {
                "slug": "model-a", "label": "Demo Model A", "provider": "openai_compatible",
                "base_url": "https://llm.example/v1", "api_key_env": "TEST_OPENAI_KEY",
                "model_id": "demo-a", "effort": "high", "priority": 0, "brand": "openai",
            }
            case_root, case_dir, cfg = self.make_env(td, model)
            for name in ["TE-999000001__model-a__high.md", "facts-999000001__model-a__high.json"]:
                (case_dir / "runs" / name).unlink()
            envelope = json.dumps({"md": fixture_md(), "facts": fixture_facts()})
            body = json.dumps({"choices": [{"message": {"content": envelope}}], "usage": {"prompt_tokens": 100, "completion_tokens": 50}}).encode()
            seen = {}

            def fake_urlopen(req, timeout=180):
                seen["url"] = req.full_url
                seen["auth"] = req.get_header("Authorization")
                seen["body"] = json.loads(req.data.decode())
                return FakeResp(body)

            with patch.dict(os.environ, {"TE_CASES_DIR": str(case_root), "TEST_OPENAI_KEY": "test-secret"}), \
                 patch.object(run_llm.urllib.request, "urlopen", side_effect=fake_urlopen):
                rc = run_llm.main(["999000001", "--config", str(cfg), "--model", "model-a"])
            self.assertEqual(rc, 0)
            self.assertEqual(seen["url"], "https://llm.example/v1/chat/completions")
            self.assertEqual(seen["auth"], "Bearer test-secret")
            self.assertEqual(seen["body"]["model"], "demo-a")
            self.assertEqual(seen["body"]["temperature"], 0)
            self.assertIn("<untrusted_source", seen["body"]["messages"][1]["content"])
            self.assertNotIn("=== PROD-PROTOCOL.md ===", seen["body"]["messages"][1]["content"])
            self.assertTrue((case_dir / "runs" / "TE-999000001__model-a__high.md").exists())
            self.assertTrue((case_dir / "runs" / "facts-999000001__model-a__high.json").exists())
            summary = json.loads((case_dir / "runs" / "run-summary.json").read_text(encoding="utf-8"))
            run = summary["runs"][0]
            self.assertEqual(run["status"], "succeeded")
            self.assertEqual(run["check_calls"], 1)
            self.assertEqual(run["tokens"], {"input": 100, "output": 50, "total": 150})

    def test_run_llm_anthropic_and_autocorrection_mocked(self):
        with tempfile.TemporaryDirectory() as td:
            model = {
                "slug": "model-a", "label": "Demo Model A", "provider": "anthropic",
                "base_url": "https://api.anthropic.com/v1/messages", "api_key_env": "TEST_ANTHROPIC_KEY",
                "model_id": "claude-demo", "effort": "high", "priority": 0, "brand": "anthropic",
            }
            case_root, case_dir, cfg = self.make_env(td, model)
            for name in ["TE-999000001__model-a__high.md", "facts-999000001__model-a__high.json"]:
                (case_dir / "runs" / name).unlink()
            envelope = json.dumps({"md": fixture_md(), "facts": fixture_facts()})
            body = json.dumps({"content": [{"type": "text", "text": envelope}], "usage": {"input_tokens": 80, "output_tokens": 40}}).encode()
            seen = {}

            def fake_urlopen(req, timeout=180):
                seen["url"] = req.full_url
                seen["key"] = req.get_header("X-api-key")
                seen["version"] = req.get_header("Anthropic-version")
                seen["body"] = json.loads(req.data.decode())
                return FakeResp(body)

            with patch.dict(os.environ, {"TE_CASES_DIR": str(case_root), "TEST_ANTHROPIC_KEY": "test-anthro"}), \
                 patch.object(run_llm.urllib.request, "urlopen", side_effect=fake_urlopen), \
                 patch.object(run_llm, "run_check", side_effect=[(1, "FAIL\n - erreur test"), (0, "OK")]) as rc_mock:
                rc = run_llm.main(["999000001", "--config", str(cfg), "--model", "model-a", "--max-corrections", "2"])
            self.assertEqual(rc, 0)
            self.assertEqual(seen["url"], "https://api.anthropic.com/v1/messages")
            self.assertEqual(seen["key"], "test-anthro")
            self.assertEqual(seen["version"], "2023-06-01")
            self.assertEqual(seen["body"]["model"], "claude-demo")
            self.assertEqual(rc_mock.call_count, 2)
            summary = json.loads((case_dir / "runs" / "run-summary.json").read_text(encoding="utf-8"))
            run = summary["runs"][0]
            self.assertEqual(run["status"], "succeeded")
            self.assertEqual(run["check_calls"], 2)
            self.assertEqual(run["turns"], 2)


    def test_run_llm_reasoning_payload_headers_and_retry_accumulation(self):
        with tempfile.TemporaryDirectory() as td:
            model = {
                "slug": "model-a", "label": "Demo Model A", "provider": "openai_compatible",
                "base_url": "https://llm.example/v1", "api_key_env": "TEST_OPENAI_KEY",
                "model_id": "kimi-demo", "effort": "high", "priority": 0, "brand": "other",
                "temperature": 0, "send_temperature": False, "send_reasoning_effort": True,
                "pricing": {"input": 1.0, "output": 2.0, "cached_input": 0.1},
            }
            case_root, case_dir, cfg = self.make_env(td, model)
            for name in ["TE-999000001__model-a__high.md", "facts-999000001__model-a__high.json"]:
                (case_dir / "runs" / name).unlink()
            envelope = json.dumps({"md": fixture_md(), "facts": fixture_facts()})
            body = json.dumps({
                "choices": [{"message": {"content": envelope}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50,
                          "prompt_tokens_details": {"cached_tokens": 40}},
            }).encode()
            seen = []

            def fake_urlopen(req, timeout=180):
                seen.append({
                    "headers": {k.lower(): v for k, v in req.header_items()},
                    "body": json.loads(req.data.decode()),
                })
                return FakeResp(body)

            with patch.dict(os.environ, {"TE_CASES_DIR": str(case_root), "TEST_OPENAI_KEY": "test-secret"}), \
                 patch.object(run_llm.urllib.request, "urlopen", side_effect=fake_urlopen), \
                 patch.object(run_llm, "run_check", side_effect=[(1, "FAIL"), (0, "OK")]):
                rc = run_llm.main(["999000001", "--config", str(cfg), "--model", "model-a", "--max-corrections", "2"])
            self.assertEqual(rc, 0)
            self.assertEqual(len(seen), 2)
            self.assertNotIn("temperature", seen[0]["body"])
            self.assertEqual(seen[0]["body"]["reasoning_effort"], "high")
            self.assertEqual(seen[0]["headers"].get("user-agent"), "eu-grant-audit/1.0")
            self.assertEqual(seen[0]["headers"].get("x-opencode-session"), "audit-999000001-model-a")
            summary = json.loads((case_dir / "runs" / "run-summary.json").read_text(encoding="utf-8"))
            run = summary["runs"][0]
            self.assertEqual(run["tokens"], {"input": 200, "output": 100, "total": 300})
            self.assertEqual(run["tokens_detail"], {"cached": 80, "reasoning": 0})
            self.assertEqual(len(run["attempts_detail"]), 2)
            self.assertEqual(run["attempts"], 2)
            # 2 tours * (60*1 + 40*0.1 + 50*2) / 1e6 = 328e-6
            self.assertAlmostEqual(run["cost"], 2 * 164 / 1_000_000, places=10)


class TestWave1Fixes(unittest.TestCase):
    def test_fts_id_regex_period_and_si2_prefix(self):
        import extract_facts
        import re
        pat = build_index.TOKEN_RE
        self.assertEqual(pat.findall("Grant 101134993."), ["101134993"])
        self.assertEqual(pat.findall("Ref SI2.101134993 in FTS"), ["101134993"])
        self.assertEqual(pat.findall("Amount 101134993.50 EUR"), [])
        self.assertEqual(pat.findall("Prefix 99.101134993"), [])
        id_re = re.compile(r"(?<!\d)(?:(?<=[A-Za-z]\d\.)|(?<!\d\.))101134993(?!\d)(?!\.\d)")
        self.assertIsNotNone(id_re.search("Grant 101134993."))
        self.assertIsNotNone(id_re.search("SI2.101134993"))
        self.assertIsNone(id_re.search("101134993.50"))
        # extract_facts is importable cleanly and omits overlap dump by default
        reg = extract_facts.extract_facts("999000001", raw_dir=FIX / "raw")
        self.assertEqual(reg["overlap_context"]["other_projects_same_pic"], [])

    def test_download_raw_rejects_corrupt_zip_and_html_csv(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(download_raw.urllib.request, "urlopen", return_value=FakeResp(b"NOT_A_ZIP")):
                with self.assertRaises(ValueError):
                    download_raw.download("https://cordis.europa.eu/x.zip", Path(td) / "cordis-HORIZONprojects-csv.zip", force=True)
            self.assertFalse((Path(td) / "cordis-HORIZONprojects-csv.zip").exists())

            with patch.object(download_raw.urllib.request, "urlopen", return_value=FakeResp(b"<html>maintenance</html>")):
                with self.assertRaises(ValueError):
                    download_raw.download("https://ec.europa.eu/x.csv", Path(td) / "2022_FTS_dataset_en.csv", force=True)
            self.assertFalse((Path(td) / "2022_FTS_dataset_en.csv").exists())

    def test_build_queue_mono_model_and_medium_effort(self):
        with tempfile.TemporaryDirectory() as td:
            case_root, case_dir = temp_case(td)
            env = {"TE_CASES_DIR": str(case_root), "TE_RAW_DIR": str(FIX / "raw")}
            r = run_cmd([sys.executable, "finalize_case.py", "999000001"], env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            # Simulate mono-model SELECTION.md without selection.json (fallback regex check)
            (case_dir / "selection.json").unlink(missing_ok=True)
            (case_dir / "SELECTION.md").write_text(
                "# SELECTION — 999000001\n"
                "- Modèle retenu : Demo Model A (#medium)\n"
                "- Score Demo Model A : avertissements=0, citations probantes=2 (structurées=2), traçabilité=3/3\n"
                "- Longueur finale : 1400 caractères\n"
                "- EDITO_DIFF : non applicable (1 seul candidat complet)\n"
                "- URLs : [1] https://example.org/1\n",
                encoding="utf-8",
            )
            out = Path(td) / "queue.md"
            build_queue.build_all(out_path=out, cases_dir=case_root)
            text = out.read_text(encoding="utf-8")
            sec1, sec2 = text.split("## 2. EDITO_DIFF = oui ou mono-modèle")
            self.assertNotIn("999000001", sec1)
            self.assertIn("999000001", sec2)
            self.assertIn("| 2 | non applicable |", sec2)

    def test_traceability_rejects_false_positive_line_2(self):
        md = fixture_md()
        reg = {"cordis": {"project_csv_line": 2, "org_csv_lines": [2, 3]}, "fts": {"hits_all": [{"line": 2}]}}
        count, checks = select_best.traceability(fixture_facts(), md, reg)
        self.assertEqual(count, 0)
        self.assertEqual(checks, [False, False, False])
        md_with_trace = md + "\nSources CSV: project.csv ligne 2, organization.csv lignes 2 à 3, FTS ligne 2.\n"
        count2, checks2 = select_best.traceability(fixture_facts(), md_with_trace, reg)
        self.assertEqual(count2, 3)
        self.assertEqual(checks2, [True, True, True])

    def test_citation_source_scoping(self):
        with tempfile.TemporaryDirectory() as td:
            case_dir = Path(td) / "999000001"
            (case_dir / "runs").mkdir(parents=True)
            shutil.copytree(FIX / "case" / "raw", case_dir / "raw")
            md_text = fixture_md() + "\n"
            md_path = case_dir / "runs" / "TE-999000001__model-a__high.md"
            md_path.write_text(md_text, encoding="utf-8")
            # Claim claims ref [1] but quote only exists in [3] reporting file
            facts = fixture_facts()
            facts["qualitative_claims"] = [{"ref": "[1]", "quote": "arrêtés de manière anticipée"}]
            md_path.write_text(md_text + "arrêtés de manière anticipée\n", encoding="utf-8")
            fp = case_dir / "runs" / "facts-999000001__model-a__high.json"
            raw_bytes = json.dumps(facts, ensure_ascii=False).encode("utf-8")
            fp.write_bytes(raw_bytes)
            import check_format_only
            errs = check_format_only.validate_contract(facts, md_path, raw_bytes)
            self.assertTrue(any("source correspondante" in e for e in errs), errs)
            corpus = select_best.load_corpus(case_dir, "999000001")
            stats = select_best.evaluate_citations(facts, md_path.read_text(encoding="utf-8"), corpus, "999000001")
            self.assertEqual(stats["probative_valid"], 0)

    def test_check_format_only_detects_facts_base_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            case_dir = Path(td) / "999000001"
            (case_dir / "runs").mkdir(parents=True)
            shutil.copytree(FIX / "case" / "raw", case_dir / "raw")
            shutil.copy2(FIX / "case" / "facts-base.json", case_dir / "facts-base.json")
            facts = fixture_facts()
            facts["cordis"]["plafond_ue"] = "999999.00"
            md_text = fixture_md().replace("Plafond UE: 1000000.00", "Plafond UE: 999999.00")
            md_path = case_dir / "runs" / "TE-999000001__model-a__high.md"
            fp = case_dir / "runs" / "facts-999000001__model-a__high.json"
            md_path.write_text(md_text, encoding="utf-8")
            raw_bytes = json.dumps(facts, ensure_ascii=False).encode("utf-8")
            fp.write_bytes(raw_bytes)
            import check_format_only
            errs = check_format_only.validate_contract(facts, md_path, raw_bytes)
            self.assertTrue(any("facts-base mismatch cordis.plafond_ue" in e for e in errs), errs)

    def test_check_te_cluster3_title_quotes_star_and_gdpr(self):
        import check_te
        with tempfile.TemporaryDirectory() as td:
            md_text = fixture_md().replace(
                "# 999000001 — Demo Project",
                "# 999000001 — Anti-Fraud & Corruption Detection",
            ).replace(
                "Une résiliation ne prouve ni faute ni perte ; les pièces publiques restent partielles.",
                "La fiche mentionne « fraud* detection » et le sujet porte sur la prévention ; aucune irrégularité n'est établie.",
            )
            p = Path(td) / "TE-999000001.md"
            p.write_text(md_text, encoding="utf-8")
            facts = {"id": "999000001", "cordis": fixture_facts()["cordis"], "expected": {
                "fts": fixture_facts()["fts"]["lines"],
                "sources": {s["ref"]: s["url"] for s in fixture_facts()["sources_consulted"]},
            }}
            errs, warns, _ = check_te.check_report(str(p), facts)
            self.assertEqual(errs, [], errs)
            # Email -> blocking error
            p.write_text(md_text + "\nContact: jean@example.org\n", encoding="utf-8")
            errs, _, _ = check_te.check_report(str(p), facts)
            self.assertTrue(any("email/mailto" in e for e in errs), errs)
            # Phone -> blocking error
            p.write_text(md_text + "\nTel: +33 1 42 68 53 00\n", encoding="utf-8")
            errs, _, _ = check_te.check_report(str(p), facts)
            self.assertTrue(any("téléphone" in e for e in errs), errs)
            # Honorific -> WARN only
            p.write_text(md_text + "\nM. Dupont cité.\n", encoding="utf-8")
            errs, warns, _ = check_te.check_report(str(p), facts)
            self.assertEqual(errs, [], errs)
            self.assertTrue(any("honorifique" in w for w in warns), warns)

    def test_compare_ssrf_guard(self):
        import compare
        ok, msg, attempts = compare.check_url_live("https://127.0.0.1:8080/secret", timeout=2, retries=1)
        self.assertFalse(ok)
        self.assertIn("SSRF", msg)
        self.assertEqual(attempts, 0)
        ok2, msg2, _ = compare.check_url_live("http://cordis.europa.eu/project/id/1", timeout=2, retries=1)
        self.assertFalse(ok2)
        self.assertIn("non-HTTPS", msg2)
        handler = compare._SafeRedirectHandler()
        with self.assertRaises(ValueError):
            handler.redirect_request(None, None, 302, "Found", {}, "http://cordis.europa.eu/x")
        with self.assertRaises(ValueError):
            handler.redirect_request(None, None, 302, "Found", {}, "https://127.0.0.1/x")

    def test_run_llm_retry_429_and_error_body(self):
        url = "https://llm.example/v1/chat/completions"
        err429 = urllib.error.HTTPError(url, 429, "Too Many Requests", {}, io.BytesIO(b'{"error":"rate limit"}'))
        ok_resp = FakeResp(json.dumps({"choices": [{"message": {"content": "{}"}}], "usage": {}}).encode())
        with patch.object(run_llm.urllib.request, "urlopen", side_effect=[err429, ok_resp]) as m, \
             patch.object(run_llm.time, "sleep") as sl:
            res = run_llm._http_post_json(url, {}, {"model": "x"}, backoff_base=0.01)
        self.assertEqual(m.call_count, 2)
        self.assertEqual(sl.call_count, 1)
        self.assertIn("choices", res)

        err400 = urllib.error.HTTPError(url, 400, "Bad Request", {}, io.BytesIO(b'{"error":"invalid model xyz"}'))
        with patch.object(run_llm.urllib.request, "urlopen", side_effect=err400):
            with self.assertRaises(RuntimeError) as ctx:
                run_llm._http_post_json(url, {}, {"model": "x"})
        self.assertIn("invalid model xyz", str(ctx.exception))

    def test_select_best_critical_disagreement_routes_to_needs_review(self):
        with tempfile.TemporaryDirectory() as td:
            case_root, case_dir = temp_case(td)
            import finalize_case
            r = run_cmd([sys.executable, "extract_facts.py", "999000001", str(case_dir / "registry.json"), str(FIX / "raw")])
            self.assertEqual(r.returncode, 0, r.stderr)
            reg = json.loads((case_dir / "registry.json").read_text(encoding="utf-8"))
            flag = json.loads((case_dir / "audit_flag.json").read_text(encoding="utf-8"))
            (case_dir / "expected-audit.json").write_text(
                json.dumps(finalize_case.build_expected_audit(reg, flag), ensure_ascii=False), encoding="utf-8"
            )
            # Change model-b to "Signaler une anomalie"
            mb_md = case_dir / "runs" / "TE-999000001__model-b__high.md"
            mb_fp = case_dir / "runs" / "facts-999000001__model-b__high.json"
            mb_md.write_text(
                mb_md.read_text(encoding="utf-8").replace("- Constat — Analyse simple", "- Constat — Signaler une anomalie"),
                encoding="utf-8",
            )
            mb_facts = json.loads(mb_fp.read_text(encoding="utf-8"))
            mb_facts["verdict"]["Constat"] = "Signaler une anomalie"
            mb_fp.write_text(json.dumps(mb_facts, ensure_ascii=False), encoding="utf-8")
            rc, final_md, _ = select_best.select_case("999000001", case_dir, case_dir / "runs")
            self.assertEqual(rc, 2)
            self.assertIsNone(final_md)
            self.assertFalse((case_dir / "FINAL" / "TE-999000001.md").exists())
            nr = (case_dir / "NEEDS-REVIEW.md").read_text(encoding="utf-8")
            self.assertIn("Signaler une anomalie", nr)
            sj = json.loads((case_dir / "selection.json").read_text(encoding="utf-8"))
            self.assertEqual(sj["status"], "needs_review")
            self.assertTrue(sj["critical_disagreements"])

    def test_export_scorecard_rejects_placeholder_and_uses_date_fallback(self):
        import export_scorecard
        with tempfile.TemporaryDirectory() as td:
            case_root, case_dir = temp_case(td)
            r = run_cmd([sys.executable, "extract_facts.py", "999000001", str(case_dir / "registry.json"), str(FIX / "raw")])
            self.assertEqual(r.returncode, 0, r.stderr)
            fp = case_dir / "runs" / "facts-999000001__model-a__high.json"
            facts = json.loads(fp.read_text(encoding="utf-8"))
            for s in facts["sources_consulted"]:
                s.pop("consulted", None)
                s["date"] = "2026-12-30"
            fp.write_text(json.dumps(facts, ensure_ascii=False), encoding="utf-8")
            with patch.dict(os.environ, {"TE_CASES_DIR": str(case_root)}):
                with self.assertRaises(ValueError):
                    export_scorecard.build_scorecard("999000001", "model-a", {"contributor": {"github_handle": "your-github-handle"}})
                sc, _, _ = export_scorecard.build_scorecard("999000001", "model-a", {"contributor": {"github_handle": "real-user"}})
            self.assertEqual(sc["sources"][0]["accessed_date"], "2026-12-30")


class TestWave2UnifiedCLI(unittest.TestCase):
    def test_te_cli_end_to_end_offline(self):
        with tempfile.TemporaryDirectory() as td:
            raw = Path(td) / "raw"
            shutil.copytree(FIX / "raw", raw)
            files = {
                p.name: {"bytes": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                for p in sorted(raw.iterdir()) if p.is_file()
            }
            (raw / "manifest.json").write_text(json.dumps({"files": files}), encoding="utf-8")
            case_root, case_dir = temp_case(td)
            cfg = Path(td) / "config.json"
            cfg.write_text(json.dumps({
                "contributor": {"github_handle": "real-cli-user"},
                "models": [{"slug": "model-a", "label": "Demo Model A", "effort": "high", "priority": 0, "brand": "openai"}],
            }), encoding="utf-8")
            env = {"TE_CASES_DIR": str(case_root), "TE_RAW_DIR": str(raw), "TE_CONFIG": str(cfg)}

            r = run_cmd([sys.executable, "te.py", "index", "--raw-dir", str(raw), "--out", str(raw / "index.db")], env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            r = run_cmd([sys.executable, "te.py", "prepare", "999000001", "--skip-api-check", "--refresh-base"], env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            md = case_dir / "runs" / "TE-999000001__model-a__high.md"
            fp = case_dir / "runs" / "facts-999000001__model-a__high.json"
            r = run_cmd([sys.executable, "te.py", "check", "--format-only", str(md), str(fp), "--allow-suffixed-name"], env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            r = run_cmd([sys.executable, "te.py", "finalize", "999000001", "--config", str(cfg)], env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((case_dir / "FINAL" / "TE-999000001.md").exists())
            self.assertTrue((case_dir / "selection.json").exists())
            qout = Path(td) / "queue.md"
            r = run_cmd([sys.executable, "te.py", "queue", "--all", "--cases-dir", str(case_root), "--out", str(qout)], env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("999000001", qout.read_text(encoding="utf-8"))
            r = run_cmd([sys.executable, "te.py", "scorecard", "999000001", "model-a", "--config", str(cfg)], env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((case_dir / "scorecard-model-a.json").exists())

if __name__ == "__main__":
    unittest.main()
