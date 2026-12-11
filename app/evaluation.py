"""Offline evaluation harness: golden labels, field accuracy, cost and latency.

The harness is deliberately model-agnostic - on AWS it runs the real Bedrock
invoker, locally it runs the deterministic mock. Results always record which
one was used so a simulated table can never be passed off as a live benchmark.
"""

from __future__ import annotations

import csv
import html
import json
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import get_spec
from .validator import parse_amount, parse_date

FIELD_LABELS = {
    "claim_reference": "Claim ref",
    "claimant_name": "Claimant",
    "policy_number": "Policy no.",
    "policy_type": "Policy type",
    "incident_date": "Incident date",
    "claim_amount": "Claim amount",
    "incident_description": "Description",
}
CRITICAL_FIELDS = ["claimant_name", "policy_number", "incident_date", "claim_amount"]


def load_gold(path: str | Path) -> dict[str, dict]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return {Path(k).name: v for k, v in raw.items()}


def _norm(value: Any) -> str:
    return " ".join(str(value or "").casefold().split())


def _amount_equal(pred: Any, gold: Any) -> bool:
    pv, pc = parse_amount(pred)
    gv, gc = parse_amount(gold)
    if gv is None:
        return pv is None
    if pv is None or abs(pv - gv) > 0.01:
        return False
    if gc and pc and gc != pc:
        return False
    return True


def _date_equal(pred: Any, gold: Any) -> bool:
    gd = parse_date(gold)
    pd = parse_date(pred)
    if gd is None:
        return pd is None
    return pd == gd


def score_extraction(prediction: dict, gold: dict) -> dict:
    scores: dict[str, bool] = {
        "claim_reference": _norm(prediction.get("claim_reference"))
        == _norm(gold.get("claim_reference")),
        "claimant_name": _norm(prediction.get("claimant_name"))
        == _norm(gold.get("claimant_name")),
        "policy_number": (
            _norm(prediction.get("policy_number")) == _norm(gold.get("policy_number"))
            if gold.get("policy_number")
            else not prediction.get("policy_number")
        ),
        "policy_type": _norm(prediction.get("policy_type")) == _norm(gold.get("policy_type")),
        "incident_date": _date_equal(
            prediction.get("incident_date"), gold.get("incident_date")
        ),
        "claim_amount": _amount_equal(
            prediction.get("claim_amount"), gold.get("claim_amount")
        ),
    }
    keywords = [k.casefold() for k in gold.get("incident_description_keywords", [])]
    description = _norm(prediction.get("incident_description"))
    hits = sum(1 for k in keywords if k in description)
    scores["incident_description"] = bool(keywords) and hits / len(keywords) >= 0.5

    accuracy = sum(scores.values()) / len(scores)
    critical = [scores[f] for f in CRITICAL_FIELDS]
    return {
        "fields": scores,
        "accuracy": round(accuracy, 3),
        "critical_accuracy": round(sum(critical) / len(critical), 3),
        "description_keyword_hits": f"{hits}/{len(keywords)}" if keywords else "n/a",
    }


def evaluate_document(result: dict, gold: dict) -> dict:
    extraction_block = result.get("extraction", {})
    prediction = extraction_block.get("data") or {}
    validation = extraction_block.get("validation") or {}
    scores = score_extraction(prediction, gold)
    usage = result.get("usage", [])
    extraction_usage = next(
        (u for u in usage if u.get("stage") == "extraction"),
        {},
    )
    return {
        **scores,
        "json_parse_ok": bool((validation.get("details") or {}).get("json_parse_ok")),
        "validation_score": validation.get("score", 0.0),
        "validation_errors": len(
            [i for i in validation.get("issues", []) if i.get("level") == "error"]
        ),
        "decision": (result.get("decision") or {}).get("status", "unknown"),
        "decision_matches_gold": (result.get("decision") or {}).get("status")
        == gold.get("expected_decision"),
        "extraction_latency_ms": extraction_usage.get("latency_ms", 0.0),
        "pipeline_latency_ms": (result.get("totals") or {}).get("latency_ms", 0.0),
        "pipeline_cost_usd": (result.get("totals") or {}).get("cost_usd", 0.0),
        "prediction": prediction,
        "summary": (result.get("summary") or {}).get("text", ""),
        "summary_score": ((result.get("summary") or {}).get("validation") or {}).get(
            "score", 0.0
        ),
        "citations": [
            c.get("clause_id") for c in (result.get("policy_context") or {}).get("citations", [])
        ],
    }


def _mean(values: list[float]) -> float:
    return round(statistics.mean(values), 3) if values else 0.0


