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
        with tempfile.TemporaryDirectory() as td:
            payloads = [b"ZIPDATA", b"<html>help</html>", b"a,b\n1,2\n"]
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
            self.assertNotIn("temperature", seen["body"])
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

if __name__ == "__main__":
    unittest.main()
