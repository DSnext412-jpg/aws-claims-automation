"""Versioned prompt template manager.

Templates live as JSON files so they can be reviewed, diffed and versioned like
code, while non-engineers can edit wording safely. Rendering uses
``string.Template`` (``$var``) rather than ``str.format`` so literal JSON braces
inside prompts do not have to be escaped.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from string import Template


class PromptError(ValueError):
    """Raised for unknown templates or missing/extra variables."""


@dataclass
class PromptTemplate:
    name: str
    version: str
    task: str
    template: str
    system: str = ""
    description: str = ""
    owner: str = "claims-automation"
    required_vars: list[str] = field(default_factory=list)
    optional_vars: list[str] = field(default_factory=list)
    model_role: str = "extraction"
    temperature: float = 0.0
    max_tokens: int = 1200
    output_format: str = "text"
    examples: list[dict] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict) -> "PromptTemplate":
        known = {f for f in cls.__dataclass_fields__}
        unknown = set(data) - known
        if unknown:
            raise PromptError(f"Unknown template keys: {sorted(unknown)}")
        return cls(**data)

    def to_dict(self) -> dict:
        return {f: getattr(self, f) for f in self.__dataclass_fields__}


class PromptTemplateManager:
    """Loads templates from disk and renders them with strict validation."""

    def __init__(self, template_dir: str | Path):
        self.template_dir = Path(template_dir)
        self._templates: dict[str, PromptTemplate] = {}
        self.reload()

    def reload(self) -> None:
        self._templates.clear()
        if not self.template_dir.is_dir():
            return
        for path in sorted(self.template_dir.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            template = PromptTemplate.from_dict(data)
            if template.name != path.stem:
                raise PromptError(
                    f"Template name '{template.name}' must match file '{path.name}'"
                )
            self._templates[template.name] = template

    @property
    def names(self) -> list[str]:
        return sorted(self._templates)

    def get(self, name: str) -> PromptTemplate:
        try:
            return self._templates[name]
        except KeyError as exc:
            raise PromptError(
                f"Template '{name}' not found. Available: {self.names}"
            ) from exc

    def register(self, template: PromptTemplate, persist: bool = False) -> None:
        self._templates[template.name] = template
        if persist:
            self.template_dir.mkdir(parents=True, exist_ok=True)
            path = self.template_dir / f"{template.name}.json"
            path.write_text(
                json.dumps(template.to_dict(), indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

    @staticmethod
    def _placeholders(text: str) -> set[str]:
        names: set[str] = set()
        for match in Template.pattern.finditer(text):
            if match.group("named") or match.group("braced"):
                names.add(match.group("named") or match.group("braced"))
        return names

    def render(self, template_name: str, **variables) -> str:
        template = self.get(template_name)
        required = set(template.required_vars)
        declared = required | set(template.optional_vars)
        missing = required - set(variables)
        if missing:
            raise PromptError(
                f"Missing variables for '{template_name}': {sorted(missing)}"
            )
        unexpected = set(variables) - declared
        if unexpected:
            raise PromptError(
                f"Unexpected variables for '{template_name}': {sorted(unexpected)}"
            )
        used = self._placeholders(template.template)
        undeclared = used - declared
        if undeclared:
            raise PromptError(
                f"Template '{template_name}' uses undeclared placeholders: {sorted(undeclared)}"
            )
        values = {k: "" for k in template.optional_vars}
        values.update({k: str(v) for k, v in variables.items()})
        return Template(template.template).substitute(values)

    def render_with_metadata(self, template_name: str, **variables) -> dict:
        prompt = self.render(template_name, **variables)
        template = self.get(template_name)
        return {
            "name": template_name,
            "version": template.version,
            "prompt": prompt,
            "system": template.system,
            "temperature": template.temperature,
            "max_tokens": template.max_tokens,
            "prompt_hash": prompt_hash(prompt),
        }

    def catalogue(self) -> list[dict]:
        return [
            {
                "name": t.name,
                "version": t.version,
                "task": t.task,
                "description": t.description,
                "owner": t.owner,
                "required_vars": t.required_vars,
                "model_role": t.model_role,
                "temperature": t.temperature,
                "max_tokens": t.max_tokens,
                "output_format": t.output_format,
            }
            for t in sorted(self._templates.values(), key=lambda x: x.name)
        ]


def prompt_hash(prompt: str) -> str:
    """Short stable hash so every stored result is reproducible/auditable."""

    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16]
