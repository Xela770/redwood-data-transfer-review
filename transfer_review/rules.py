"""The official rules, stored section by section with the address each was read from."""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from functools import lru_cache

from . import config

_WORD = re.compile(r"[a-z0-9]+")


@lru_cache(maxsize=1)
def sections() -> dict[str, dict]:
    path = config.RULES_DIR / "sections.jsonl"
    if not path.is_file():
        raise RuntimeError("The rules are not loaded yet. Run: python scripts/fetch_rules.py")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return {r["id"]: r for r in rows}


@lru_cache(maxsize=1)
def limits() -> dict:
    """Head counts and country lists used by plain code. Each carries the quote it came from."""
    return json.loads((config.RULES_DIR / "limits.json").read_text(encoding="utf-8"))


def _stem(w: str) -> str:
    return re.sub(r"(ing|ed|es|s)$", "", w) if len(w) > 4 else w


@lru_cache(maxsize=1)
def _index():
    docs = {k: Counter(_stem(w) for w in _WORD.findall((v["title"] + " " + v["title"] + " " + v["text"]).lower()))
            for k, v in sections().items()}
    df = Counter(w for c in docs.values() for w in c)
    avg = sum(sum(c.values()) for c in docs.values()) / max(1, len(docs))
    return docs, df, avg


def search(query: str, limit: int = 8) -> list[dict]:
    docs, df, avg = _index()
    words = {_stem(w) for w in _WORD.findall(query.lower())}
    scores = []
    for k, c in docs.items():
        size, s = sum(c.values()), 0.0
        for w in words:
            if c[w]:
                idf = math.log(1 + (len(docs) - df[w] + 0.5) / (df[w] + 0.5))
                s += idf * c[w] * 2.2 / (c[w] + 1.2 * (0.25 + 0.75 * size / avg))
        if s:
            scores.append((s, k))
    return [{"id": k, "title": sections()[k]["title"], "law": sections()[k]["law"]}
            for _, k in sorted(scores, reverse=True)[:limit]]
