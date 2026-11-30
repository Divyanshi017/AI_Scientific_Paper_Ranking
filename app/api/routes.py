import json

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.services.pdf_paper import identify_paper
from app.services.pdf_text import read_pdf
from app.services.rag import prepare_pdf_answer, stream_answer_events
from app.storage import memory_store

MAX_PDF_BYTES = 20 * 1024 * 1024


class ChatRequest(BaseModel):
    question: str = Field(min_length=3, max_length=2000)


def _session_id(request: Request) -> str:
    return request.headers.get("x-session-id") or memory_store.new_session_id()


def _ndjson_answer(prepare, question: str, session_id: str) -> StreamingResponse:
    """Stream an answer as newline-delimited JSON events (meta, status, delta, done | error)."""
    try:
        ctx = prepare(question, session_id=session_id)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error))

    def lines():
        for event in stream_answer_events(ctx):
            yield json.dumps(event, ensure_ascii=False) + "\n"

    return StreamingResponse(
        lines(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def register_api_routes(server: FastAPI) -> None:
    @server.get("/api/health")
    def health():
        return {"status": "ok", "storage": "in-memory"}

    @server.post("/api/pdf")
    async def upload_pdf(raw: Request):
        """Raw PDF bytes as the body. Reads the text and identifies the paper from OpenAlex/Elsevier."""
        if int(raw.headers.get("content-length") or 0) > MAX_PDF_BYTES:
            raise HTTPException(status_code=413, detail="PDF is larger than 20 MB.")
        data = await raw.body()
        if len(data) > MAX_PDF_BYTES:
            raise HTTPException(status_code=413, detail="PDF is larger than 20 MB.")
        try:
            pdf = await run_in_threadpool(read_pdf, data)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error))
        paper = await run_in_threadpool(identify_paper, pdf)

        session_id = _session_id(raw)
        memory_store.save_pdf(session_id, {"text": pdf["text"], "paper": paper})
        return {"session_id": session_id, "pages": pdf["pages"], "paper": paper}

    @server.delete("/api/pdf")
    def delete_pdf(raw: Request):
        """Forget this session's uploaded PDF (text and identified paper)."""
        return {"deleted": memory_store.delete_pdf(_session_id(raw))}

    @server.post("/api/pdf/chat/stream")
    def pdf_chat_stream(request: ChatRequest, raw: Request):
        return _ndjson_answer(prepare_pdf_answer, request.question, _session_id(raw))
