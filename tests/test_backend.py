from app.services.rag import _chunk_text, _audit_citations, ABSTAIN


def test_chunk_text_overlap():
    text = " ".join(f"word{i}" for i in range(60))
    chunks = _chunk_text(text, chunk_size=20, overlap=5)
    assert len(chunks) >= 3
    assert "word0" in chunks[0]


def test_audit_citations_flags_missing_or_invalid():
    assert _audit_citations(ABSTAIN, 3)["verified"]
    assert not _audit_citations("LLMs improved accuracy in all studies.", 3)["verified"]
    assert _audit_citations("Accuracy improved [S1].", 3)["verified"]
    result = _audit_citations("Accuracy improved [S9].", 3)
    assert not result["verified"]
    assert result["invalid_citations"] == [9]
