"""Flask front end for the claim automation POC.

Routes
    GET  /                 upload form + sample claims + recent results
    POST /process          upload or pick a claim, run the pipeline
    POST /feedback         capture adjuster feedback (JSONL)
    GET  /results          stored result artefacts
    GET  /results/<name>   download a result JSON
    GET  /health           liveness probe
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)

from .config import Settings, load_settings
from .models import MODEL_CATALOGUE
from .processor import build_processor
from .storage import StoreError

ALLOWED_EXTENSIONS = {".txt", ".md", ".pdf", ".docx"}
GENERATIVE_MODELS = [
    spec for spec in MODEL_CATALOGUE.values() if "embedding" not in spec.roles
]


def _fmt_amount(value) -> str:
    if isinstance(value, dict):
        number = value.get("value")
        currency = value.get("currency") or ""
        if isinstance(number, (int, float)):
            return f"{currency} {number:,.2f}".strip()
        return "-"
    return "-" if value in (None, "") else str(value)


def _safe_result_name(key: str) -> str:
    return key.replace("/", "__").replace("\\", "__") + ".json"


def create_app(settings: Settings | None = None) -> Flask:
    settings = settings or load_settings()
    processor = build_processor(settings)

    app = Flask(__name__, template_folder="templates")
    app.config.update(
        SECRET_KEY=os.getenv("FLASK_SECRET_KEY", "poc-only-not-for-production"),
        MAX_CONTENT_LENGTH=10 * 1024 * 1024,
        MODE=processor.mode,
        SETTINGS=settings,
        PROCESSOR=processor,
    )

    @app.context_processor
    def inject_globals():
        return {
            "mode": processor.mode,
            "simulated": bool(getattr(processor.invoker, "simulated", False)),
            "bucket": settings.bucket,
            "role_models": {
                role: settings.model_for(role)
                for role in ("understanding", "extraction", "summary")
            },
        }

    def list_claims() -> list[dict]:
        try:
            items = processor.store.list(settings.claims_prefix)
        except StoreError:
            return []
        return [
            i
            for i in items
            if Path(i["key"]).suffix.lower() in ALLOWED_EXTENSIONS
        ]

    def recent_results(limit: int = 8) -> list[dict]:
        results_dir = Path(settings.results_dir)
        if not results_dir.is_dir():
            return []
        files = sorted(
            (p for p in results_dir.glob("*.json") if not p.name.startswith("model_")),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        rows = []
        for path in files[:limit]:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            rows.append(
                {
                    "name": path.name,
                    "claim": data.get("document", {}).get("key", path.stem),
                    "decision": data.get("decision", {}).get("status", "unknown"),
                    "created_at": data.get("created_at", ""),
                    "mode": data.get("mode", ""),
                }
            )
        return rows

    @app.get("/")
    def index():
        return render_template(
            "index.html",
            claims=list_claims(),
            models=GENERATIVE_MODELS,
            results=recent_results(),
            kb_stats=processor.kb.stats(),
        )

    @app.post("/process")
    def process_claim():
        model_override = (request.form.get("model") or "").strip()
        doc_key = (request.form.get("document_key") or "").strip()
        upload = request.files.get("document")

        try:
            if upload and upload.filename:
                suffix = Path(upload.filename).suffix.lower()
                if suffix not in ALLOWED_EXTENSIONS:
                    raise ValueError(
                        f"Unsupported file type '{suffix}'. Allowed: "
                        + ", ".join(sorted(ALLOWED_EXTENSIONS))
                    )
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                safe_name = Path(upload.filename).name.replace(" ", "_")
                doc_key = f"{settings.uploads_prefix}{stamp}_{safe_name}"
                content_type = "application/pdf" if suffix == ".pdf" else "text/plain"
                processor.store.put_bytes(
                    doc_key,
                    upload.read(),
                    content_type=content_type,
                    metadata={"source": "web-upload"},
                )
            if not doc_key:
                raise ValueError("Choose a sample claim or upload a document.")

            overrides = {"extraction": model_override} if model_override else None
            result = processor.process(doc_key, model_overrides=overrides)
        except (ValueError, StoreError, RuntimeError) as exc:
            flash(str(exc), "error")
            return redirect(url_for("index"))

        fields = [
            ("Claim reference", result["extraction"]["data"].get("claim_reference") or "-"),
            ("Claimant", result["extraction"]["data"].get("claimant_name") or "-"),
            ("Policy number", result["extraction"]["data"].get("policy_number") or "-"),
            ("Policy type", result["extraction"]["data"].get("policy_type") or "-"),
            ("Incident date", result["extraction"]["data"].get("incident_date") or "-"),
            ("Claim amount", _fmt_amount(result["extraction"]["data"].get("claim_amount"))),
        ]
        issues = []
        for stage, block in (
            ("extraction", result.get("extraction", {}).get("validation")),
            ("coverage", result.get("coverage", {}).get("validation")),
            ("summary", result.get("summary", {}).get("validation")),
        ):
            for issue in (block or {}).get("issues", []):
                issues.append({"stage": stage, **issue})

        return render_template(
            "result.html",
            result=result,
            fields=fields,
            issues=issues,
            result_name=_safe_result_name(doc_key),
            models=GENERATIVE_MODELS,
            selected_model=model_override,
        )

    @app.post("/feedback")
    def feedback():
        payload = {
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "audit_id": request.form.get("audit_id", ""),
            "document_key": request.form.get("document_key", ""),
            "rating": request.form.get("rating", ""),
            "comment": request.form.get("comment", "").strip(),
            "corrected_summary": request.form.get("corrected_summary", "").strip(),
        }
        if payload["rating"] not in {"up", "down"}:
            flash("Please choose helpful or not helpful.", "error")
            return redirect(url_for("index"))
        path = Path(settings.local_root) / "feedback.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
        return render_template("thanks.html")

    @app.get("/results")
    def results():
        return render_template("results.html", results=recent_results(limit=100))

    @app.get("/results/<path:name>")
    def download_result(name: str):
        if "/" in name or "\\" in name or ".." in name:
            abort(404)
        return send_from_directory(
            Path(settings.results_dir).resolve(), name, mimetype="application/json"
        )

    @app.get("/health")
    def health():
        return {
            "status": "ok",
            "mode": processor.mode,
            "simulated": bool(getattr(processor.invoker, "simulated", False)),
            "kb": processor.kb.stats(),
        }

    return app


if __name__ == "__main__":
    create_app().run(debug=True)
