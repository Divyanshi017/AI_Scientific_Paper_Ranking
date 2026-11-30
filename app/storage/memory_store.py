from threading import RLock
from uuid import uuid4

_lock = RLock()

# All data is deliberately held in process memory. It is lost on restart.
pdf_by_session = {}  # session_id -> uploaded PDF (text + identified paper)


def new_session_id() -> str:
    return uuid4().hex


def save_pdf(session_id: str, doc: dict) -> None:
    with _lock:
        pdf_by_session.pop(session_id, None)
        pdf_by_session[session_id] = doc
        # ponytail: keep the 50 newest uploads in memory; move to blob storage for real multi-user use.
        while len(pdf_by_session) > 50:
            pdf_by_session.pop(next(iter(pdf_by_session)))


def get_pdf(session_id: str) -> dict | None:
    with _lock:
        return pdf_by_session.get(session_id)


def delete_pdf(session_id: str) -> bool:
    with _lock:
        return pdf_by_session.pop(session_id, None) is not None


def clear_memory() -> None:
    """Used by tests."""
    with _lock:
        pdf_by_session.clear()
