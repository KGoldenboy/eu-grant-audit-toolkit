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
            env = {"TE_CASES_DIR": str(case_root), "TE_RAW_DIR": str(FIX / "raw"), "TE_CONFIG": str(Path(td) / "no-config.json")}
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
            env = {"TE_CASES_DIR": str(case_root), "TE_RAW_DIR": str(FIX / "raw"), "TE_CONFIG": str(Path(td) / "no-config.json")}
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
                rc = run_llm.main(["999000001", "--config", str(cfg), "--model", "model-a", "--mode", "raw"])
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
                rc = run_llm.main(["999000001", "--config", str(cfg), "--model", "model-a", "--max-corrections", "2", "--mode", "raw"])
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
                rc = run_llm.main(["999000001", "--config", str(cfg), "--model", "model-a", "--max-corrections", "2", "--mode", "raw"])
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
        self.assertEqual(pat.findall("VAT EE101096243"), [])
        self.assertEqual(pat.findall("Amount 101134993.50 EUR"), [])
        self.assertEqual(pat.findall("Prefix 99.101134993"), [])
        id_re = re.compile(r"(?<![A-Za-z\d])(?:(?<=[A-Za-z]\d\.)|(?<!\d\.))101134993(?![A-Za-z\d])(?!\.\d)")
        self.assertIsNotNone(id_re.search("Grant 101134993."))
        self.assertIsNotNone(id_re.search("SI2.101134993"))
        self.assertIsNone(id_re.search("EE101134993"))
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
            env = {"TE_CASES_DIR": str(case_root), "TE_RAW_DIR": str(FIX / "raw"), "TE_CONFIG": str(Path(td) / "no-config.json")}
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
            with patch.dict(os.environ, {"TE_CONFIG": str(Path(td) / "no-config.json")}):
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


