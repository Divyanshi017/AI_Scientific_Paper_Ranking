import json
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.api import routes
from app.main import app
from app.services import rag
from app.storage import memory_store

PAPER = {"status": "verified", "reason": "", "title": "Memory for agents", "doi": "10.1109/x.1"}


def _fake_groq(monkeypatch):
    def create(model, temperature, max_tokens, messages, stream=False):
        if stream:
            return iter([SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="Agents remember [S1]."))])])
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="Draft [S1]."))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(rag, "GROQ_API_KEY", "test-key")
    monkeypatch.setattr(rag, "_groq_client", lambda: client)


def test_pdf_upload_then_ask(monkeypatch):
    memory_store.clear_memory()
    _fake_groq(monkeypatch)
    monkeypatch.setattr(routes, "read_pdf", lambda data: {"text": "agents keep a long memory store " * 20, "head": "", "meta_title": "", "meta_text": "", "pages": 3})
    monkeypatch.setattr(routes, "identify_paper", lambda pdf: PAPER)
    client = TestClient(app)
    headers = {"X-Session-Id": "s1"}

    assert client.post("/api/pdf/chat/stream", json={"question": "how do agents remember"}, headers=headers).status_code == 400

    up = client.post("/api/pdf", content=b"%PDF-fake", headers={**headers, "Content-Type": "application/pdf"})
    assert up.status_code == 200
    assert up.json()["paper"] == PAPER and up.json()["pages"] == 3

    res = client.post("/api/pdf/chat/stream", json={"question": "how do agents remember"}, headers=headers)
    events = [json.loads(line) for line in res.text.splitlines()]
    assert events[0]["citations"][0]["url"] == "https://doi.org/10.1109/x.1"
    assert events[-1]["type"] == "done" and events[-1]["verified"]

    # Another session cannot see this PDF.
    assert client.post("/api/pdf/chat/stream", json={"question": "how do agents remember"}, headers={"X-Session-Id": "s2"}).status_code == 400

    # Clear PDF removes it from the server.
    assert client.delete("/api/pdf", headers=headers).json() == {"deleted": True}
    assert memory_store.get_pdf("s1") is None
    assert client.post("/api/pdf/chat/stream", json={"question": "how do agents remember"}, headers=headers).status_code == 400
    memory_store.clear_memory()


def test_strip_references_keeps_body_only():
    body = "Intro text.\n" * 50
    assert rag._strip_references(body + "References\n[1] Other paper. doi:10.1/x") == body
    assert rag._strip_references("References\n" + body) == "References\n" + body  # early heading is not the list


def test_pdf_tables_are_never_split_mid_chunk():
    prose = "word " * 400
    table = "[Table, page 2]\n| Study | Field | % |\n" + "".join(f"| S{i} | F{i} | {i} |\n" for i in range(30))
    chunks = rag._pdf_chunks(prose + "\n" + table + prose)
    tables = [c for c in chunks if c.startswith("[Table")]
    assert len(tables) == 2  # 30 rows -> 25 + 5, header repeated
    assert all(c.split("\n")[1] == "| Study | Field | % |" for c in tables)
    assert "| S0 | F0 | 0 |" in tables[0] and "| S29 | F29 | 29 |" in tables[1]
    assert not any("| S" in c for c in chunks if not c.startswith("[Table"))


def test_pdf_upload_too_large(monkeypatch):
    monkeypatch.setattr(routes, "MAX_PDF_BYTES", 4)
    res = TestClient(app).post("/api/pdf", content=b"%PDF-too-big", headers={"Content-Type": "application/pdf"})
    assert res.status_code == 413


def test_pdf_chunk_embeddings_are_cached(monkeypatch):
    import numpy as np
    calls = []

    def fake_vectors(texts):
        calls.append(len(texts))
        return np.ones((len(texts), 2)) / np.sqrt(2), True

    monkeypatch.setattr(rag, "_vectors", fake_vectors)
    doc = {}
    texts = [f"passage {i} about agents" for i in range(20)]
    rag._cosine("how do agents remember", texts, doc)
    rag._cosine("what else", texts, doc)
    assert calls == [21, 1] and doc["vectors"].shape == (20, 2)


def test_pdf_hit_citing_a_table_brings_the_table(monkeypatch):
    import numpy as np
    monkeypatch.setattr(rag, "_vectors", lambda texts: (np.ones((len(texts), 2)) / np.sqrt(2), True))
    texts = [f"filler {i} lorem ipsum" for i in range(30)]
    texts[3] = "As Table 2 shows, the fabrication share is highest in geography."
    texts[25] = "[Table 2, page 4: Shares]\n| Study | Field | % |\n| Day | Geography | 94 |"
    chunks = [{"paper_id": "pdf", "title": "t", "url": "", "text": t} for t in texts]
    selected = rag._context("which field has the highest fabrication share", chunks, k=4, semantic=True)["selected"]
    assert texts[25] in [c["text"] for c in selected]
