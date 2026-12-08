"""RAG memory over past metric snapshots and scaling decisions.

Mirrors the two-store retrieval pattern from the reference project this
was modeled on (pgvector tables for snapshots + events), but local and
dependency-light:

  - fastembed (ONNX, CPU-only) instead of a paid embeddings API — no
    extra key needed, and no torch dependency pulled into the image
    just to run inference on short text strings.
  - Chroma's embedded/persistent client instead of a Postgres+pgvector
    server — one less service to run for a project this size.

Both stores are scoped per-container (`where={"container": ...}`) so one
container's history never pollutes another's retrieval, and each is
pruned to `settings.memory_retention` rows so the store doesn't grow
unbounded.
"""

import logging
import time
import uuid

import chromadb
from fastembed import TextEmbedding

from app.config import settings
from app.models import Action, ContainerStats, ScalingDecision

log = logging.getLogger("scaly.memory")

_embedder = TextEmbedding(model_name=settings.embedding_model)
_client = chromadb.PersistentClient(path=settings.chroma_persist_dir)
_snapshots = _client.get_or_create_collection("snapshots")
_decisions = _client.get_or_create_collection("decisions")


def _embed(text: str) -> list[float]:
    return next(_embedder.embed([text])).tolist()


def _snapshot_text(stats: ContainerStats) -> str:
    return (
        f"container {stats.container_name} status {stats.status} "
        f"cpu {stats.cpu_percent:.1f}% memory {stats.memory_percent:.1f}%"
    )


def _decision_text(stats: ContainerStats, decision: ScalingDecision) -> str:
    return (
        f"container {stats.container_name} cpu {stats.cpu_percent:.1f}% "
        f"memory {stats.memory_percent:.1f}% -> action {decision.action.value} "
        f"severity {decision.severity.value} reason: {decision.reason}"
    )


def _ago(timestamp: float) -> str:
    seconds = max(0, time.time() - timestamp)
    if seconds < 90:
        return f"{int(seconds)}s ago"
    return f"{int(seconds // 60)}m ago"


# ── Write ────────────────────────────────────────────────────────


def save_snapshot(stats: ContainerStats) -> None:
    try:
        text = _snapshot_text(stats)
        _snapshots.add(
            ids=[str(uuid.uuid4())],
            embeddings=[_embed(text)],
            documents=[text],
            metadatas=[
                {
                    "container": stats.container_name,
                    "cpu_percent": stats.cpu_percent,
                    "memory_percent": stats.memory_percent,
                    "status": stats.status,
                    "timestamp": stats.timestamp,
                }
            ],
        )
        _prune(_snapshots, stats.container_name)
    except Exception:
        log.exception("Failed to save snapshot to memory")


def save_decision(stats: ContainerStats, decision: ScalingDecision, acted: bool = True) -> None:
    """`acted` is False when a non-NONE decision was blocked (cooldown, or
    already at the min/max replica limit) and never actually ran. Those
    get marked NOT_EXECUTED instead of PENDING so evaluation_service never
    scores them as SUCCESS/BACKFIRED — a decision that changed nothing
    can't honestly be judged by what the metrics did afterward.
    """
    try:
        text = _decision_text(stats, decision)
        outcome = "PENDING" if (decision.action == Action.NONE or acted) else "NOT_EXECUTED"
        _decisions.add(
            ids=[str(uuid.uuid4())],
            embeddings=[_embed(text)],
            documents=[text],
            metadatas=[
                {
                    "container": stats.container_name,
                    "action": decision.action.value,
                    "severity": decision.severity.value,
                    "source": decision.source,
                    "cpu_percent": stats.cpu_percent,
                    "memory_percent": stats.memory_percent,
                    "timestamp": stats.timestamp,
                    # Filled in later by evaluation_service once enough
                    # time has passed to judge whether this decision helped
                    # (unless already finalized as NOT_EXECUTED above).
                    "outcome": outcome,
                }
            ],
        )
        _prune(_decisions, stats.container_name)
    except Exception:
        log.exception("Failed to save decision to memory")


def _prune(collection, container: str) -> None:
    rows = collection.get(where={"container": container}, include=["metadatas"])
    ids, metas = rows["ids"], rows["metadatas"]
    if len(ids) <= settings.memory_retention:
        return
    order = sorted(range(len(ids)), key=lambda i: metas[i]["timestamp"])
    excess = len(ids) - settings.memory_retention
    stale_ids = [ids[i] for i in order[:excess]]
    collection.delete(ids=stale_ids)


# ── Read ─────────────────────────────────────────────────────────


def get_similar_context(stats: ContainerStats, top_k: int | None = None) -> str | None:
    """Returns a formatted block of the most similar past snapshots and
    decisions for this container, or None if there's no history yet
    (first run, or after a retention wipe).
    """
    k = top_k or settings.memory_top_k
    query_vec = _embed(_snapshot_text(stats))
    where = {"container": stats.container_name}

    snap_lines = _query_lines(_snapshots, query_vec, where, k)
    event_lines = _query_lines(_decisions, query_vec, where, k)

    if not snap_lines and not event_lines:
        return None

    parts = []
    if snap_lines:
        parts.append("Similar past metric snapshots:\n" + "\n".join(snap_lines))
    if event_lines:
        parts.append("Similar past scaling decisions:\n" + "\n".join(event_lines))
    return "\n\n".join(parts)


def _query_lines(collection, query_vec: list[float], where: dict, k: int) -> list[str]:
    try:
        if collection.count() == 0:
            return []
        result = collection.query(
            query_embeddings=[query_vec],
            n_results=min(k, collection.count()),
            where=where,
        )
    except Exception:
        log.exception("Memory query failed")
        return []

    documents = result.get("documents", [[]])[0]
    metadatas = result.get("metadatas", [[]])[0]
    lines = []
    for doc, meta in zip(documents, metadatas):
        lines.append(f"- {doc} ({_ago(meta['timestamp'])})")
    return lines