class TestWave3Capabilities(unittest.TestCase):
    def _make_zip(self, path, projects, orgs):
        import zipfile as zf
        proj_header = "id;acronym;status;startDate;endDate;terminationDate;totalCost;ecMaxContribution;ecSignatureDate;title;frameworkProgramme\n"
        org_header = "projectID;organisationID;name;role;endOfParticipation;ecContribution;netEcContribution;totalCost;country\n"
        with zf.ZipFile(path, "w") as z:
            z.writestr("project.csv", proj_header + "".join(projects))
            z.writestr("organization.csv", org_header + "".join(orgs))

    def test_assisted_mode_renders_deterministic_report(self):
        with tempfile.TemporaryDirectory() as td:
            model = {
                "slug": "model-a", "label": "Demo Model A", "provider": "openai_compatible",
                "base_url": "https://llm.example/v1", "api_key_env": "TEST_KEY",
                "model_id": "demo-a", "effort": "high", "priority": 0, "brand": "openai",
            }
            case_root, case_dir = temp_case(td)
            cfg = Path(td) / "config.json"
            cfg.write_text(json.dumps({"contributor": {"github_handle": "real-user"}, "models": [model]}), encoding="utf-8")
            for name in ["TE-999000001__model-a__high.md", "facts-999000001__model-a__high.json"]:
                (case_dir / "runs" / name).unlink()
            analysis = json.dumps({
                "verdict": {
                    "Constat": "Analyse simple",
                    "Résultat du calcul": "Calcul reproduit",
                    "Signalement associé": "Aucun",
                    "Pertinence": "Intérêt documenté",
                },
                "confidence": "moyenne",
                "sources_versions": {"[1]": "2026-01-15", "[2]": "2026", "[3]": "2026-01-15"},
                "qualitative_claims": [
                    {"ref": "[1]", "quote": "Projet clôturé le 30 Juin 2024"},
                    {"ref": "[3]", "quote": "arrêtés de manière anticipée"},
                ],
                "conclusion": "Le calcul CORDIS est reproduit et la résiliation est documentée. Aucune irrégularité n'est établie.",
                "analyse_financement": "La fiche [1] indique « Projet clôturé le 30 Juin 2024 ».",
                "objectifs_resultats": "Le reporting [3] mentionne des travaux « arrêtés de manière anticipée ».",
                "pertinence_limites": "Les pièces publiques restent partielles et une résiliation ne prouve ni faute ni perte.",
                "limitations": ["Données FTS limitées à 2022 dans la fixture."],
            })
            body = json.dumps({"choices": [{"message": {"content": analysis}}], "usage": {"prompt_tokens": 50, "completion_tokens": 30}}).encode()
            with patch.dict(os.environ, {"TE_CASES_DIR": str(case_root), "TEST_KEY": "secret"}), \
                 patch.object(run_llm.urllib.request, "urlopen", return_value=FakeResp(body)):
                rc = run_llm.main(["999000001", "--config", str(cfg), "--model", "model-a"])
            self.assertEqual(rc, 0)
            md_text = (case_dir / "runs" / "TE-999000001__model-a__high.md").read_text(encoding="utf-8")
            self.assertIn("project.csv ligne 2", md_text)
            self.assertIn("organization.csv lignes 2 à 3", md_text)
            self.assertIn("Arrêt en cours de projet", md_text)
            self.assertIn("2026-01-15", md_text)
            summary = json.loads((case_dir / "runs" / "run-summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["runs"][0]["mode"], "assisted")

    def test_batch_resume_and_budget_cap(self):
        with tempfile.TemporaryDirectory() as td:
            croot = Path(td) / "cases"
            # 111111111 already finalized -> skipped
            fdir = croot / "111111111" / "FINAL"
            fdir.mkdir(parents=True)
            (fdir / "TE-111111111.md").write_text("done", encoding="utf-8")
            called = []

            def fake_audit(cid):
                called.append(cid)
                rdir = croot / cid / "runs"
                rdir.mkdir(parents=True, exist_ok=True)
                (rdir / "run-summary.json").write_text(
                    json.dumps({"case_id": cid, "runs": [{"cost": 0.75}]}), encoding="utf-8"
                )
                return 0

            with patch.dict(os.environ, {"TE_CASES_DIR": str(croot)}):
                stats = run_llm.run_batch(
                    ["111111111", "222222222", "333333333"],
                    max_cost_usd=0.50,
                    workers=2,
                    audit_fn=fake_audit,
                )
            self.assertEqual(called, ["222222222"])
            self.assertEqual(stats["skipped"], 1)
            self.assertEqual(stats["done"], 1)
            self.assertEqual(stats["stopped_budget"], 1)
            self.assertAlmostEqual(stats["total_cost_usd"], 0.75, places=6)

    def test_scan_radar_all_four_classes_and_h2020_support(self):
        from te_audit import data as te_data, export as te_export, scan as te_scan
        with tempfile.TemporaryDirectory() as td:
            raw = Path(td) / "raw"
            raw.mkdir()
            # HORIZON projects: UK/CH gap, unexplained gap, terminated w/ consumed, overlap pair
            h_projs = [
                "100000001;UKGAP;SIGNED;2023-01-01;2026-12-31;;1000000;1000000;2022-12-01;Clean Grid Energy;HORIZON\n",
                "100000002;BADGAP;SIGNED;2023-01-01;2026-12-31;;1000000;1000000;2022-12-01;Quantum Radar Alpha;HORIZON\n",
                "100000003;TERM1;TERMINATED;2023-01-01;2026-12-31;2022-12-15;500000;500000;2022-11-01;Early Cancel Test;HORIZON\n",
                "100000004;OVLA;SIGNED;2023-01-01;2025-12-31;;800000;800000;2022-10-01;Solar Battery Storage Grid;HORIZON\n",
                "100000005;OVLB;SIGNED;2023-06-01;2026-06-30;;800000;800000;2023-01-01;Solar Battery Storage Network;HORIZON\n",
            ]
            h_orgs = [
                "100000001;901;EU Coord;coordinator;false;800000;800000;800000;FR\n",
                "100000001;902;UK Assoc;associatedPartner;false;0;0;200000;UK\n",
                "100000002;903;DE Coord;coordinator;false;700000;700000;1000000;DE\n",
                "100000003;904;IT Coord;coordinator;false;500000;500000;500000;IT\n",
                "100000004;910;Shared Org A;coordinator;false;400000;400000;400000;FR\n",
                "100000004;911;Shared Org B;participant;false;400000;400000;400000;DE\n",
                "100000005;910;Shared Org A;coordinator;false;400000;400000;400000;FR\n",
                "100000005;911;Shared Org B;participant;false;400000;400000;400000;DE\n",
            ]
            self._make_zip(raw / "cordis-HORIZONprojects-csv.zip", h_projs, h_orgs)
            # H2020 project
            h2020_projs = [
                "200000001;H20X;CLOSED;2018-01-01;2021-12-31;;400000;400000;2017-11-01;Legacy Climate Model;H2020\n",
            ]
            h2020_orgs = [
                "200000001;920;H2020 Coord;coordinator;false;400000;400000;400000;ES\n",
            ]
            self._make_zip(raw / "cordis-h2020projects-csv.zip", h2020_projs, h2020_orgs)
            # FTS CSV with conflict on 100000002 and over-ceiling/positive consumed on 100000003
            fts_header = (
                "Reference (Budget),Commitment contracted amount (EUR) (A),"
                "Additional/Reduced amount (EUR) (B),Commitment total amount (EUR) (A+B),"
                "Commitment consumed amount (EUR),Subject of grant or contract,"
                "Project ID,Project Acronym\n"
            )
            (raw / "2022_FTS_dataset_en.csv").write_text(
                fts_header
                + "REF.C1,500000,0,500000,100000,Conflict test,100000002,BADGAP\n"
                + "REF.T1,500000,0,500000,600000,Over ceiling term,100000003,TERM1\n",
                encoding="utf-8",
            )
            (raw / "2023_FTS_dataset_en.csv").write_text(
                fts_header
                + "REF.C1,500000,10000,510000,100000,Conflict test,100000002,BADGAP\n",
                encoding="utf-8",
            )
            files = {
                p.name: {"bytes": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                for p in sorted(raw.iterdir()) if p.is_file()
            }
            (raw / "manifest.json").write_text(json.dumps({"files": files}), encoding="utf-8")

            te_data.build_index(raw_dir=raw, out=raw / "index.db", programme="all")
            res = te_scan.scan_index(raw_dir=raw, programme="all")
            flags = res["flags"]
            gaps = {f["id"]: f["subtype"] for f in flags if f["kind"] == "allocation_gap"}
            self.assertEqual(gaps.get("100000001"), "uk_ch_associated_partner")
            self.assertEqual(gaps.get("100000002"), "unexplained_allocation_gap")
            terms = [f for f in flags if f["kind"] == "terminated" and f["id"] == "100000003"]
            self.assertEqual(len(terms), 1)
            self.assertEqual(terms[0]["termination_kind"], "Annulation")
            self.assertTrue(terms[0]["fts_consumed_positive"])
            anoms = {(f["id"], f["subtype"]) for f in flags if f["kind"] == "fts_anomaly"}
            self.assertIn(("100000002", "fts_conflict"), anoms)
            self.assertIn(("100000003", "fts_over_ceiling"), anoms)
            overlaps = [(f["id"], f["other"]) for f in flags if f["kind"] == "overlap"]
            self.assertIn(("100000004", "100000005"), overlaps)

            # H2020 extraction + dynamic scorecard programme
            reg_h2020 = te_data.extract_facts("200000001", raw_dir=raw, programme="h2020")
            self.assertEqual(reg_h2020["cordis"]["programme"], "H2020")
            self.assertIn("cordis-h2020projects-csv.zip", reg_h2020["sources"]["cordis_zip"])
            case_root = Path(td) / "cases"
            cdir = case_root / "200000001"
            (cdir / "runs").mkdir(parents=True)
            (cdir / "registry.json").write_text(json.dumps(reg_h2020), encoding="utf-8")
            md_h2020 = (
                "# 200000001 — Legacy Climate Model\n\n"
                "- Date de vérification — 2026-12-31\n- Modèle — Demo\n- Constat — Analyse simple\n"
                "- Résultat du calcul — Calcul reproduit\n- Signalement associé — Aucun\n- Pertinence — Intérêt documenté\n\n"
                "## Conclusion\nCalcul CORDIS reproduit avec confiance élevée sur données officielles clôturées.\n\n"
                "## Financement et calcul\nPlafond UE: 400000\n\n## Sources\n[1] https://cordis.europa.eu/project/id/200000001/fr\n"
            )
            (cdir / "runs" / "TE-200000001__demo__high.md").write_text(md_h2020, encoding="utf-8")
            (cdir / "runs" / "facts-200000001__demo__high.json").write_text(json.dumps({
                "id": "200000001", "model": "Demo",
                "verdict": {"Constat": "Analyse simple", "Résultat du calcul": "Calcul reproduit", "Signalement associé": "Aucun", "Pertinence": "Intérêt documenté"},
                "cordis": reg_h2020["cordis"], "fts": reg_h2020["fts"],
                "sources_consulted": [{"ref": "[1]", "url": "https://cordis.europa.eu/project/id/200000001/fr", "date": "2026-12-31", "nature": "CORDIS"}],
                "limitations": ["Aucune donnée FTS trouvée dans la fenêtre."],
            }), encoding="utf-8")
            with patch.dict(os.environ, {"TE_CASES_DIR": str(case_root)}):
                sc, _, _ = te_export.build_scorecard("200000001", "demo", {"contributor": {"github_handle": "real-user"}})
            self.assertEqual(sc["programme"], "H2020")

    def test_cordis_xml_metadata_parse_and_silent_fallback(self):
        from te_audit import data as te_data
        sample_xml = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<project xmlns="http://cordis.europa.eu">'
            b'<rcn>240123</rcn>'
            b'<contentUpdateDate>2025-11-18T14:22:00</contentUpdateDate>'
            b'</project>'
        )
        with tempfile.TemporaryDirectory() as td:
            meta = te_data.fetch_cordis_xml_meta("999000001", td, fetch_fn=lambda url, timeout=30: (200, sample_xml))
            self.assertEqual(meta["content_update_date"], "2025-11-18")
            self.assertEqual(meta["rcn"], "240123")
            self.assertTrue((Path(td) / "cordis_999000001.xml").exists())
            # Silent fallback on HTTP error
            def fail_fn(url, timeout=30):
                raise RuntimeError("HTTP 404")
            meta_err = te_data.fetch_cordis_xml_meta("999000001", td, fetch_fn=fail_fn)
            self.assertEqual(meta_err, {})

    def test_provider_list_cost_allowance_usage_url_and_dynamic_sources(self):
        from te_audit import data as te_data
        with tempfile.TemporaryDirectory() as td:
            model = {
                "slug": "model-a", "label": "Demo Model A", "provider": "openai_compatible",
                "base_url": "https://llm.example/v1", "api_key_env": "TEST_KEY",
                "model_id": "demo-a", "effort": "high", "priority": 0, "brand": "openai",
                "pricing": {"input": 10.0, "output": 20.0},
                "usage_url": "https://llm.example/v1/usage",
            }
            case_root, case_dir = temp_case(td)
            cfg = Path(td) / "config.json"
            cfg.write_text(json.dumps({"contributor": {"github_handle": "real-user"}, "models": [model]}), encoding="utf-8")
            envelope = json.dumps({"md": fixture_md(), "facts": fixture_facts()})
            body = json.dumps({
                "choices": [{"message": {"content": envelope}}],
                "usage": {
                    "prompt_tokens": 1000, "completion_tokens": 500,
                    "opencode": {"list_cost": 0.0042, "allowance": 12.34},
                },
            }).encode()
            with patch.dict(os.environ, {"TE_CASES_DIR": str(case_root), "TEST_KEY": "secret"}), \
                 patch.object(run_llm.urllib.request, "urlopen", return_value=FakeResp(body)):
                rc = run_llm.main(["999000001", "--config", str(cfg), "--model", "model-a", "--mode", "raw"])
            self.assertEqual(rc, 0)
            summary = json.loads((case_dir / "runs" / "run-summary.json").read_text(encoding="utf-8"))
            run = summary["runs"][0]
            self.assertAlmostEqual(run["cost"], 0.0042, places=8)
            self.assertEqual(run["allowance"], 12.34)

            # usage_url gauge before/after in batch_main + silent fallback on error
            usage_payload = json.dumps({"allowance": 10.0, "used": 1.25}).encode()
            buf = io.StringIO()
            with patch.object(run_llm.urllib.request, "urlopen", side_effect=[FakeResp(usage_payload), FakeResp(usage_payload)]), \
                 patch.object(run_llm, "run_batch", return_value={"done": 1, "skipped": 0, "needs_review": 0, "failed": 0, "stopped_budget": 0, "total_cost_usd": 0.0}), \
                 redirect_stdout(buf):
                rc_b = run_llm.batch_main(["--ids", "999000001", "--config", str(cfg)])
            self.assertEqual(rc_b, 0)
            self.assertIn("USAGE (avant): allowance=10.0, used=1.25", buf.getvalue())
            self.assertIn("USAGE (après): allowance=10.0, used=1.25", buf.getvalue())

            with patch.object(run_llm.urllib.request, "urlopen", side_effect=RuntimeError("down")):
                self.assertIsNone(run_llm.fetch_usage_gauge({"models": [model]}))

            # write_sources dynamic programme URL (H2020)
            sdir = Path(td) / "h2020_case"
            sdir.mkdir()
            pages = {
                "fr": {"url": "https://cordis.europa.eu/project/id/200000001/fr", "status": 200, "html": sdir / "a.html", "txt": sdir / "a.txt", "bytes": 10},
                "reporting": {"url": "https://cordis.europa.eu/project/id/200000001/reporting", "status": 200, "html": sdir / "b.html", "txt": sdir / "b.txt", "bytes": 10},
            }
            te_data.write_sources(sdir, "200000001", {"kind": "unknown"}, pages, "2026-12-31", programme="H2020")
            stxt = (sdir / "sources.txt").read_text(encoding="utf-8")
            self.assertIn("cordis-h2020projects-csv.zip", stxt)
            self.assertNotIn("cordis-HORIZONprojects-csv.zip", stxt)

    def test_vat_exclusion_rounding_guard_render_polish_and_html_date(self):
        from te_audit import data as te_data, render as te_render, scan as te_scan
        # 1. HTML /fr & /reporting update date parsing (FR/EN months + ISO contentUpdateDate priority)
        self.assertEqual(
            te_data.parse_cordis_html_update_date("Dernière mise à jour: 4 Novembre 2024"),
            "2024-11-04",
        )
        self.assertEqual(
            te_data.parse_cordis_html_update_date("Last update: 4 November 2024"),
            "2024-11-04",
        )
        self.assertEqual(
            te_data.parse_cordis_html_update_date("Dernière mise à jour: 12 Février 2025"),
            "2025-02-12",
        )
        self.assertEqual(
            te_data.parse_cordis_html_update_date(
                '<meta name="contentUpdateDate" content="2025-03-09T10:00:00">Dernière mise à jour: 4 Novembre 2024'
            ),
            "2025-03-09",
        )

        # 2. render.py singular organization.csv + deduplicated version prefix
        fb = json.loads((FIX / "case" / "facts-base.json").read_text(encoding="utf-8"))
        fb["cordis"]["org_csv_lines"] = [100105, 100105]
        analysis = {
            "verdict": {
                "Constat": "Analyse simple", "Résultat du calcul": "Calcul reproduit",
                "Signalement associé": "Aucun", "Pertinence": "Intérêt documenté",
            },
            "confidence": "moyenne",
            "sources_versions": {
                "[1]": "version Dernière mise à jour: 4 Novembre 2024",
                "[2]": "consultée le 2026-12-31; version non datée",
                "[3]": "Last update: 4 November 2024",
            },
            "qualitative_claims": [{"ref": "[1]", "quote": "Projet clôturé le 30 Juin 2024"}],
            "conclusion": "Calcul reproduit.",
            "analyse_financement": "« Projet clôturé le 30 Juin 2024 ».",
            "objectifs_resultats": "OK.",
            "pertinence_limites": "Limites.",
            "limitations": [],
        }
        md_out, _ = te_render.render_case_outputs(fb, analysis, "Demo", "high", verified_date="2026-12-31")
        self.assertIn("organization.csv ligne 100105,", md_out)
        self.assertNotIn("lignes 100105 à 100105", md_out)
        self.assertNotIn("version version", md_out)
        self.assertNotIn("version Dernière mise à jour", md_out)
        self.assertNotIn("version consultée le", md_out)
        self.assertIn("[1] version 4 Novembre 2024", md_out)
        self.assertIn("[2] version non datée", md_out)

        # 3. FTS column exclusions (VAT / registration / address / IBAN) + scan < 1 EUR rounding tolerance
        with tempfile.TemporaryDirectory() as td:
            raw = Path(td) / "raw"
            raw.mkdir()
            projs = [
                "101096243;EXCEED;SIGNED;2024-01-01;2028-12-31;;2500000;2500000;2023-07-27;ExCEED test;HORIZON\n",
                "190185351;ROUND;SIGNED;2023-01-01;2025-12-31;;2495788.75;2495788.75;2022-12-01;Rounding test;HORIZON\n",
                "101070891;NEMO;SIGNED;2023-01-01;2026-12-31;;2951565.88;2951565.88;2022-12-01;Real over ceiling;HORIZON\n",
            ]
            orgs = [
                "101096243;901;Org A;coordinator;false;2500000;2500000;2500000;FR\n",
                "190185351;902;Org B;coordinator;false;2495788.75;2495788.75;2495788.75;DE\n",
                "101070891;903;Org C;coordinator;false;2951565.88;2951565.88;2951565.88;IT\n",
            ]
            self._make_zip(raw / "cordis-HORIZONprojects-csv.zip", projs, orgs)
            fts_header = (
                "Reference (Budget),VAT number of beneficiary,Main registration number of beneficiary,"
                "Address,Postal code,NUTS2,Budget line number,IBAN,"
                "Commitment contracted amount (EUR) (A),Additional/Reduced amount (EUR) (B),"
                "Commitment total amount (EUR) (A+B),Commitment consumed amount (EUR),"
                "Subject of grant or contract,Project ID,Project Acronym\n"
            )
            (raw / "2022_FTS_dataset_en.csv").write_text(
                fts_header
                + "JAG.1,EE101096243,101096243,101096243 Rd,101096243,EE,101096243,EE101096243,5000000,0,5000000,5000000,101094065 - OLAMUR,N/A,OLAMUR\n"
                + "JAG.2,DE1,N/A,Addr,12345,DE,01,DE1,2495789.00,0,2495789.00,2495789.00,190185351 - ROUND,N/A,ROUND\n"
                + "JAG.3,IT1,N/A,Addr,12345,IT,01,IT1,3406233.00,0,3406233.00,3406233.00,101070891 - NEMO,N/A,NEMO\n",
                encoding="utf-8",
            )
            files = {
                p.name: {"bytes": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                for p in sorted(raw.iterdir()) if p.is_file()
            }
            (raw / "manifest.json").write_text(json.dumps({"files": files}), encoding="utf-8")
            # CSV fallback check
            reg_csv = te_data.extract_facts("101096243", raw_dir=raw)
            self.assertEqual(reg_csv["fts"]["exact_project_id_hits"], 0)
            # Indexed check + scan check
            te_data.build_index(raw_dir=raw, out=raw / "index.db", programme="horizon")
            reg_idx = te_data.extract_facts("101096243", raw_dir=raw)
            self.assertEqual(reg_idx["fts"]["exact_project_id_hits"], 0)
            over = {
                f["id"] for f in te_scan.scan_index(raw_dir=raw)["flags"]
                if f["kind"] == "fts_anomaly" and f["subtype"] == "fts_over_ceiling"
            }
            self.assertEqual(over, {"101070891"})

    def test_prefinancing_calibration_in_prompts_and_scan(self):
        import sqlite3
        from te_audit import scan as te_scan
        self.assertIn("ERC 60–65 %", run_llm.ASSISTED_SYSTEM_PROMPT)
        self.assertIn("MSCA 70 %", run_llm.ASSISTED_SYSTEM_PROMPT)
        self.assertIn("ERC 60–65 %", run_llm.SYSTEM_PROMPT)
        self.assertIn("MSCA 70 %", run_llm.SYSTEM_PROMPT)

        with tempfile.TemporaryDirectory() as td:
            raw = Path(td) / "raw"
            raw.mkdir()
            db_path = raw / "index.db"
            con = sqlite3.connect(db_path)
            con.executescript("""
                create table cordis_projects(id text primary key, line integer, programme text, data text);
                create table cordis_orgs(project_id text, org_id text, line integer, data text);
                create table fts_rows(year integer, line integer, ref text, subject text, project_id text,
                                      acronym text, a text, b text, consumed text, ab text,
                                      primary key(year, line));
                create table fts_id_index(token text, year integer, line integer);
            """)
            projects = [
                ("101044361", 2, "HORIZON", {"status": "SIGNED", "fundingScheme": "HORIZON-ERC", "masterCall": "ERC-2021-COG", "ecMaxContribution": "602003.88", "startDate": "2022-09-01", "endDate": "2026-01-31"}),
                ("101105640", 3, "HORIZON", {"status": "SIGNED", "fundingScheme": "HORIZON-TMA-MSCA-PF-EF", "masterCall": "HORIZON-MSCA-2022-PF-01", "ecMaxContribution": "143754", "startDate": "2023-09-01", "endDate": "2025-08-31"}),
                ("101070891", 4, "HORIZON", {"status": "SIGNED", "fundingScheme": "HORIZON-EIC", "masterCall": "HORIZON-EIC-2021-PATHFINDERCHALLENGES-01", "ecMaxContribution": "2951565.88", "startDate": "2022-10-01", "endDate": "2026-09-30"}),
            ]
            for pid, ln, prog, pdata in projects:
                con.execute("insert into cordis_projects values (?,?,?,?)", (pid, ln, prog, json.dumps(pdata)))
            fts = [
                (2022, 10, "REF.1", "ERC", "101044361", "UNEQ", "1862332", "0", "1210516", "1862332"),
                (2023, 11, "REF.2", "MSCA", "101105640", "OMAT", "211755", "0", "148228", "211755"),
                (2022, 12, "REF.3", "EIC", "101070891", "NEMO", "3406233", "0", "3406233", "3406233"),
            ]
            for row in fts:
                con.execute("insert into fts_rows values (?,?,?,?,?,?,?,?,?,?)", row)
                con.execute("insert into fts_id_index values (?,?,?)", (row[4], row[0], row[1]))
            con.commit()
            con.close()
            flags = {
                f["id"]: (f["subtype"], f["severity"])
                for f in te_scan.scan_index(raw_dir=raw)["flags"]
                if f["kind"] == "fts_anomaly"
            }
            self.assertEqual(flags["101044361"], ("fts_over_ceiling_check_prefinancing", 1))
            self.assertEqual(flags["101105640"], ("fts_over_ceiling_check_prefinancing", 1))
            self.assertEqual(flags["101070891"], ("fts_over_ceiling", 3))


if __name__ == "__main__":
    unittest.main()
