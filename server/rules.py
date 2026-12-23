"""Marketing rules every text must keep (from the LoopVib facts in RAJI memory):
- never call Hush or LoopVib chat end-to-end encrypted, or compare it to Signal;
- promote a language only when the admin switched it on (settings key promoted_languages; missing = English only);
- no price unless the offer gives it (handled by the writer and the explainer's amount check).
"""
import re
from sqlalchemy import select

E2E = re.compile(r"end[\s-]*to[\s-]*end|e2ee|encrypted like signal|signal[- ]level|as secure as signal|fully encrypted chats?", re.I)


def promoted(eng):
    from backend.app import db
    try:
        with eng.connect() as c:
            v = c.execute(select(db.settings.c.value).where(db.settings.c.key == "promoted_languages")).scalar()
    except Exception:
        v = None
    return [str(x) for x in v] if isinstance(v, list) and v else ["English"]


def broken(text, langs=None):
    """The first rule the text breaks, or None. langs = the switched-on languages (None = skip the language check)."""
    t = text or ""
    if E2E.search(t):
        return "calls the chat end-to-end encrypted"
    if langs is not None:
        from server.trends import LANGS
        on = {l.lower() for l in langs}
        for name in LANGS:
            if name.lower() not in on and re.search(rf"\b{re.escape(name)}\b", t, re.I):
                return f"promotes {name}, which is not switched on"
    return None
