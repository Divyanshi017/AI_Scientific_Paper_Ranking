import re
from collections.abc import Iterator

from groq import Groq
from rank_bm25 import BM25Okapi

from app.config import GROQ_API_KEY, GROQ_MODEL
from app.services.paper_ranking import _vectors
from app.storage.memory_store import get_latest_search, get_pdf

PDF_PASSAGES = 16  # chunk budget, ~2,800 words of the paper per question (Groq free tier: ~1 question/minute)


ABSTAIN = "The provided papers do not contain enough information to answer this."

# ASD-STE100 Simplified Technical English: the main writing rules, condensed for the model.
STE_RULES = (
    "Write the answer in ASD-STE100 Simplified Technical English (STE):\n"
    "- Use simple, common words. Use each word with one meaning only.\n"
    "- Write one idea in each sentence. Keep descriptive sentences to 25 words or fewer, "
    "and instructions to 20 words or fewer.\n"
    "- Start an instruction with a verb (for example, \"Use a larger corpus.\").\n"
    "- Use the active voice. Use only the simple present, simple past and simple future tenses.\n"
    "- Do not use the -ing form of a verb as a noun or adjective. Do not use phrasal verbs, idioms or slang.\n"
    "- Use articles (the, a, an) and do not leave out words.\n"
    "- Use the same term for the same thing every time.\n"
    "- Keep each paragraph to 6 sentences or fewer. Use a bullet list for 3 or more related items.\n"
    "- Keep technical names (models, methods, datasets, units, numbers) exactly as the passages write them."
)

DRAFT_SYSTEM = (
    "You are a careful research assistant. Answer ONLY from the supplied passages; "
    "use no outside knowledge. Every factual sentence must carry a citation like [S1] "
    "or [S1, S2]. Distinguish evidence (cited) from inference (flag it as inference). "
    "Never invent findings, authors, statistics, or citations. "
    "Write short paragraphs or simple bullet points: no tables, no headings. "
    "Use square brackets for citations, e.g. [S1]. "
    "If the passages support only part of the answer, give that part and say which part the passages do not cover. "
    f"If the passages cannot support any of the answer, reply exactly: \"{ABSTAIN}\"\n\n{STE_RULES}"
)

VERIFY_SYSTEM = (
    "You are a strict fact-checker and STE editor. Compare the ANSWER against the PASSAGES, claim by claim. "
    "Every factual claim must be directly supported by a cited passage. Remove or rewrite any "
    "unsupported claim. You may not add new information. "
    "Keep a supported partial answer and its note about what the passages do not cover. "
    f"If the passages cannot support the question at all, reply exactly: \"{ABSTAIN}\". "
    "Keep the plain-prose format (no tables, no headings) and [S#] citations. "
    "Rewrite any sentence that breaks the STE rules below. "
    f"Return ONLY the corrected answer, nothing else.\n\n{STE_RULES}"
)


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-zA-Z0-9]+", (text or "").lower())


def _chunk_text(text: str, chunk_size: int = 180, overlap: int = 35) -> list[str]:
    words = (text or "").split()
    if not words:
        return []

    chunks = []
    start = 0
    while start < len(words):
        end = min(start + chunk_size, len(words))
        chunk = " ".join(words[start:end]).strip()
        if chunk:
            chunks.append(chunk)
        if end == len(words):
            break
        start = end - overlap
    return chunks


def _groq_client() -> Groq:
    return Groq(api_key=GROQ_API_KEY)


def _ask(client: Groq, messages: list[dict], temperature: float, max_tokens: int) -> str:
    completion = client.chat.completions.create(
        model=GROQ_MODEL,
        temperature=temperature,
        max_tokens=max_tokens,
        messages=messages,
    )
    return (completion.choices[0].message.content or "").strip()


def _ask_stream(client: Groq, messages: list[dict], temperature: float, max_tokens: int) -> Iterator[str]:
    """Yield answer text pieces as the model produces them (reasoning tokens are skipped)."""
    stream = client.chat.completions.create(
        model=GROQ_MODEL,
        temperature=temperature,
        max_tokens=max_tokens,
        messages=messages,
        stream=True,
    )
    for chunk in stream:
        if not chunk.choices:
            continue
        piece = chunk.choices[0].delta.content
        if piece:
            yield piece


def _passages_block(selected: list[dict]) -> str:
    blocks = []
    for index, item in enumerate(selected, start=1):
        blocks.append(
            f"[S{index}] Paper: {item['title']}\n"
            f"URL: {item['url']}\n"
            f"Passage: {item['text']}"
        )
    return "\n\n".join(blocks)


def _audit_citations(answer: str, max_sources: int) -> dict:
    """Inspect [S#] markers in the answer. Returns used/invalid lists and a verified flag."""
    used = sorted({int(marker) for marker in re.findall(r"S(\d+)", answer or "")})
    valid = [n for n in used if 1 <= n <= max_sources]
    invalid = [n for n in used if n not in valid]
    abstains = (answer or "").strip().upper() == ABSTAIN.upper()
    verified = abstains or (len(valid) > 0 and len(invalid) == 0)
    return {
        "verified": verified,
        "used_citations": valid,
        "invalid_citations": invalid,
        "abstains": abstains,
    }


