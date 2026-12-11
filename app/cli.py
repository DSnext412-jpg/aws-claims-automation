"""Command line interface.

    python -m app.cli init
    python -m app.cli process --all
    python -m app.cli evaluate --live
    python -m app.cli serve
    python -m app.cli doctor
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import load_settings
from .evaluation import run_comparison
from .invoker import probe_model
from .models import MODEL_CATALOGUE
from .processor import build_processor
from .storage import make_store, seed_store


def _settings(args):
    return load_settings(backend=args.backend) if args.backend else load_settings()


def _ensure_seeded(processor, settings, assume_yes: bool) -> None:
    claims = [i for i in processor.store.list(settings.claims_prefix)]
    if claims:
        return
    if not assume_yes:
        print("No claims in the store.")
    uploaded = seed_store(processor.store, settings)
    print(f"Seeded {len(uploaded)} documents into the store.")


def cmd_init(args) -> int:
    settings = _settings(args)
    store, mode = make_store(settings)
    if mode == "aws":
        store.ensure_bucket()
        print(f"Bucket ready: s3://{settings.bucket} ({settings.region})")
    else:
        print(f"Local store ready: {settings.store_dir}")
    uploaded = seed_store(store, settings)
    for key in uploaded:
        print(f"  uploaded {key}")
    print("\nNext steps:")
    if mode == "aws":
        print("  1. Enable model access in the Bedrock console for the shortlisted models")
        print("  2. python -m app.cli doctor --probe")
        print("  3. python -m app.cli process --all")
    else:
        print("  1. python -m app.cli process --all --backend local")
        print("  2. python -m app.cli evaluate --backend local")
        print("  3. python -m app.cli serve --backend local")
    return 0


def cmd_process(args) -> int:
    settings = _settings(args)
    processor = build_processor(settings)
    _ensure_seeded(processor, settings, assume_yes=True)
    if args.all:
        keys = [i["key"] for i in processor.store.list(settings.claims_prefix)]
    elif args.key:
        keys = args.key
    else:
        print("Provide --key KEY (repeatable) or --all", file=sys.stderr)
        return 2

    overrides = {}
    if args.understanding_model:
        overrides["understanding"] = args.understanding_model
    if args.extraction_model:
        overrides["extraction"] = args.extraction_model
    if args.summary_model:
        overrides["summary"] = args.summary_model

    failures = 0
    for key in keys:
        print(f"\nProcessing {key} ...")
        try:
            result = processor.process(key, model_overrides=overrides)
        except Exception as exc:
            print(f"  ERROR: {exc}")
            failures += 1
            continue
        print(f"  decision : {result['decision']['status']}")
        for reason in result["decision"]["reasons"]:
            print(f"             - {reason}")
        print(f"  type     : {result['classification'].get('doc_type')}")
        print(
            "  coverage : "
            f"{result['coverage']['data'].get('coverage_status', 'n/a')} "
            f"({', '.join(c['clause_id'] or '?' for c in result['coverage']['data'].get('applicable_clauses', []))})"
        )
        print(f"  latency  : {result['totals']['latency_ms']:.0f} ms")
        print(f"  cost     : ${result['totals']['cost_usd']:.5f}")
        if args.json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print("\n" + result["summary"]["text"])
    return 1 if failures else 0


def cmd_evaluate(args) -> int:
    settings = _settings(args)
    processor = build_processor(settings)
    simulated = bool(getattr(processor.invoker, "simulated", False))
    if args.live and simulated:
        print(
            "AWS live evaluation requested but no credentials/backend are available.\n"
            "Configure credentials and unset CLAIM_BACKEND=local.",
            file=sys.stderr,
        )
        return 2

    keys = [i["key"] for i in processor.store.list(settings.claims_prefix)]
    if not keys:
        seed_store(processor.store, settings)
        keys = [i["key"] for i in processor.store.list(settings.claims_prefix)]
    if args.limit:
        keys = keys[: args.limit]

    models = args.models or settings.comparison_models
    comparison = run_comparison(
        processor,
        models,
        keys,
        settings.samples_dir / "gold_labels.json",
        settings.results_dir,
    )
    print(comparison["note"])
    print(
        f"{'model':<24} {'json':>6} {'field':>6} {'crit':>6} {'decision':>9} "
        f"{'valid':>6} {'lat(ms)':>8} {'cost/claim':>11}"
    )
    for model in comparison["models"]:
        print(
            f"{model['model_label']:<24} {model['json_valid_rate']:>6.0%} "
            f"{model['field_accuracy']:>6.0%} {model['critical_field_accuracy']:>6.0%} "
            f"{model['decision_match_rate']:>9.0%} {model['avg_validation_score']:>6.2f} "
            f"{model['avg_extraction_latency_ms']:>8.0f} "
            f"${model['avg_pipeline_cost_usd']:>10.5f}"
        )
    print(f"\nReports: {settings.results_dir}")
    return 0


def cmd_serve(args) -> int:
    from .web import create_app

    settings = _settings(args)
    app = create_app(settings)
    print(f"Starting web UI on http://127.0.0.1:{args.port} (backend: {app.config['MODE']})")
    app.run(host=args.host, port=args.port, debug=args.debug)
    return 0


def cmd_doctor(args) -> int:
    settings = _settings(args)
    from .storage import aws_credentials_available

    print("Claim automation - environment check")
    print(f"  python            : {sys.version.split()[0]}")
    try:
        import boto3

        print(f"  boto3             : {boto3.__version__}")
    except ImportError:
        print("  boto3             : NOT INSTALLED")
    print(f"  region            : {settings.region}")
    print(f"  bucket            : {settings.bucket}")
    print(f"  backend setting   : {settings.backend}")
    print(f"  AWS credentials   : {'found' if aws_credentials_available(settings.region) else 'not found'}")

    store, mode = make_store(settings)
    print(f"  resolved backend  : {mode}")
    print(f"  prompt templates  : {len(list(Path(settings.prompts_dir).glob('*.json')))}")
    print("  role models:")
    for role in ("understanding", "extraction", "summary", "embedding"):
        model_id = settings.model_for(role)
        print(f"    {role:<14}: {model_id}")
    print(f"  catalogue entries : {len(MODEL_CATALOGUE)}")

    if args.probe:
        from .invoker import make_invoker

        invoker = make_invoker(settings, mode)
        print("\n  probing models (1 token round trip):")
        for role in ("understanding", "extraction", "summary"):
            result = probe_model(invoker, settings.model_for(role))
            status = "ok" if result["ok"] else f"FAILED - {result['error'][:90]}"
            print(f"    {role:<14}: {status}")
    return 0


def cmd_feedback(args) -> int:
    settings = _settings(args)
    path = Path(settings.local_root) / "feedback.jsonl"
    if not path.is_file():
        print("No feedback recorded yet.")
        return 0
    entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    positive = sum(1 for e in entries if e.get("rating") == "up")
    print(f"Feedback entries : {len(entries)}")
    print(f"Helpful          : {positive}")
    print(f"Not helpful      : {len(entries) - positive}")
    recent = entries[-5:]
    if recent:
        print("\nRecent comments:")
        for entry in recent:
            print(f"  [{entry.get('rating')}] {entry.get('comment', '')[:100]}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="claim-poc", description="Claim document automation POC")
    backend_parent = argparse.ArgumentParser(add_help=False)
    backend_parent.add_argument(
        "--backend",
        choices=["auto", "local", "aws"],
        default=None,
        help="storage/model backend for this command",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", parents=[backend_parent], help="create the bucket/store and upload samples")
    init.set_defaults(func=cmd_init)

    process = sub.add_parser("process", parents=[backend_parent], help="process claim documents")
    process.add_argument("--key", action="append", help="claim key (repeatable)")
    process.add_argument("--all", action="store_true", help="process every claim in the store")
    process.add_argument("--json", action="store_true", help="print full JSON result")
    process.add_argument("--understanding-model")
    process.add_argument("--extraction-model")
    process.add_argument("--summary-model")
    process.set_defaults(func=cmd_process)

    evaluate = sub.add_parser("evaluate", parents=[backend_parent], help="compare models against golden labels")
    evaluate.add_argument("--models", nargs="*")
    evaluate.add_argument("--limit", type=int, default=0)
    evaluate.add_argument("--live", action="store_true", help="fail if models are simulated")
    evaluate.set_defaults(func=cmd_evaluate)

    serve = sub.add_parser("serve", parents=[backend_parent], help="run the Flask web UI")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=5000)
    serve.add_argument("--debug", action="store_true")
    serve.set_defaults(func=cmd_serve)

    doctor = sub.add_parser("doctor", parents=[backend_parent], help="check environment and model access")
    doctor.add_argument("--probe", action="store_true", help="make a tiny live call per model")
    doctor.set_defaults(func=cmd_doctor)

    feedback = sub.add_parser("feedback", parents=[backend_parent], help="summarise collected feedback")
    feedback.set_defaults(func=cmd_feedback)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
