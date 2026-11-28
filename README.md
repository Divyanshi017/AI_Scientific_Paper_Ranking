# Zenshin — Research Paper Assistant

A Python-only FastAPI app with a minimal built-in web UI (served at `/`): Tavily paper discovery (strict scholarly filter), transparent ranking (semantic embeddings + BM25 + Tavily score), diversified top-5 selection for RAG, Groq-powered two-pass question answering, and temporary in-memory analytics scoped per API session.

![Zenshin start screen](docs/screenshots/home.png)

## Features

- Search the web for academic-paper candidates using Tavily.
- Strict filter: a candidate passes only if its host is a scholarly publisher/conference/preprint server (exact or sub-domain) or it contains an explicit DOI alongside paper-style context (journal/proceedings/preprint/volume/etc.). Blogs and social hosts are rejected to avoid false academic matches.
- Finds the most relevant scholarly papers for each question (usually 10–40 pass the filter; `MAX_PAPERS`, default 50, is only an upper cap) and answers from the best 5.
- Deduplication by URL and normalized title (publisher/host suffixes are ignored).
- Rank using fastembed semantic similarity (cosine, `all-MiniLM-L6-v2` via ONNX, no PyTorch) combined with BM25 and Tavily's score:
  `0.50 * semantic_embedding + 0.25 * BM25 + 0.25 * Tavily_score`
  (falls back to TF-IDF embedding similarity if the model cannot load; ranking still works, just without semantic signal).
  The model (~90 MB) is downloaded from Hugging Face on the first search and cached in the system temp folder (`fastembed_cache`). Set `EMBEDDING_MODEL` to use another fastembed model.
- Top-5 selection is MMR-diversified: high-ranked papers are kept, but near-duplicates are dropped so the chosen five cover different aspects of the question.
- RAG answers are two-pass: a strict grounded answer followed by a fact-check that strips unsupported claims. Citation audit: answers contain `verified`, `used_citations` and `invalid_citations` instead of an unconditional "verified" flag.
- Answers are written in ASD-STE100 Simplified Technical English (short sentences, one idea each, active voice, simple words); both passes carry the STE rules and the fact-check pass also edits for STE.
- Answers stream: `POST /api/chat/stream` returns newline-delimited JSON events (`meta`, `status` drafting/checking, `delta` text, then `done` with the full result or `error`). Only the fact-checked pass streams, so the text shown is the final checked text. `POST /api/chat` still returns the whole answer at once.
- If the passages cannot support the answer, the assistant abstains ("The provided papers do not contain enough information to answer this.").
- Track paper-link opens and display overall popularity analytics.
- Search sessions are isolated: `POST /api/search` accepts an optional `X-Session-Id` header; RAG reads only the caller's last search.

## Verify a paper PDF

Upload a published paper's PDF to see where it was published and ask questions about it.

