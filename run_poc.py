#!/usr/bin/env python
"""One-command POC demo.

    python run_poc.py                    # auto: AWS if credentials exist, else local
    python run_poc.py --backend local    # fully offline, deterministic
    python run_poc.py --backend aws --models amazon.nova-pro-v1:0

Seeds the store, processes every sample claim end to end and writes the model
comparison report to results/.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.config import load_settings
from app.evaluation import run_comparison
from app.processor import build_processor
from app.storage import seed_store


def _print_result(result: dict) -> None:
    key = result.get("document", {}).get("key", "?")
    if "error" in result:
        print(f"  FAILED  {key}: {result['error']}")
        return
    decision = result["decision"]["status"]
    doc_type = result.get("classification", {}).get("doc_type", "?")
    totals = result.get("totals", {})
    citations = [
        c.get("clause_id") for c in result.get("policy_context", {}).get("citations", [])
    ][:3]
    print(
        f"  {decision:<12} {doc_type:<16} {totals.get('latency_ms', 0):>7.0f} ms  "
        f"${totals.get('cost_usd', 0):.5f}  {key}"
    )
    print(f"     cited: {', '.join(citations) or '-'}")
    if decision != "auto_approve":
        for reason in result["decision"]["reasons"]:
            print(f"     reason: {reason}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Claim document POC demo")
    parser.add_argument(
        "--backend", choices=["auto", "local", "aws"], default=None,
        help="Storage/model backend (default: auto)"
    )
    parser.add_argument(
        "--models", nargs="*", default=None,
        help="Model ids to compare (default: the shortlist)"
    )
    parser.add_argument("--skip-seed", action="store_true")
    parser.add_argument("--no-eval", action="store_true")
    args = parser.parse_args(argv)

    settings = load_settings(backend=args.backend) if args.backend else load_settings()
    processor = build_processor(settings)
    mode = processor.mode
    simulated = bool(getattr(processor.invoker, "simulated", False))

    print("=" * 78)
    print("Claim document automation - POC")
    print("=" * 78)
    print(f"backend : {mode}" + ("  (models simulated)" if simulated else "  (live Bedrock)"))
    print(f"region  : {settings.region}")
    print(f"store   : {'s3://' + settings.bucket if mode == 'aws' else settings.store_dir}")
    print(f"kb      : {processor.kb.stats()}")
    print()

    if not args.skip_seed:
        uploaded = seed_store(processor.store, settings)
        print(f"Seeded {len(uploaded)} documents into the store.")

    keys = [
        item["key"]
        for item in processor.store.list(settings.claims_prefix)
        if not item["key"].endswith("/")
    ]
    if not keys:
        print("No claim documents found. Run without --skip-seed or upload claims.")
        return 2

    print(f"\nProcessing {len(keys)} claim(s):")
    results = []
    failures = 0
    for key in keys:
        result = processor.process(key)
        results.append(result)
        _print_result(result)
        failures += int(result.get("decision", {}).get("status") == "failed")

    if not args.no_eval:
        models = args.models or settings.comparison_models
        print(f"\nEvaluating {len(models)} model(s) against the golden labels:")
        comparison = run_comparison(
            processor,
            models,
            keys,
            settings.samples_dir / "gold_labels.json",
            settings.results_dir,
        )
        if simulated:
            print("  NOTE: offline mock profiles - accuracy and latency are simulated.\n")
        print(
            f"  {'model':<24} {'json':>5} {'field':>6} {'crit':>6} {'decision':>9} "
            f"{'valid':>6} {'lat(ms)':>8} {'cost/claim':>11}"
        )
        print("  " + "-" * 82)
        for model in comparison["models"]:
            print(
                f"  {model['model_label']:<24} "
                f"{model['json_valid_rate']:>5.0%} "
                f"{model['field_accuracy']:>6.0%} "
                f"{model['critical_field_accuracy']:>6.0%} "
                f"{model['decision_match_rate']:>9.0%} "
                f"{model['avg_validation_score']:>6.2f} "
                f"{model['avg_extraction_latency_ms']:>8.0f} "
                f"${model['avg_pipeline_cost_usd']:>10.5f}"
            )
        print(f"\n  report: {Path(settings.results_dir) / 'evaluation_report.html'}")
        print(f"  table : {Path(settings.results_dir) / 'model_comparison.md'}")

    print(f"\nDone. {len(results) - failures}/{len(results)} claims processed successfully.")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