def evaluate_model(
    processor, model_id: str, doc_keys: list[str], gold_by_name: dict[str, dict]
) -> dict:
    rows: list[dict] = []
    for key in doc_keys:
        gold = gold_by_name.get(Path(key).name)
        if not gold:
            continue
        try:
            result = processor.process(
                key, model_overrides={"extraction": model_id}, save=False
            )
            row = evaluate_document(result, gold)
        except Exception as exc:
            row = {
                "error": str(exc),
                "accuracy": 0.0,
                "critical_accuracy": 0.0,
                "json_parse_ok": False,
                "validation_score": 0.0,
                "decision_matches_gold": False,
                "extraction_latency_ms": 0.0,
                "pipeline_cost_usd": 0.0,
            }
        row["document"] = key
        rows.append(row)

    valid = [r for r in rows if "error" not in r]
    spec = get_spec(model_id)
    aggregate = {
        "model_id": model_id,
        "model_label": spec.label,
        "documents": len(rows),
        "errors": len(rows) - len(valid),
        "json_valid_rate": _mean([1.0 if r["json_parse_ok"] else 0.0 for r in rows]),
        "field_accuracy": _mean([r["accuracy"] for r in rows]),
        "critical_field_accuracy": _mean([r["critical_accuracy"] for r in rows]),
        "decision_match_rate": _mean(
            [1.0 if r["decision_matches_gold"] else 0.0 for r in rows]
        ),
        "avg_validation_score": _mean([r["validation_score"] for r in rows]),
        "avg_extraction_latency_ms": _mean([r["extraction_latency_ms"] for r in rows]),
        "avg_pipeline_cost_usd": _mean([r["pipeline_cost_usd"] for r in rows]),
        "total_pipeline_cost_usd": round(
            sum(r["pipeline_cost_usd"] for r in rows), 6
        ),
        "input_usd_per_1k": spec.input_usd_per_1k,
        "output_usd_per_1k": spec.output_usd_per_1k,
        "rows": rows,
    }
    return aggregate


