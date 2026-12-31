#!/usr/bin/env python3
"""CLI unifié EU Grant Audit Toolkit (stdlib uniquement, zéro POST vers Transparence Europe).
Sous-commandes : sync | index | scan | prepare | run | finalize | audit | batch | check | compare | queue | scorecard
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from te_audit import check as te_check  # noqa: E402
from te_audit import data as te_data  # noqa: E402
from te_audit import export as te_export  # noqa: E402
from te_audit import llm as te_llm  # noqa: E402
from te_audit import scan as te_scan  # noqa: E402


def _cmd_audit(argv):
    ap = argparse.ArgumentParser(prog="te.py audit", description="Exécute prepare -> run -> finalize in-process.")
    ap.add_argument("case_id")
    ap.add_argument("--config", default=None)
    ap.add_argument("--skip-api-check", action="store_true")
    ap.add_argument("--with-xml", action="store_true")
    ap.add_argument("--skip-xml", action="store_true")
    ap.add_argument("--programme", choices=("horizon", "h2020"), default=None)
    ap.add_argument("--model", default=None)
    ap.add_argument("--mode", choices=("assisted", "raw"), default="assisted")
    ap.add_argument("--max-corrections", type=int, default=2)
    args = ap.parse_args(argv)

    prep_argv = [args.case_id]
    if args.skip_api_check:
        prep_argv.append("--skip-api-check")
    if args.with_xml:
        prep_argv.append("--with-xml")
    if args.skip_xml:
        prep_argv.append("--skip-xml")
    if args.programme:
        prep_argv += ["--programme", args.programme]
    rc = te_data.prepare_main(prep_argv)
    if rc != 0:
        return rc

    run_argv = [args.case_id, "--mode", args.mode, "--max-corrections", str(args.max_corrections)]
    if args.config:
        run_argv += ["--config", args.config]
    if args.model:
        run_argv += ["--model", args.model]
    rc = te_llm.main(run_argv)
    if rc != 0:
        print(f"WARN: run terminé avec code {rc}, tentative de finalize_case pour diagnostiquer")

    fin_argv = [args.case_id]
    if args.config:
        fin_argv += ["--config", args.config]
    return te_check.finalize_main(fin_argv)


def _cmd_check(argv):
    if "--format-only" in argv:
        clean = [a for a in argv if a != "--format-only"]
        return te_check.check_format_main(clean)
    return te_check.check_te_main(argv)


COMMANDS = {
    "sync": te_data.download_main,
    "index": te_data.index_main,
    "scan": te_scan.scan_main,
    "prepare": te_data.prepare_main,
    "run": te_llm.main,
    "finalize": te_check.finalize_main,
    "audit": _cmd_audit,
    "batch": te_llm.batch_main,
    "check": _cmd_check,
    "compare": te_check.compare_main,
    "queue": te_export.queue_main,
    "scorecard": te_export.scorecard_main,
}


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print(__doc__.strip())
        print("\nCommandes disponibles : " + ", ".join(COMMANDS))
        return 0
    cmd, rest = args[0], args[1:]
    handler = COMMANDS.get(cmd)
    if handler is None:
        print(f"FAIL: commande inconnue {cmd!r}. Choix: {', '.join(COMMANDS)}", file=sys.stderr)
        return 2
    return handler(rest)


if __name__ == "__main__":
    sys.exit(main())