def prepare_answer(question: str, session_id: str | None = None) -> dict:
    """Pick the passages for a question. Raises ValueError/RuntimeError before any model call."""
    if not GROQ_API_KEY:
        raise RuntimeError("GROQ_API_KEY is missing. Add it to your .env file.")

    latest = get_latest_search(session_id)
    if not latest or not latest.get("papers"):
        raise ValueError("Search for papers first. The current session has no selected papers.")

    chunks = []
    for paper in latest["papers"][:5]:
        source_text = paper.get("full_text") or paper.get("abstract") or ""
        for chunk in _chunk_text(source_text):
            chunks.append({
                "paper_id": paper["paper_id"],
                "title": paper["title"],
                "url": paper["url"],
                "text": chunk,
            })

    return _context(question, chunks)


def prepare_pdf_answer(question: str, session_id: str | None = None) -> dict:
    """Like prepare_answer, but over the PDF this session uploaded."""
    if not GROQ_API_KEY:
        raise RuntimeError("GROQ_API_KEY is missing. Add it to your .env file.")

    doc = get_pdf(session_id or "default")
    if not doc:
        raise ValueError("Upload a PDF first.")

    paper = doc["paper"]
    title = paper.get("title") or doc.get("filename") or "Uploaded PDF"
    url = f"https://doi.org/{paper['doi']}" if paper.get("doi") else ""
    chunks = [
        {"paper_id": "pdf", "title": title, "url": url, "text": chunk}
        for chunk in _pdf_chunks(_strip_references(doc["text"]))
    ]
    return _context(question, chunks, k=PDF_PASSAGES, semantic=True, cache=doc)


TABLE_BLOCK = re.compile(r"(\[Table[^\]\n]*\]\n(?:\|.*\|(?:\n|$))+)")


def _pdf_chunks(text: str, max_rows: int = 25) -> list[str]:
    """Word chunks for prose; each pdfplumber table is kept whole (header repeated every max_rows rows),
    so a hit on a table's last rows never loses its header and first rows to the previous chunk."""
    chunks = []
    for i, part in enumerate(TABLE_BLOCK.split(text or "")):
        if i % 2 == 0:
            chunks += _chunk_text(part)
            continue
        marker, header, *rows = part.strip().split("\n")
        for start in range(0, max(len(rows), 1), max_rows):
            chunks.append("\n".join([marker, header, *rows[start:start + max_rows]]))
    return chunks


def _strip_references(text: str) -> str:
    """Cut the reference list (its titles match every question and crowd out the paper's own text)."""
    # ponytail: cuts at the last "References" heading in the second half; an appendix after it is lost too.
    heads = [m.start() for m in re.finditer(r"(?im)^\s*(references|bibliography|literature cited)\s*$", text or "")]
    return text[:heads[-1]] if heads and heads[-1] > len(text) / 2 else text


def _cosine(question: str, texts: list[str], cache: dict | None):
    """Question-to-chunk similarity. Chunk embeddings are cached on the stored PDF (embedding is the slow part)."""
    if cache is not None and cache.get("vectors") is not None:
        return cache["vectors"] @ _vectors([question])[0][0]
    vectors, semantic_ok = _vectors([question] + texts)
    if semantic_ok and cache is not None:  # TF-IDF vectors depend on the question, so only real embeddings are cached
        cache["vectors"] = vectors[1:]
    return vectors[1:] @ vectors[0]


