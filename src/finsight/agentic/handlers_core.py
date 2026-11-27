"""Deterministic graph handlers built on existing FinSight code (no LLM, no network).

Services consumed: ``documents`` (list of {id, title, filename, text}), optional
``embedding_provider`` / ``embedding_dimensions``, ``min_evidence_items`` and ``min_evidence_sources``.
Collection from external providers is a later milestone; until then these nodes work on documents
the user supplied and say so, rather than pretending to have collected anything.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

from finsight.agentic.graph import Handler, NodeResult, Services
from finsight.agentic.state import NodeOutcome, ResearchDepth, ResearchRunState
from finsight.documents.chunking import chunk_text
from finsight.documents.embeddings import get_embedding_provider
from finsight.documents.retrieval import RetrievalCandidate, hybrid_retrieve
from finsight.research.agents.hypothesis import HypothesisProposal, review_methodology

_WS = re.compile(r"\s+")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def document_normalisation(state: ResearchRunState, services: Services) -> NodeResult:
    docs = list(services.get("documents") or [])
    for artifacts in state.artifacts.values():          # documents produced by the collection nodes
        if isinstance(artifacts, dict):
            docs.extend(artifacts.get("documents") or [])
    normalised = []
    seen: set[str] = set()
    for doc in docs:
        text = _WS.sub(" ", str(doc.get("text", ""))).strip()
        if text and str(doc["id"]) not in seen:
            seen.add(str(doc["id"]))
            normalised.append({"id": str(doc["id"]), "title": str(doc.get("title") or doc.get("filename") or doc["id"]),
                               "filename": str(doc.get("filename", "")), "text": text, "sha256": _sha(text),
                               "meta": dict(doc.get("meta") or {})})
    if not normalised:
        return NodeResult(outcome=NodeOutcome.UNAVAILABLE, message="no source documents supplied",
                          missing_data=["documents"], warnings=["no source documents were available for this run"])
    return NodeResult(message=f"{len(normalised)} document(s) normalised", artifacts={"documents": normalised})


def chunking_and_embedding(state: ResearchRunState, services: Services) -> NodeResult:
    documents = (state.artifacts.get("document_normalisation") or {}).get("documents") or []
    if not documents:
        return NodeResult(outcome=NodeOutcome.UNAVAILABLE, message="nothing to chunk")
    name = str(services.get("embedding_provider", "feature_hash_v1"))
    dims = int(services.get("embedding_dimensions", 384))
    warnings: list[str] = []
    try:
        get_embedding_provider(name, dims)  # availability probe; vectors are computed at retrieval time
    except Exception as exc:  # embedding model unavailable -> documented fallback, labelled accurately
        warnings.append(f"embedding provider {name!r} unavailable ({type(exc).__name__}); used lexical feature hashing")
        name = "feature_hash_v1"
    chunks = []
    for doc in documents:
        for chunk in chunk_text(doc["text"]):
            chunks.append({"chunk_id": f"{doc['id']}:{chunk.index}", "document_id": doc["id"], "title": doc["title"],
                           "filename": doc["filename"], "index": chunk.index, "text": chunk.text, "sha256": _sha(chunk.text),
                           "meta": doc.get("meta", {})})
    label = ("feature_hash_v1 (hashed lexical features, NOT semantic embeddings)" if name == "feature_hash_v1"
             else f"{name} (semantic)")
    if name == "feature_hash_v1":
        warnings.append("retrieval uses hashed lexical features, not semantic embeddings")
    return NodeResult(message=f"{len(chunks)} chunk(s)", warnings=warnings,
                      artifacts={"chunks": chunks, "embedding_provider": name, "embedding_label": label, "dimensions": dims})


def evidence_retrieval(state: ResearchRunState, services: Services) -> NodeResult:
    prior = state.artifacts.get("chunking_and_embedding") or {}
    chunks = prior.get("chunks") or []
    if not chunks:
        return NodeResult(outcome=NodeOutcome.UNAVAILABLE, message="no chunks to search")
    provider = get_embedding_provider(prior["embedding_provider"], int(prior["dimensions"]))
    candidates = [RetrievalCandidate(c["chunk_id"], c["document_id"], c["title"], c["filename"], c["index"], c["text"],
                                     c["sha256"], provider.embed(c["text"])) for c in chunks]
    meta_by_chunk = {c["chunk_id"]: c.get("meta", {}) for c in chunks}
    top_k = 6 if state.request.research_depth is ResearchDepth.QUICK_SCAN else 10
    found = hybrid_retrieve(state.request.research_question, candidates, top_k=top_k, embedding_provider=provider)
    evidence = [{"evidence_id": e.citation_id, "source_id": e.document_id, "chunk_id": e.chunk_id, "title": e.title,
                 "text": e.text, "text_sha256": e.text_sha256, "score": round(e.combined_score, 4),
                 "meta": meta_by_chunk.get(e.chunk_id, {})} for e in found]
    return NodeResult(message=f"{len(evidence)} evidence item(s)", artifacts={"evidence": evidence, "method": prior["embedding_label"]})


def evidence_verification(state: ResearchRunState, services: Services) -> NodeResult:
    """Deterministic integrity check: stored hash must match the text we are about to rely on."""
    items = (state.artifacts.get("evidence_retrieval") or {}).get("evidence") or []
    verified, rejected = [], []
    for item in items:
        (verified if _sha(item["text"]) == item["text_sha256"] else rejected).append(item["evidence_id"])
    warnings = [f"evidence {ids} failed its content-hash check and was excluded" for ids in [rejected] if rejected]
    return NodeResult(message=f"{len(verified)} verified, {len(rejected)} rejected", warnings=warnings,
                      artifacts={"verified_ids": verified, "rejected_ids": rejected})


def evidence_quality_gate(state: ResearchRunState, services: Services) -> NodeResult:
    minimum_items = int(services.get("min_evidence_items", 2))
    minimum_sources = int(services.get("min_evidence_sources", 1))
    items = (state.artifacts.get("evidence_retrieval") or {}).get("evidence") or []
    ok_ids = set((state.artifacts.get("evidence_verification") or {}).get("verified_ids") or [])
    usable = [i for i in items if i["evidence_id"] in ok_ids]
    sources = {i["source_id"] for i in usable}
    if len(usable) < minimum_items or len(sources) < minimum_sources:
        return NodeResult(message=f"insufficient evidence: {len(usable)} item(s) from {len(sources)} source(s)",
                          flags={"factual_claims_blocked": True, "experiment_blocked": True},
                          warnings=["insufficient verified evidence: factual claims are blocked for this run"],
                          artifacts={"usable_items": len(usable), "sources": len(sources), "passed": False})
    return NodeResult(message=f"{len(usable)} verified item(s) from {len(sources)} source(s)",
                      artifacts={"usable_items": len(usable), "sources": len(sources), "passed": True})


def methodology_critique(state: ResearchRunState, services: Services) -> NodeResult:
    raw: dict[str, Any] | None = (state.artifacts.get("quantitative_hypothesis_generation") or {}).get("proposal")
    if not raw:
        return NodeResult(outcome=NodeOutcome.UNAVAILABLE, message="no hypothesis proposal to critique")
    proposal = HypothesisProposal(**{**raw, "features": tuple(raw.get("features", ())), "evidence": tuple(raw.get("evidence", ()))})
    verdict = review_methodology(proposal)
    if verdict.passed:
        return NodeResult(message="methodology accepted", artifacts={"passed": True, "issues": []})
    return NodeResult(message="methodology rejected", flags={"experiment_blocked": True},
                      warnings=["methodology critique failed: experiment submission is blocked"],
                      artifacts={"passed": False, "issues": list(verdict.issues)})


def core_handlers() -> dict[str, Handler]:
    return {"document_normalisation": document_normalisation, "chunking_and_embedding": chunking_and_embedding,
            "evidence_retrieval": evidence_retrieval, "evidence_verification": evidence_verification,
            "evidence_quality_gate": evidence_quality_gate, "methodology_critique": methodology_critique}
