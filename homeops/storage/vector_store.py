"""Persistent local SQLite vector store for appliance manuals + Vertex AI Search adapter."""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from pathlib import Path
from typing import Protocol

from homeops.config import HomeOpsSettings, get_settings
from homeops.schemas import ManualSnippet

VECTOR_DIM = 256
TOKEN_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

_DOMAIN_SYNONYMS: dict[str, tuple[str, ...]] = {
    "furnace": ("hvac", "heater", "burner", "blower", "airflow"),
    "filter": ("merv", "airflow", "clogged", "pleated", "screen"),
    "drain": ("puddle", "standing", "water", "pump", "clogged", "evacuate"),
    "leak": ("drip", "pooling", "water", "valve", "shutoff"),
    "rumbling": ("popping", "noise", "sediment", "flush", "mineral"),
    "lukewarm": ("cold", "temperature", "heating", "thermostat", "anode"),
    "wifi": ("wireless", "network", "offline", "disconnected", "router"),
    "voltage": ("power", "breaker", "c-wire", "24v", "electrical"),
    "gas": ("rotten", "sulfur", "odor", "evacuate", "manifold"),
}


def _expand_tokens(tokens: list[str]) -> list[str]:
    expanded = list(tokens)
    for tok in tokens:
        if tok in _DOMAIN_SYNONYMS:
            expanded.extend(_DOMAIN_SYNONYMS[tok])
    return expanded


def _try_gemini_embedding(text: str, settings: HomeOpsSettings) -> list[float] | None:
    """Optional dense embedding via google-genai when ENABLE_GEMINI_EMBEDDINGS=true."""
    if not settings.enable_gemini_embeddings:
        return None
    try:  # pragma: no cover - requires live Gemini/Vertex credentials
        from google import genai

        client = genai.Client()
        resp = client.models.embed_content(
            model=settings.gemini_embedding_model,
            contents=text,
        )
        if resp.embeddings and resp.embeddings[0].values:
            return list(resp.embeddings[0].values)
    except Exception:
        return None
    return None


class ManualVectorStore(Protocol):
    """Adapter interface supporting both local SQLite vectors and Vertex AI Search."""

    def index_manuals(self, manuals_dir: Path) -> int: ...

    def search(
        self,
        query: str,
        *,
        appliance_category: str | None = None,
        top_k: int = 3,
    ) -> list[ManualSnippet]: ...

    def count(self) -> int: ...


def _infer_category(filename: str) -> str:
    lower = filename.lower()
    if "hvac" in lower or "furnace" in lower:
        return "hvac"
    if "dishwasher" in lower:
        return "dishwasher"
    if "water_heater" in lower or "heater" in lower:
        return "water_heater"
    if "thermostat" in lower:
        return "thermostat"
    return "general"


def _embed_text(
    text: str,
    dim: int = VECTOR_DIM,
    *,
    settings: HomeOpsSettings | None = None,
) -> list[float]:
    """Generate dense Gemini embeddings when enabled, else deterministic synonym-aware L2 vectors."""
    cfg = settings or get_settings()
    dense = _try_gemini_embedding(text, cfg)
    if dense is not None:
        return dense

    raw_tokens = TOKEN_RE.findall(text.lower())
    tokens = _expand_tokens(raw_tokens)
    vec = [0.0] * dim
    if not tokens:
        return vec

    features: list[tuple[str, float]] = [(tok, 1.0) for tok in tokens]
    for idx in range(len(raw_tokens) - 1):
        features.append((f"{raw_tokens[idx]}_{raw_tokens[idx + 1]}", 1.35))

    for feat, weight in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        bucket = int.from_bytes(digest[:4], "little") % dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[bucket] += sign * weight

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0.0:
        vec = [v / norm for v in vec]
    return vec


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    score = sum(x * y for x, y in zip(a, b, strict=False))
    return max(0.0, min(1.0, score))


def _chunk_markdown(path: Path) -> list[tuple[str, str, str]]:
    """Split a Markdown manual by H2/H3 section headings into coherent chunks."""
    text = path.read_text(encoding="utf-8")
    sections: list[tuple[str, str, str]] = []
    current_title = path.stem.replace("_", " ").title()
    buffer: list[str] = []

    for line in text.splitlines():
        if line.startswith("## ") or line.startswith("### "):
            if buffer:
                body = "\n".join(buffer).strip()
                if body:
                    sections.append((path.name, current_title, body))
                buffer = []
            current_title = line.lstrip("#").strip()
        else:
            buffer.append(line)

    if buffer:
        body = "\n".join(buffer).strip()
        if body:
            sections.append((path.name, current_title, body))
    return sections