def _context(question: str, chunks: list[dict], k: int = 6, semantic: bool = False, cache: dict | None = None) -> dict:
    """Select the best passages for the question and build the answer context.

    Web search: BM25 top k. PDF (semantic=True): BM25 + embedding similarity, the opening chunk
    (abstract) always kept, passages returned in document order so lists and sections stay coherent.
    """
    if not chunks:
        raise ValueError("No readable paper text is available for RAG.")

    query_tokens = _tokens(question)
    if not query_tokens:
        raise ValueError("Enter a question with at least 3 meaningful words.")

    bm25 = BM25Okapi([_tokens(item["text"]) for item in chunks])
    scores = bm25.get_scores(query_tokens)
    if semantic and len(chunks) > k:
        cosine = _cosine(question, [item["text"] for item in chunks], cache)
        spread = (scores.max() - scores.min()) or 1.0
        scores = 0.5 * (scores - scores.min()) / spread + 0.5 * cosine
        # The abstract, 3 chunks after the best hit, then hits in rank order, each with the chunk after it,
        # until k chunks are picked (neighbouring hits overlap, so more of them fit). Lists and sections
        # that cross chunk boundaries stay whole.
        order = sorted(range(len(chunks)), key=lambda idx: scores[idx], reverse=True)
        picked, hits = {0, *range(order[0], order[0] + 4)}, [order[0]]
        for i in order:
            if len(picked) >= k:
                break
            hits.append(i)
            picked |= {i, i + 1}
        picked = {i for i in picked if i < len(chunks)}
        picked |= {i + 1 for i in picked if i + 2 in picked}  # close one-chunk gaps: the text stays continuous
        # A hit that says "as Table 1 shows" brings Table 1: the prose discusses it, the numbers live in it.
        cited = {n for i in hits for n in re.findall(r"\bTable\s+(\d+)\b", chunks[i]["text"])}
        picked |= {i for i, item in enumerate(chunks) if (m := re.match(r"\[Table (\d+),", item["text"])) and m.group(1) in cited}
        selected = [chunks[idx] for idx in sorted(picked)]
    else:
        top_indices = sorted(range(len(scores)), key=lambda idx: scores[idx], reverse=True)[:k]
        # A short document fits whole; BM25 idf goes negative there (terms in every chunk), so don't filter it.
        selected = chunks if len(chunks) <= k else [chunks[idx] for idx in top_indices if scores[idx] > 0]

    if not selected:
        raise ValueError(
            "I could not find matching passages in the available paper text. "
            "The source pages may only provide short snippets or abstracts."
        )

    sources = []
    seen_sources = set()
    for item in selected:
        if item["paper_id"] not in seen_sources:
            sources.append({"paper_id": item["paper_id"], "title": item["title"], "url": item["url"]})
            seen_sources.add(item["paper_id"])

    return {
        "question": question,
        "selected": selected,
        "context": _passages_block(selected),
        "sources": sources,
        # citations[i] is the paper behind passage [S{i+1}] in the answer.
        "citations": [
            {"paper_id": item["paper_id"], "title": item["title"], "url": item["url"]}
            for item in selected
        ],
    }


def _draft_messages(ctx: dict) -> list[dict]:
    return [
        {"role": "system", "content": DRAFT_SYSTEM},
        {"role": "user", "content": f"Question: {ctx['question']}\n\nRetrieved passages:\n\n{ctx['context']}"},
    ]


def _verify_messages(ctx: dict, draft: str) -> list[dict]:
    return [
        {"role": "system", "content": VERIFY_SYSTEM},
        {
            "role": "user",
            "content": f"Question: {ctx['question']}\n\nPassages:\n\n{ctx['context']}\n\nANSWER:\n{draft}",
        },
    ]


def _result(ctx: dict, draft: str, verified: str) -> dict:
    final = verified or draft
    audit = _audit_citations(final, len(ctx["selected"]))

    content_note = (
        "Two-pass grounding: answers use the retrieved paper text, then a fact-check pass against the same "
        "passages. Answers are written in ASD-STE100 Simplified Technical English. "
        "A source may provide only an abstract or partial text."
    )
    if not audit["verified"] and not audit["abstains"]:
        content_note += (
            " The final answer lacks explicit valid citations or references sources that were not retrieved; "
            "treat its claims with caution."
        )

    return {
        "answer": final,
        "draft_answer": draft if verified != draft else None,
        "model": GROQ_MODEL,
        "writing_standard": "ASD-STE100",
        "sources": ctx["sources"],
        "citations": ctx["citations"],
        "retrieved_passages": len(ctx["selected"]),
        "verified": audit["verified"],
        "used_citations": audit["used_citations"],
        "invalid_citations": audit["invalid_citations"],
        "abstains": audit["abstains"],
        "content_note": content_note,
    }


def answer_from_papers(question: str, session_id: str | None = None) -> dict:
    ctx = prepare_answer(question, session_id)
    client = _groq_client()
    # Pass 1: strict answer grounded in the passages. Pass 2: fact-check and STE edit.
    draft = _ask(client, _draft_messages(ctx), temperature=0.1, max_tokens=2500)
    verified = _ask(client, _verify_messages(ctx, draft), temperature=0.0, max_tokens=2500)
    return _result(ctx, draft, verified)


def stream_answer_events(ctx: dict) -> Iterator[dict]:
    """Events for a streamed answer: meta, status (drafting/checking), delta text pieces, then done or error.

    Only the fact-checked pass is streamed, so the text the reader sees is the final checked text.
    """
    yield {"type": "meta", "citations": ctx["citations"], "retrieved_passages": len(ctx["selected"])}
    try:
        client = _groq_client()
        yield {"type": "status", "stage": "drafting"}
        draft = _ask(client, _draft_messages(ctx), temperature=0.1, max_tokens=2500)

        yield {"type": "status", "stage": "checking"}
        pieces = []
        for piece in _ask_stream(client, _verify_messages(ctx, draft), temperature=0.0, max_tokens=2500):
            pieces.append(piece)
            yield {"type": "delta", "text": piece}

        yield {"type": "done", **_result(ctx, draft, "".join(pieces).strip())}
    except Exception as error:  # surfaced to the client; the HTTP status is already 200 once streaming starts
        yield {"type": "error", "message": f"RAG request failed: {error}"}