def run_comparison(
    processor,
    model_ids: list[str],
    doc_keys: list[str],
    gold_path: str | Path,
    output_dir: str | Path,
) -> dict:
    gold_by_name = load_gold(gold_path)
    started = datetime.now(timezone.utc)
    aggregates = [
        evaluate_model(processor, model_id, doc_keys, gold_by_name)
        for model_id in model_ids
    ]
    comparison = {
        "generated_at": started.isoformat(timespec="seconds"),
        "mode": processor.mode,
        "simulated": bool(getattr(processor.invoker, "simulated", False)),
        "note": (
            "SIMULATED RESULTS - produced by the offline mock profiles, not by "
            "live Bedrock models. Run `python -m app.cli evaluate --live` on AWS "
            "for real measurements."
            if getattr(processor.invoker, "simulated", False)
            else "Live Bedrock results."
        ),
        "documents": [Path(k).name for k in doc_keys],
        "gold_labels": str(gold_path),
        "models": aggregates,
    }
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "model_comparison.json").write_text(
        json.dumps(comparison, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    write_csv(comparison, out / "model_comparison.csv")
    (out / "model_comparison.md").write_text(
        render_markdown(comparison), encoding="utf-8"
    )
    (out / "evaluation_report.html").write_text(
        render_html(comparison), encoding="utf-8"
    )
    return comparison


def write_csv(comparison: dict, path: Path) -> None:
    columns = [
        "model_id",
        "model_label",
        "documents",
        "json_valid_rate",
        "field_accuracy",
        "critical_field_accuracy",
        "decision_match_rate",
        "avg_validation_score",
        "avg_extraction_latency_ms",
        "avg_pipeline_cost_usd",
        "total_pipeline_cost_usd",
        "errors",
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for row in comparison["models"]:
            writer.writerow({c: row.get(c) for c in columns})


def render_markdown(comparison: dict) -> str:
    header = (
        "| Model | JSON valid | Field accuracy | Critical fields | Decision match "
        "| Validation | Latency (ms) | Cost / claim (USD) |\n"
        "|---|---|---|---|---|---|---|---|\n"
    )
    rows = []
    for model in comparison["models"]:
        rows.append(
            "| {label} (`{mid}`) | {json:.0%} | {acc:.0%} | {crit:.0%} | {dec:.0%} "
            "| {val:.2f} | {lat:.0f} | {cost:.5f} |".format(
                label=model["model_label"],
                mid=model["model_id"],
                json=model["json_valid_rate"],
                acc=model["field_accuracy"],
                crit=model["critical_field_accuracy"],
                dec=model["decision_match_rate"],
                val=model["avg_validation_score"],
                lat=model["avg_extraction_latency_ms"],
                cost=model["avg_pipeline_cost_usd"],
            )
        )
    footnote = (
        f"\n**{comparison['note']}**\n\n"
        f"Generated {comparison['generated_at']} | mode: `{comparison['mode']}` | "
        f"documents: {', '.join(comparison['documents'])}\n"
    )
    detail = ["\n### Per-document results\n"]
    for model in comparison["models"]:
        detail.append(f"\n**{model['model_label']}**\n")
        detail.append("| Document | Fields correct | JSON | Validation | Decision |")
        detail.append("|---|---|---|---|---|")
        for row in model["rows"]:
            if "error" in row:
                detail.append(
                    f"| {Path(row['document']).name} | - | - | - | error: {row['error'][:60]} |"
                )
                continue
            correct = sum(row["fields"].values())
            detail.append(
                f"| {Path(row['document']).name} | {correct}/7 | "
                f"{'yes' if row['json_parse_ok'] else 'no'} | "
                f"{row['validation_score']:.2f} | {row['decision']} |"
            )
    return header + "\n".join(rows) + "\n" + footnote + "\n".join(detail)


def render_html(comparison: dict) -> str:
    def pct(value: float) -> str:
        return f"{value * 100:.0f}%"

    rows = []
    for model in comparison["models"]:
        rows.append(
            f"""
            <tr>
              <td><strong>{html.escape(model['model_label'])}</strong><br>
                  <code>{html.escape(model['model_id'])}</code></td>
              <td>{pct(model['json_valid_rate'])}</td>
              <td>{pct(model['field_accuracy'])}</td>
              <td>{pct(model['critical_field_accuracy'])}</td>
              <td>{pct(model['decision_match_rate'])}</td>
              <td>{model['avg_validation_score']:.2f}</td>
              <td>{model['avg_extraction_latency_ms']:.0f}</td>
              <td>${model['avg_pipeline_cost_usd']:.5f}</td>
            </tr>"""
        )

    detail_rows = []
    for model in comparison["models"]:
        for row in model["rows"]:
            if "error" in row:
                detail_rows.append(
                    f"<tr><td>{html.escape(model['model_label'])}</td>"
                    f"<td>{html.escape(Path(row['document']).name)}</td>"
                    f"<td colspan='5' class='bad'>Error: {html.escape(row['error'])}</td></tr>"
                )
                continue
            cells = "".join(
                f"<td class='{'ok' if ok else 'bad'}'>{'✓' if ok else '✗'}</td>"
                for ok in row["fields"].values()
            )
            detail_rows.append(
                f"<tr><td>{html.escape(model['model_label'])}</td>"
                f"<td>{html.escape(Path(row['document']).name)}</td>{cells}"
                f"<td>{row['validation_score']:.2f}</td></tr>"
            )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Claim automation - model evaluation</title>
<style>
  :root {{ color-scheme: light; }}
  body {{ font-family: ui-sans-serif, system-ui, Segoe UI, Arial, sans-serif;
         margin: 0; padding: 40px; background: #f5f7fb; color: #16202c; }}
  .wrap {{ max-width: 1080px; margin: 0 auto; }}
  h1 {{ font-size: 26px; margin: 0 0 4px; }}
  .sub {{ color: #5a6b80; margin-bottom: 24px; }}
  .banner {{ background: #fff4e5; border: 1px solid #f0c07a; color: #7a4b00;
             padding: 12px 16px; border-radius: 10px; margin-bottom: 24px;
             font-size: 14px; }}
  table {{ width: 100%; border-collapse: collapse; background: #fff;
           border-radius: 12px; overflow: hidden; box-shadow: 0 1px 2px rgba(16,24,40,.06); }}
  th, td {{ padding: 11px 12px; text-align: left; border-bottom: 1px solid #e8edf5;
            font-size: 13px; vertical-align: top; }}
  th {{ background: #eef2f8; font-size: 12px; text-transform: uppercase;
        letter-spacing: .04em; color: #4a5b70; }}
  tr:last-child td {{ border-bottom: none; }}
  code {{ font-size: 11px; color: #5a6b80; }}
  .ok {{ color: #0a7a3d; text-align: center; }}
  .bad {{ color: #b42318; text-align: center; }}
  .section {{ margin-top: 36px; }}
  .foot {{ margin-top: 28px; font-size: 12px; color: #6b7c91; }}
  h2 {{ font-size: 18px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Claim document automation - model evaluation</h1>
  <div class="sub">Generated {html.escape(comparison['generated_at'])} ·
      mode <strong>{html.escape(comparison['mode'])}</strong> ·
      {len(comparison['documents'])} sample claim(s)</div>
  <div class="banner">{html.escape(comparison['note'])}</div>

  <table>
    <thead><tr>
      <th>Model</th><th>JSON valid</th><th>Field accuracy</th>
      <th>Critical fields</th><th>Decision match</th><th>Validation</th>
      <th>Latency (ms)</th><th>Cost / claim</th>
    </tr></thead>
    <tbody>{''.join(rows)}</tbody>
  </table>

  <div class="section">
    <h2>Per-document field checks</h2>
    <table>
      <thead><tr>
        <th>Model</th><th>Document</th>
        {' '.join(f'<th>{html.escape(label)}</th>' for label in FIELD_LABELS.values())}
        <th>Validation</th>
      </tr></thead>
      <tbody>{''.join(detail_rows)}</tbody>
    </table>
  </div>

  <div class="foot">
    Field accuracy is exact match after normalisation (dates parsed, amounts
    compared numerically, description checked by keyword coverage). Cost per
    claim covers the full four-call pipeline at list prices. In offline mode
    latency is simulated by the mock profiles and accuracy reflects synthetic
    quirks - treat the table as a harness demonstration only.
  </div>
</div>
</body>
</html>
"""
