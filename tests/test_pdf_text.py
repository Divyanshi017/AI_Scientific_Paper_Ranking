import io

import pytest
from PIL import Image, ImageDraw, ImageFont

from app.services.pdf_text import read_pdf, table_text


def _text_pdf(*page_texts):
    """Minimal valid PDF with one Helvetica text line per page."""
    n = len(page_texts)
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n))
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Kids [{kids}] /Count {n} >>"]
    font = 3 + 2 * n
    for i, text in enumerate(page_texts):
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {4 + 2 * i} 0 R "
                    f"/Resources << /Font << /F1 {font} 0 R >> >> >>")
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream.decode()}\nendstream")
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out, offsets = b"%PDF-1.4\n", []
    for num, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{num} 0 obj\n{obj}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return out


def test_rejects_non_pdf():
    with pytest.raises(ValueError, match="not a PDF"):
        read_pdf(b"hello, I am a text file")


def test_reads_text_layer():
    pdf = read_pdf(_text_pdf("Page one says the plastic smog is growing", "Second page holds the journal DOI", "Third page only appears in the text"))
    assert pdf["pages"] == 3 and pdf["ocr_pages"] == 0
    assert "Page one says the plastic smog" in pdf["head"] and "Second page holds" in pdf["head"]
    assert "Third page" not in pdf["head"] and "Third page only appears in the text" in pdf["text"]


def test_ocrs_image_only_page():
    image = Image.new("RGB", (1200, 400), "white")
    ImageDraw.Draw(image).text((60, 150), "Growing plastic smog", fill="black", font=ImageFont.load_default(size=72))
    buffer = io.BytesIO()
    image.save(buffer, "PDF")
    pdf = read_pdf(buffer.getvalue())
    assert pdf["ocr_pages"] == 1
    assert "growing plastic smog" in pdf["text"].lower()


def test_table_text_renders_pipe_rows_and_skips_trivial_tables():
    rows = [["Year", "Mass (t)"], [None, None], ["2005", "1.2\nmillion"]]
    assert table_text(rows, 3) == "[Table, page 3]\n| Year | Mass (t) |\n| 2005 | 1.2 million |"
    assert table_text([["only"]], 1) == "" and table_text([[None, ""]], 1) == ""


def test_scan_without_ocr_installed_gives_clear_error(monkeypatch):
    monkeypatch.setitem(__import__("sys").modules, "rapidocr_onnxruntime", None)  # import now raises ImportError
    buffer = io.BytesIO()
    Image.new("RGB", (400, 200), "white").save(buffer, "PDF")
    with pytest.raises(ValueError, match="OCR is not installed"):
        read_pdf(buffer.getvalue())