class LocalSqliteVectorStore:
    """Persistent SQLite-backed vector index stored under data/vector_store/."""

    def __init__(self, store_path: Path) -> None:
        self.store_path = store_path
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.store_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS manual_chunks (
                    chunk_id TEXT PRIMARY KEY,
                    source_file TEXT NOT NULL,
                    appliance_category TEXT NOT NULL,
                    section_title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    embedding_json TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def count(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM manual_chunks").fetchone()
            return int(row["cnt"]) if row else 0

    def index_manuals(self, manuals_dir: Path) -> int:
        """Parse and persistently upsert all Markdown manuals from manuals_dir."""
        md_files = sorted(manuals_dir.glob("*.md"))
        indexed = 0
        with self._connect() as conn:
            conn.execute("DELETE FROM manual_chunks")
            for md_file in md_files:
                category = _infer_category(md_file.name)
                for idx, (source_file, title, content) in enumerate(_chunk_markdown(md_file)):
                    chunk_id = f"{md_file.stem}-sec-{idx:02d}"
                    embedding = _embed_text(f"{category} {title} {content}")
                    conn.execute(
                        """
                        INSERT INTO manual_chunks (
                            chunk_id, source_file, appliance_category, section_title, content, embedding_json
                        )
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            chunk_id,
                            source_file,
                            category,
                            title,
                            content,
                            json.dumps(embedding),
                        ),
                    )
                    indexed += 1
            conn.commit()
        return indexed

    def search(
        self,
        query: str,
        *,
        appliance_category: str | None = None,
        top_k: int = 3,
    ) -> list[ManualSnippet]:
        q_vec = _embed_text(query)
        q_tokens = set(_expand_tokens(TOKEN_RE.findall(query.lower())))

        with self._connect() as conn:
            if appliance_category:
                rows = conn.execute(
                    "SELECT * FROM manual_chunks WHERE appliance_category = ?",
                    (appliance_category,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM manual_chunks").fetchall()

        scored: list[tuple[float, sqlite3.Row]] = []
        for row in rows:
            vec = json.loads(row["embedding_json"])
            cos = _cosine_similarity(q_vec, vec)
            doc_tokens = set(
                _expand_tokens(TOKEN_RE.findall(f"{row['section_title']} {row['content']}".lower()))
            )
            overlap = len(q_tokens & doc_tokens) / max(len(q_tokens), 1)
            combined = round(min(1.0, (0.65 * cos) + (0.35 * overlap)), 4)
            if (overlap > 0.0 and combined >= 0.12) or cos >= 0.28:
                scored.append((combined, row))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [
            ManualSnippet(
                chunk_id=row["chunk_id"],
                source_file=row["source_file"],
                appliance_category=row["appliance_category"],
                section_title=row["section_title"],
                excerpt=row["content"][:500],
                relevance_score=score,
            )
            for score, row in scored[:top_k]
        ]


class VertexAiSearchAdapter:
    """Production adapter seam targeting Google Cloud Vertex AI Search (Discovery Engine)."""

    def __init__(self, project_id: str, datastore_id: str, location: str = "global") -> None:
        self._project_id = project_id
        self._datastore_id = datastore_id
        self._location = location

    def index_manuals(self, manuals_dir: Path) -> int:
        del manuals_dir
        return 0

    def count(self) -> int:
        return 0

    def search(
        self,
        query: str,
        *,
        appliance_category: str | None = None,
        top_k: int = 3,
    ) -> list[ManualSnippet]:  # pragma: no cover - requires live GCP Discovery Engine
        from google.cloud import discoveryengine_v1 as discoveryengine  # type: ignore[import-untyped]

        client = discoveryengine.SearchServiceClient()
        serving_config = (
            f"projects/{self._project_id}/locations/{self._location}/collections/default_collection"
            f"/dataStores/{self._datastore_id}/servingConfigs/default_search"
        )
        scoped_query = f"{appliance_category} {query}".strip() if appliance_category else query
        response = client.search(
            request=discoveryengine.SearchRequest(
                serving_config=serving_config,
                query=scoped_query,
                page_size=top_k,
            )
        )
        snippets: list[ManualSnippet] = []
        for idx, result in enumerate(response.results):
            derived = dict(result.document.derived_struct_data)
            snippets.append(
                ManualSnippet(
                    chunk_id=result.document.id or f"vais-{idx}",
                    source_file=str(derived.get("link", "vertex_ai_search")),
                    appliance_category=appliance_category or "general",
                    section_title=str(derived.get("title", "Manual Match")),
                    excerpt=str(derived.get("snippets", ""))[:500],
                    relevance_score=0.9,
                )
            )
        return snippets


def build_vector_store(settings: HomeOpsSettings | None = None) -> ManualVectorStore:
    """Instantiate the configured vector store backend."""
    cfg = settings or get_settings()
    if cfg.vector_store_backend == "vertex_ai_search" and cfg.vertex_ai_search_datastore_id:
        return VertexAiSearchAdapter(
            project_id=cfg.google_cloud_project,
            datastore_id=cfg.vertex_ai_search_datastore_id,
        )
    return LocalSqliteVectorStore(cfg.resolve_path(cfg.vector_store_path))
