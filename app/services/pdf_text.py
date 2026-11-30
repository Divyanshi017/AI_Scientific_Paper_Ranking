"""Read an uploaded PDF: text layer (pypdf), OCR for scanned pages, and tables (pdfplumber)."""
import io
import re
import time
import unicodedata

from pypdf import PdfReader

OCR_MIN_CHARS = 25  # a page with fewer non-space characters is treated as scanned
OCR_MAX_PAGES = 10  # ponytail: only the first 10 scanned pages are OCR'd (CPU OCR measured ~13 s/page on a loaded 12-core box)
OCR_LONG_SIDE = 2000  # render size in px (~180 dpi for Letter; RapidOCR detects at <= 2000 px anyway)
TABLE_BUDGET_S = 8  # ponytail: table extraction stops after ~8 s (0.05-3.5 s/page); later tables are skipped

_ocr_engine = None


def read_pdf(data: bytes) -> dict:
    if b"%PDF-" not in data[:1024]:
        raise ValueError("The file is not a PDF.")
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [page.extract_text() or "" for page in reader.pages]
        info = reader.metadata or {}
        meta_title = str(info.get("/Title") or "").strip()
        meta = [str(info[key]) for key in info]
    except Exception as exc:
        raise ValueError(f"The PDF could not be read (damaged or encrypted?): {exc}") from exc
    try:
        meta.append(reader.trailer["/Root"]["/Metadata"].get_object().get_data().decode("utf-8", "replace"))
    except Exception:
        pass  # no (or malformed) XMP packet

    scanned = [i for i, text in enumerate(pages) if len("".join(text.split())) < OCR_MIN_CHARS]
    ocr_done = scanned[:OCR_MAX_PAGES]
    try:
        if ocr_done:
            import pypdfium2
            from rapidocr_onnxruntime import RapidOCR  # noqa: F401  optional: requirements-ocr.txt
    except ImportError:
        ocr_done = []  # OCR not installed: keep whatever text layer there is
        if not "".join(pages).strip():
            raise ValueError("This PDF is a scan with no text layer, and OCR is not installed on this server (see requirements-ocr.txt).")
    if ocr_done:
        doc = pypdfium2.PdfDocument(data)
        for i in ocr_done:
            page = doc[i]
            pages[i] = _ocr(page.render(scale=OCR_LONG_SIDE / max(page.get_size())).to_pil())
    if not "".join(pages).strip():
        raise ValueError("No text could be read from the PDF, even with OCR.")

    # Tables only on text-layer pages that mention "table" (captions): skips most pages.
    tables = _tables(data, [i for i, text in enumerate(pages) if i not in scanned and re.search(r"\btable\b", text, re.I)])
    for i, found in tables.items():
        # Captions ("Table 1. Studies of ...") go into the marker so a question finds the table by its topic.
        # Only when the page has exactly one caption per table, so a caption is never paired with the wrong table.
        captions = re.findall(r"(?m)^\s*Table\s+(\d+)[.:]\s*(\S.*)", pages[i])
        if len(captions) == len(found):
            tables[i] = [t.replace(f"[Table, page {i + 1}]", f"[Table {n}, page {i + 1}: {cap.strip()}]", 1) for t, (n, cap) in zip(found, captions)]
    text = "\n".join("\n".join([pages[i], *tables.get(i, [])]) for i in range(len(pages)))
    return {
        "text": text,
        "head": "\n".join(pages[:2]),
        "meta_title": meta_title,
        "meta_text": "\n".join(meta),
        "pages": len(pages),
        "ocr_pages": len(ocr_done),
    }


def _ocr(image) -> str:
    global _ocr_engine
    if _ocr_engine is None:
        from rapidocr_onnxruntime import RapidOCR

        _ocr_engine = RapidOCR()
    import numpy

    # ponytail: no angle classifier (use_cls=False, ~30% faster), so upside-down scans read as garbage.
    boxes = _ocr_engine(numpy.array(image.convert("RGB")), use_cls=False)[0] or []
    # Reading order: boxes whose tops are within half a box height share a line; lines top-down, words left-right.
    # ponytail: no column detection, so two-column scans interleave the columns line by line.
    items = sorted((min(p[1] for p in box), min(p[0] for p in box), max(p[1] for p in box), text) for box, text, _ in boxes)
    lines = []
    for top, left, bottom, text in items:
        if lines and top - lines[-1][0] < (bottom - top) / 2:
            lines[-1][1].append((left, text))
        else:
            lines.append([top, [(left, text)]])
    text = "\n".join(" ".join(text for _, text in sorted(parts)) for _, parts in lines)
    return unicodedata.normalize("NFKC", text)  # the Chinese-trained model emits fullwidth punctuation (，)


def _tables(data: bytes, page_indexes) -> dict:
    """{page index: ["[Table, page N]\\n| a | b |", ...]} for pages with a text layer."""
    found = {}
    try:
        import pdfplumber

        deadline = time.monotonic() + TABLE_BUDGET_S
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for i in page_indexes:
                if time.monotonic() > deadline:
                    break
                # text_x_tolerance 1.5: the default 3 glues words ("Lowerestimate").
                rendered = [table_text(rows, i + 1) for rows in pdf.pages[i].extract_tables({"text_x_tolerance": 1.5})]
                if any(rendered):
                    found[i] = [t for t in rendered if t]
    except Exception:
        pass  # tables are a bonus; never fail the upload over them
    return found


def table_text(rows, page_no: int) -> str:
    """extract_tables() rows -> "[Table, page N]" + pipe rows; "" for empty or 1-cell tables."""
    rows = [[" ".join((cell or "").split()) for cell in row] for row in rows]
    rows = [row for row in rows if any(row)]
    if sum(1 for row in rows for cell in row if cell) < 2:
        return ""
    return f"[Table, page {page_no}]\n" + "\n".join("| " + " | ".join(row) + " |" for row in rows)
