"""Deterministic handlers reusing existing FinSight chunking, retrieval and methodology code."""
from finsight.agentic.graph import ResearchGraphEngine
from finsight.agentic.handlers_core import core_handlers
from finsight.agentic.state import NodeOutcome, ResearchDepth, ResearchRequest, ResearchRunState, RunStatus

DOC_A = ("TESTCO synthetic test report. Revenue grew 14% year over year to $5.2 billion, driven by services growth. "
         "Gross margin expanded by 120 basis points. Competition and supply chain disruption remain material risks.")
DOC_B = "TESTCO second synthetic note. Management expects margin expansion from services mix. A regulatory investigation is pending."


def run(documents, depth=ResearchDepth.DEEP_RESEARCH, **services):
    req = ResearchRequest(ticker="TESTCO", research_question="What drives margin expansion and what are the risks?",
                          research_depth=depth, user_id="u1")
    engine = ResearchGraphEngine(core_handlers(), {"documents": documents, **services}, sleep=lambda _s: None)
    return engine.start(ResearchRunState.create(req))


def test_documents_flow_through_chunking_retrieval_verification_and_gate():
    state = run([{"id": "d1", "title": "A", "filename": "a.txt", "text": DOC_A}, {"id": "d2", "title": "B", "filename": "b.txt", "text": DOC_B}],
                min_evidence_items=2, min_evidence_sources=2)
    assert state.status is RunStatus.AWAITING_HUMAN_REVIEW
    gate = state.artifacts["evidence_quality_gate"]
    assert gate["passed"] and gate["sources"] == 2
    assert state.artifacts["chunking_and_embedding"]["embedding_label"].startswith("feature_hash_v1")
    assert any("not semantic" in w for w in state.warnings)          # fallback is labelled accurately
    assert not state.flag("factual_claims_blocked")


def test_no_documents_is_reported_and_blocks_factual_claims():
    state = run([])
    assert state.node_records["document_normalisation"].outcome is NodeOutcome.UNAVAILABLE and "documents" in state.missing_data
    assert state.flag("factual_claims_blocked")
    assert state.node_records["thesis_synthesis"].outcome is NodeOutcome.BLOCKED


def test_too_little_evidence_blocks():
    state = run([{"id": "d1", "title": "A", "filename": "a.txt", "text": DOC_A}], min_evidence_items=50)
    assert state.flag("factual_claims_blocked") and not state.artifacts["evidence_quality_gate"]["passed"]


def test_unavailable_semantic_embeddings_fall_back_with_a_warning():
    state = run([{"id": "d1", "title": "A", "filename": "a.txt", "text": DOC_A}], embedding_provider="sentence_transformers")
    assert state.artifacts["chunking_and_embedding"]["embedding_provider"] in ("feature_hash_v1", "sentence_transformers")
    if state.artifacts["chunking_and_embedding"]["embedding_provider"] == "feature_hash_v1":
        assert any("unavailable" in w or "not semantic" in w for w in state.warnings)


def test_methodology_critique_blocks_leaky_proposals_and_passes_clean_ones():
    from finsight.agentic.handlers_core import methodology_critique
    clean = dict(title="t", symbol="TESTCO", thesis="Test whether trailing momentum predicts next-day returns", rationale="r",
                 features=["return_1d", "momentum_5d"], target="target_next_day_return", benchmark="SPY",
                 evaluation="walk_forward_out_of_sample", evidence=[{"evidence_id": "E1"}])
    base = ResearchRunState.create(ResearchRequest(ticker="TESTCO", research_question="Why?", user_id="u1"))
    base.artifacts["quantitative_hypothesis_generation"] = {"proposal": clean}
    assert methodology_critique(base, {}).artifacts["passed"] is True
    base.artifacts["quantitative_hypothesis_generation"] = {"proposal": {**clean, "features": ["future_return"], "thesis": "will outperform by 20%"}}
    result = methodology_critique(base, {})
    assert result.flags == {"experiment_blocked": True} and len(result.artifacts["issues"]) >= 2
