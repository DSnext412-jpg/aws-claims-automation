"""Policy knowledge base and retrieval (the RAG component).

Chunking is heading-aware: every policy clause becomes one retrievable unit
with a stable ``clause_id`` and source anchor. Retrieval defaults to BM25, which
is deterministic, free and runs offline. An embedding backend (Titan Text
Embeddings v2) can be plugged in for semantic search without changing callers.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

HEADING_RE = re.compile(r"^(#{2,4})\s+(.+?)\s*$")
CLAUSE_RE = re.compile(r"^([A-Z]{2,4}-\d+(?:\.\d+)?)\s*[-–—:]?\s*(.+)$")
WORD_RE = re.compile(r"[a-z0-9]+")

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have",
    "if", "in", "is", "it", "its", "may", "must", "not", "of", "on", "or", "our",
    "that", "the", "their", "this", "to", "under", "was", "were", "which", "will",
    "with", "any", "all", "per", "we", "you", "your",
}


def tokenize(text: str) -> list[str]:
    return [t for t in WORD_RE.findall(text.casefold()) if t not in STOPWORDS and len(t) > 1]


@dataclass
class PolicyChunk:
    chunk_id: str
    source: str
    heading: str
    clause_id: str | None
    title: str
    text: str
    tokens: list[str] = field(default_factory=list, repr=False)
    vector: list[float] | None = field(default=None, repr=False)

    def to_dict(self, score: float | None = None) -> dict:
        data = {
            "chunk_id": self.chunk_id,
            "clause_id": self.clause_id,
            "title": self.title,
            "source": self.source,
            "heading": self.heading,
            "text": self.text,
            "preview": self.text[:240].rstrip() + ("..." if len(self.text) > 240 else ""),
        }
        if score is not None:
            data["score"] = round(score, 3)
        return data


@dataclass
class RetrievalResult:
    chunk: PolicyChunk
    score: float

    def to_citation(self) -> dict:
        return {
            "chunk_id": self.chunk.chunk_id,
            "clause_id": self.chunk.clause_id,
            "title": self.chunk.title,
            "source": self.chunk.source,
            "heading": self.chunk.heading,
            "score": round(self.score, 3),
            "preview": self.chunk.text[:200].rstrip() + "...",
        }


class PolicyKnowledgeBase:
    """Loads markdown policies, chunks by heading and retrieves clauses."""

    def __init__(self, policies_dir: str | Path, embedder=None):
        self.policies_dir = Path(policies_dir)
        self.chunks: list[PolicyChunk] = []
        self.embedder = embedder
        self._df: dict[str, int] = {}
        self._avg_len: float = 0.0
        self._loaded = False
        self.load()

    def load(self) -> None:
        self.chunks = []
        if not self.policies_dir.is_dir():
            self._loaded = True
            return
        for path in sorted(self.policies_dir.glob("*.md")):
            self._chunks_from_markdown(path)
        for chunk in self.chunks:
            chunk.tokens = tokenize(f"{chunk.heading} {chunk.title} {chunk.text}")
        self._build_index()
        if self.embedder is not None and self.chunks:
            vectors = self.embedder([c.text for c in self.chunks])
            for chunk, vector in zip(self.chunks, vectors):
                chunk.vector = vector
        self._loaded = True

    def _chunks_from_markdown(self, path: Path) -> None:
        lines = path.read_text(encoding="utf-8").splitlines()
        current_heading: str | None = None
        current_level = 0
        buffer: list[str] = []
        title = path.stem.replace("_", " ").title()
        counter = 0

        def flush() -> None:
            nonlocal counter
            if current_heading is None:
                return
            body = "\n".join(buffer).strip()
            if not body:
                return
            counter += 1
            match = CLAUSE_RE.match(current_heading)
            clause_id = match.group(1) if match else None
            clause_title = (match.group(2) if match else current_heading).strip()
            anchor = re.sub(r"[^a-z0-9]+", "-", current_heading.casefold()).strip("-")
            self.chunks.append(
                PolicyChunk(
                    chunk_id=f"{path.stem}#{anchor or counter}",
                    source=f"{self.policies_dir.name}/{path.name}",
                    heading=current_heading,
                    clause_id=clause_id,
                    title=clause_title,
                    text=body,
                )
            )

        for line in lines:
            heading_match = HEADING_RE.match(line)
            if heading_match:
                flush()
                current_level = len(heading_match.group(1))
                current_heading = heading_match.group(2).strip()
                buffer = []
                continue
            if current_heading is not None:
                buffer.append(line)
        flush()

        if not any(c.source.endswith(path.name) for c in self.chunks):
            preamble = "\n".join(
                l for l in lines if not HEADING_RE.match(l)
            ).strip()
            if len(preamble) > 40:
                self.chunks.append(
                    PolicyChunk(
                        chunk_id=f"{path.stem}#preamble",
                        source=f"{self.policies_dir.name}/{path.name}",
                        heading=title,
                        clause_id=None,
                        title=title,
                        text=preamble,
                    )
                )

    def _build_index(self) -> None:
        self._df = {}
        for chunk in self.chunks:
            for term in set(chunk.tokens):
                self._df[term] = self._df.get(term, 0) + 1
        self._avg_len = (
            sum(len(c.tokens) for c in self.chunks) / len(self.chunks)
            if self.chunks
            else 0.0
        )

    def _bm25(self, query_tokens: list[str], chunk: PolicyChunk, k1: float = 1.5, b: float = 0.75) -> float:
        if not chunk.tokens or not self._avg_len:
            return 0.0
        counts: dict[str, int] = {}
        for token in chunk.tokens:
            counts[token] = counts.get(token, 0) + 1
        score = 0.0
        total = len(self.chunks)
        for term in set(query_tokens):
            tf = counts.get(term, 0)
            if not tf:
                continue
            df = self._df.get(term, 0)
            idf = math.log(1 + (total - df + 0.5) / (df + 0.5))
            denom = tf + k1 * (1 - b + b * len(chunk.tokens) / self._avg_len)
            score += idf * (tf * (k1 + 1)) / denom
        return score

    def _cosine(self, a: list[float], b: list[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b))
        na = math.sqrt(sum(x * x for x in a))
        nb = math.sqrt(sum(y * y for y in b))
        return dot / (na * nb) if na and nb else 0.0

    def search(
        self,
        query: str,
        top_k: int = 4,
        min_score: float = 0.0,
        sources: tuple[str, ...] | None = None,
    ) -> list[RetrievalResult]:
        """Retrieve the best clauses, optionally restricted to product files.

        ``sources`` is a tuple of filename suffixes (for example
        ``("auto_policy.md",)``) used as a cheap metadata filter so an auto
        claim never cites the travel policy.
        """

        query_tokens = tokenize(query)
        if not query_tokens or not self.chunks:
            return []

        scored: list[RetrievalResult] = []
        query_vector = None
        if self.embedder is not None and any(c.vector for c in self.chunks):
            query_vector = self.embedder([query])[0]

        for chunk in self.chunks:
            if sources and not chunk.source.endswith(sources):
                continue
            if query_vector is not None and chunk.vector:
                score = self._cosine(query_vector, chunk.vector) * 10.0
            else:
                score = self._bm25(query_tokens, chunk)
            if score > min_score:
                scored.append(RetrievalResult(chunk=chunk, score=score))

        scored.sort(key=lambda r: r.score, reverse=True)
        return scored[:top_k]

    @staticmethod
    def format_context(results: list[RetrievalResult], max_chars: int = 6000) -> str:
        parts: list[str] = []
        used = 0
        for index, result in enumerate(results, start=1):
            chunk = result.chunk
            header = f"[{index}] {chunk.clause_id or 'POLICY'} — {chunk.title}"
            header += f" (source: {chunk.source}, score {result.score:.2f})"
            block = f"{header}\n{chunk.text.strip()}"
            if used + len(block) > max_chars:
                break
            parts.append(block)
            used += len(block)
        return "\n\n".join(parts) if parts else "(no policy extracts retrieved)"

    def stats(self) -> dict:
        return {
            "documents": len({c.source for c in self.chunks}),
            "chunks": len(self.chunks),
            "clauses": len({c.clause_id for c in self.chunks if c.clause_id}),
            "retrieval": "embedding" if self.embedder else "bm25",
        }
