"""Company documents: turn one JSON record into readable text, and search all of them.

The index is keyword-only (SQLite FTS5) and holds no copy of the text, so it needs no
graphics card and no paid calls. The text is read from the original file when needed."""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from urllib.parse import quote as urlquote

from . import config

_SKIP = {"title_field_name", "content_field_names", "dataset_doc_uuid"}
_STOP = set("a an and are as at be by can did do does for from has have how in into is it its may must of on or "
            "our redwood that the their this to was were what when which will with would".split())


def as_text(raw: str) -> tuple[str, str]:
    """(title, text) of one record. Every field is kept as 'field: value'."""
    d = json.loads(raw)
    title = str(d.get(d.get("title_field_name") or "title") or d.get("company_name") or "")
    out = []
    for k, v in d.items():
        if k in _SKIP or v in (None, "", [], {}):
            continue
        if isinstance(v, list):
            v = "\n".join("- " + (x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)) for x in v)
            out.append(f"{k}:\n{v}")
        else:
            out.append(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}")
    text = "\n".join(out).replace("\\n", "\n").replace('\\"', '"').replace("\\t", " ")
    return title, text


def safe_path(doc_id: str) -> Path:
    """The file behind a document id. Refuses anything outside the document folder."""
    root = config.COMPANY_ROOT.resolve()
    p = (root / (doc_id + ".json")).resolve()
    if not p.is_relative_to(root) or not p.is_file():
        raise KeyError(f"no such document: {doc_id}")
    return p


def read(doc_id: str) -> tuple[str, str]:
    return as_text(safe_path(doc_id).read_text(encoding="utf-8"))


def url(doc_id: str) -> str:
    return config.COMPANY_URL + urlquote(doc_id + ".json")


def _terms(query: str) -> list[str]:
    words = re.findall(r"[A-Za-z0-9]+", query)
    return [w for w in words if len(w) > 1 and w.lower() not in _STOP][:12]


def search(query: str, source: str | None = None, limit: int = 8) -> list[dict]:
    """Best matches. Tries all words first, then any word, so one odd word can't hide everything."""
    terms = _terms(query)
    if not terms:
        return []
    db = sqlite3.connect(config.COMPANY_INDEX.resolve().as_uri() + "?mode=ro", uri=True)
    found: dict[str, dict] = {}
    try:
        for joiner in (" AND ", " OR "):
            match = joiner.join(f'"{t}"' for t in terms)
            sql = ("SELECT d.doc_id, d.title FROM docs JOIN names d ON d.rowid = docs.rowid "
                   "WHERE docs MATCH ? " + ("AND d.source = ? " if source else "") +
                   "ORDER BY bm25(docs, 6.0, 1.0) LIMIT ?")
            args = [match] + ([source] if source else []) + [limit]
            for doc_id, title in db.execute(sql, args):
                found.setdefault(doc_id, {"id": doc_id, "title": title})
            if len(found) >= limit:
                break
    finally:
        db.close()
    hits = list(found.values())[:limit]
    for h in hits:
        h["passage"] = passages(read(h["id"])[1], terms, 1, 360)[0]
    return hits


def account(name: str) -> str | None:
    """The customer record whose title is exactly this name, if Redwood has one."""
    db = sqlite3.connect(config.COMPANY_INDEX.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        match = " AND ".join(f'"{t}"' for t in _terms(name))
        row = match and db.execute("SELECT d.doc_id FROM docs JOIN names d ON d.rowid = docs.rowid WHERE docs MATCH ? AND d.source = 'hubspot' "
                                   "AND lower(d.title) = lower(?) LIMIT 1", ("title: (" + match + ")", name)).fetchone()
    finally:
        db.close()
    return row[0] if row else None


def passages(text: str, terms: list[str], count: int = 3, size: int = 1200) -> list[str]:
    """The stretches of a document that mention the most different search words."""
    if len(text) <= size:
        return [text]
    low, words = text.lower(), {t.lower() for t in terms}
    step = size // 2
    scored = sorted(((-len([w for w in words if w in low[i:i + size]]), i) for i in range(0, len(text), step)))
    picked: list[int] = []
    for _, i in scored:
        if all(abs(i - j) >= size for j in picked):
            picked.append(i)
        if len(picked) == count:
            break
    return [text[i:i + size].strip() for i in sorted(picked)]
