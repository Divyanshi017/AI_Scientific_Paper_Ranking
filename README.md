# Zenshin — Paper PDF Verifier and Q&A

A Python-only FastAPI app with a minimal built-in web UI (served at `/`). Upload a research paper's PDF to see where it was published (journal or conference, indexing, journal metrics, authors) and ask questions about it. Answers come only from the PDF.

## Where was it published?

- The DOI is read from the PDF metadata (including XMP) and pages 1–2 (cover sheets push it to page 2), never from the reference list. Without a usable DOI, the title is searched.
- Paper details (title, authors with ORCID and affiliations, journal or conference, ISSN, publisher, year) come from [OpenAlex](https://openalex.org), or from [Crossref](https://www.crossref.org) when OpenAlex has no record (very new papers, some regional journals). A record is accepted only if its registered title is printed on the PDF's first pages; a title-search match also needs an author's surname there. Otherwise the paper is shown as **Unverified**, with no guessed details.
- Indexing: Scopus (with coverage years checked against the paper's year) needs `SCOPUS_API_KEY`. DOAJ and PubMed come from OpenAlex. IEEE Xplore is detected from the publisher or the `10.1109/` DOI prefix. A "?" always means not known (the lookup failed or returned nothing), never "no".
- Journal metrics: **2-yr impact** (OpenAlex's 2-year mean citedness) and **h-index** come from OpenAlex (free, always shown for journals). **CiteScore** and **SJR** come from Scopus (`SCOPUS_API_KEY`). The official Journal Impact Factor is not shown: it is only available from Clarivate's paid Journal Citation Reports. "2-yr impact" applies the same formula to OpenAlex citation data. Preprint repositories such as arXiv get no journal metrics.

## Ask questions about the PDF (RAG)

- Text comes from the PDF's text layer (pypdf). Tables are extracted with pdfplumber and kept whole, with their captions. Scanned pages with no text layer are OCR'd (first 10 pages, roughly 10–30 s per page on a CPU) when the optional OCR packages are installed (`requirements-ocr.txt`; too large for Vercel).
- Retrieval: the reference list is removed, then passages are scored by keyword (BM25) and meaning (fastembed `all-MiniLM-L6-v2` embeddings, TF-IDF fallback) together. The abstract is always included, the text right after the best hit is kept so lists stay whole, and a passage that says "as Table N shows" brings Table N with it. Embeddings are cached per uploaded PDF, so follow-up questions are fast.
- Answers are two-pass (Groq): a strict grounded answer, then a fact-check that strips unsupported claims. Behind the scenes the model tags each claim with the passage it comes from (`[S#]`); the fact-check and a citation audit use those tags, and the page hides them. The API result keeps them (`verified`, `used_citations`, `invalid_citations`). Partial answers say what the paper does not cover. If the PDF cannot support the answer, the assistant says so: "The PDF does not contain enough information to answer this."
- Answers are written in ASD-STE100 Simplified Technical English and stream as they are checked.
- **Clear PDF**, **New paper**, refreshing or closing the page delete the PDF's text from the server too.

## Important limitations

1. Uploads are capped at 20 MB, but Vercel caps request bodies at about 4.5 MB.
2. The PDF file itself is never stored. Its extracted text lives only in process memory, for one page: refreshing or closing the page deletes it from the server (and the 50-upload cap is a backstop). On Vercel, separate instances have separate memory, so a request can reach an instance that does not hold the PDF.
3. Figures (images) and equations are not interpreted; figure captions are.
4. The fact-check pass reduces but cannot eliminate hallucinations; check claims against the cited passages.
5. Groq's free tier allows about 200k tokens a day (roughly 28 questions) and back-to-back questions wait on its per-minute limit.

## Getting the optional keys

- `SCOPUS_API_KEY`: create a key at the [Elsevier Developer Portal](https://dev.elsevier.com) with your institutional email. The app uses the Serial Title API with the STANDARD view, which a normal key can use. Off campus, some fields may need an institutional token from your library.
- `OPENALEX_EMAIL`: optional; your email for the OpenAlex and Crossref polite pools.

## Project structure

```text
app/
  main.py
  config.py
  api/routes.py
  services/pdf_text.py     # PDF text, tables, OCR
  services/pdf_paper.py    # where it was published: OpenAlex, Crossref, Scopus
  services/rag.py          # retrieval and two-pass answers
  storage/memory_store.py
  static/                  # web UI
tests/
requirements.txt
requirements-ocr.txt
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

Open `.env` and add `GROQ_API_KEY` (and any optional keys above). Then run:

```powershell
python -m app.main
```

Open http://127.0.0.1:8000. FastAPI documentation is at http://127.0.0.1:8000/docs.

Optional OCR for scanned PDFs:

```powershell
pip install -r requirements-ocr.txt
pip install --no-deps rapidocr_onnxruntime==1.4.4
```

Run tests with:

```powershell
python -m pytest tests
```

## Deploy to Vercel

1. Push this project to a GitHub repository.
2. Import that repository into Vercel.
3. Add `GROQ_API_KEY` (and any optional keys) under Project Settings -> Environment Variables.
4. Deploy. Vercel's Python runtime detects the FastAPI ASGI app exported as `app` from `app/main.py`.
5. Test `/api/health` and `/docs`, then upload a PDF under 4.5 MB.

Do not commit `.env`.

## API endpoints

All requests take an `X-Session-Id` header; each session has its own PDF.

- `GET /api/health`
- `POST /api/pdf` with the raw PDF as the body (`Content-Type: application/pdf`) — returns `session_id`, `pages` and `paper` (where it was published)
- `POST /api/pdf/chat/stream` with `{"question": "..."}` — newline-delimited JSON events: `meta`, `status` (drafting/checking), `delta` text, then `done` with the full result or `error`
- `DELETE /api/pdf` — forget the uploaded PDF
