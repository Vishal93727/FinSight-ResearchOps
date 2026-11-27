from finsight.documents.retrieval import RetrievedEvidence
from finsight.research.graphs.workflow import _citation_payload, _verify_state


def _evidence(text: str) -> RetrievedEvidence:
    return RetrievedEvidence(citation_id="E1", chunk_id="c1", document_id="d1", title="t", filename="f", chunk_index=0, text=text, text_sha256="x" * 64,
                             lexical_score=1.0, vector_score=1.0, combined_score=1.0, embedding=[])


def test_claim_from_late_in_a_long_chunk_is_supported_and_the_stored_excerpt_stays_short():
    filler = "General background sentence about the business and its markets. " * 20
    late = "Subscription revenue increased eighteen percent during fiscal 2025."
    evidence = [_evidence(filler + late)]
    citations = _citation_payload(evidence)
    assert len(citations[0]["excerpt"]) == 420 and "eighteen" not in citations[0]["excerpt"]
    out = _verify_state({"answer": "Subscription revenue increased eighteen percent during fiscal 2025. [E1]", "citations": citations, "evidence": evidence})
    assert out["evidence_verified"] is True
    assert len(out["citations"][0]["excerpt"]) == 420


def test_unsupported_claim_is_still_rejected():
    evidence = [_evidence("The company opened two offices in Asia. " * 30)]
    out = _verify_state({"answer": "Quarterly dividends were doubled and a buyback of 5 billion dollars was announced. [E1]", "citations": _citation_payload(evidence), "evidence": evidence})
    assert out["evidence_verified"] is False