- The DOI is read from the PDF metadata (including XMP) and pages 1–2 (cover sheets push it to page 2), never from the reference list. Without a usable DOI, the title is searched.
- Paper details (title, authors with ORCID and affiliations, journal or conference, ISSN, publisher, year) come from [OpenAlex](https://openalex.org), or from [Crossref](https://www.crossref.org) when OpenAlex has no record (very new papers, some regional journals). A record is accepted only if its registered title is printed on the PDF's first pages; a title-search match also needs an author's surname there. Otherwise the paper is shown as **Unverified**, with no guessed details.
- Indexing: DOAJ and PubMed come from OpenAlex. IEEE Xplore is detected from the publisher or the `10.1109/` DOI prefix. Scopus (with coverage years) needs `SCOPUS_API_KEY`; Web of Science needs `WOS_STARTER_API_KEY`. A "?" always means not checked, never "no".
- Journal metrics: **2-yr impact** is OpenAlex's 2-year mean citedness, the impact-factor formula on OpenAlex citation data (free, always shown for journals). **h-index** is from OpenAlex. **CiteScore** and **SJR** need `SCOPUS_API_KEY`. The official Clarivate **Journal Impact Factor (JIF)** needs `WOS_JOURNALS_API_KEY`. Preprint repositories such as arXiv get no journal metrics.
- Scanned PDFs: pages with no text layer are OCR'd (first 10 pages, roughly 10–30 s per page on a CPU) when the optional OCR packages are installed (`requirements-ocr.txt`; too large for Vercel). Tables are extracted with pdfplumber and given to the Q&A as rows.
- Questions about the PDF use the same two-pass grounded answer as web search. The passages are chosen by keyword and meaning together (reference list removed, the abstract always included, and the text right after the best hit kept so lists stay whole). Partial answers say what the paper does not cover.
- **Clear PDF** deletes the PDF from the server too (`DELETE /api/pdf`).
- Limits: uploads are capped at 20 MB, but Vercel caps request bodies at about 4.5 MB. Uploaded PDFs live in process memory (the 50 newest), like the rest of the app's data. Figures (images) and equations are not interpreted; figure captions are.

API: `POST /api/pdf` with the raw PDF as the body (`Content-Type: application/pdf`, `X-Session-Id` header), then `POST /api/pdf/chat/stream` with `{"question": "..."}`, and `DELETE /api/pdf` to forget it.

### Getting the optional keys

- `SCOPUS_API_KEY`: create a key at the [Elsevier Developer Portal](https://dev.elsevier.com) with your institutional email. Off campus, your library may need to give you an institutional token.
- `WOS_STARTER_API_KEY`: subscribe to the free plan of the [Web of Science Starter API](https://developer.clarivate.com/apis/wos-starter) (students and academics, institutional email, about 50 requests a day).
- `WOS_JOURNALS_API_KEY`: request the [Web of Science Journals API](https://developer.clarivate.com/apis/wos-journal). Clarivate approves it, usually through your university's Journal Citation Reports subscription; ask your library.

## Important limitations

1. Tavily is a web discovery service. The scholarly filter is strict but not infallible; retrieved papers still need verification at the source.
2. Extracted full text may be only an abstract or snippet. The RAG assistant uses the text actually available.
3. Semantic ranking is embedding-based relevance, not a guarantee of quality or correctness.
4. The fact-check pass reduces but cannot eliminate hallucinations; `verified` is only set when the answer carries valid citations (or explicitly abstains).
5. All data is in process memory. It disappears on restart. On Vercel, separate serverless instances may have separate memory, so analytics and history are not reliable persistent cross-user statistics.

## Project structure

```text
app/
  main.py
  config.py
  api/routes.py
  services/tavily_search.py
  services/paper_ranking.py
  services/rag.py
  storage/memory_store.py
tests/
  test_ranking.py
  test_backend.py
research_search.py
requirements.txt
.env.example
vercel.json
```

## Run locally (Windows PowerShell)

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

Open `.env` and add your actual keys:

- `TAVILY_API_KEY`
- `GROQ_API_KEY`

Then run:

```powershell
python -m app.main
```

FastAPI documentation is at http://127.0.0.1:8000/docs.

Or run the CLI, which asks for your research question and prints the ranked papers:

```powershell
py -3.12 research_search.py
```

Run tests with:

```powershell
python -m pytest tests
```

## Deploy to Vercel

1. Push this project to a GitHub repository.
2. Import that repository into Vercel.
3. Add `TAVILY_API_KEY` and `GROQ_API_KEY` under Project Settings -> Environment Variables.
4. Deploy. Vercel's Python runtime detects the FastAPI ASGI app exported as `app` from `app/main.py`.
5. Test `/api/health`, `/docs`, `/api/search`, `/api/chat`.

Do not commit `.env`.

## API endpoints

- `GET /api/health`
- `POST /api/search` with `{"question": "..."}` — returns `top_5`, `all_papers`, `session_id`, `fetch_warnings`
- `GET /api/history` — scoped to the caller's `X-Session-Id`
- `GET /api/analytics`
- `POST /api/papers/{paper_id}/view`
- `POST /api/chat` with `{"question": "..."}` — answers scoped to the caller's last search for that `X-Session-Id`