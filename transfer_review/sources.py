"""One address book for everything a ruling may cite. Each source has text and a web link."""
from __future__ import annotations

import csv
import re
import unicodedata
from functools import lru_cache
from urllib.parse import quote as urlquote

from . import config, documents, rules

TRAFFIC_PAGE = "https://github.com/Azure/AzurePublicDataset/blob/master/AzureLLMInferenceDataset2024.md"
FLAW_PAGE = "https://nvd.nist.gov/vuln/detail/"


@lru_cache(maxsize=1)
def flaws() -> list[dict]:
    with open(config.FLAWS_CSV, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def flaw_text(r: dict) -> str:
    return (f"{r['cveID']}: {r['vulnerabilityName']}\nVendor: {r['vendorProject']}\nProduct: {r['product']}\n"
            f"Added to the exploited list: {r['dateAdded']}\n{r['shortDescription']}\n"
            f"Required action: {r['requiredAction']}\nFederal due date: {r['dueDate']}")


def get(source_id: str, form: dict | None = None) -> dict:
    """{'id','kind','title','text','url'}; KeyError if there is no such source."""
    kind, _, key = source_id.partition(":")
    if kind == "company":
        title, text = documents.read(key)
        return {"id": source_id, "kind": "Redwood document", "title": title or key, "text": text, "url": documents.url(key)}
    if kind == "rule" and key in rules.sections():
        r = rules.sections()[key]
        return {"id": source_id, "kind": r["law"], "title": r["title"], "text": r["text"], "url": r["url"]}
    if kind == "flaw":
        for r in flaws():
            if r["cveID"] == key:
                return {"id": source_id, "kind": "US list of exploited software flaws", "title": r["vulnerabilityName"],
                        "text": flaw_text(r), "url": FLAW_PAGE + key}
    if kind == "calc" and form and form["kind"] == "capacity" and key.startswith("capacity@"):
        from . import checker
        c = checker.capacity(form, float(key.split("@")[1]))
        rows = "\n".join(f"{t['hour']:02d}:00 UTC  pool {t['busy_share']:.0%} busy  room for {t['room']:,} tokens  {t['used']:,} done" for t in c["table"])
        return {"id": source_id, "kind": "Capacity arithmetic on public traffic data", "title": "Capacity arithmetic",
                "text": c["finding"] + "\n\n" + rows, "url": TRAFFIC_PAGE}
    if source_id == "partnership:overview":
        return {"id": source_id, "kind": "Partnership description", "title": "The drug side-effect research partnership",
                "text": (config.REQUESTS / "partnership.md").read_text(encoding="utf-8"), "url": "/partnership"}
    if kind == "form" and form and key == form["id"]:
        return {"id": source_id, "kind": "Request form", "title": form["title"], "text": form_text(form),
                "url": f"/requests/{key}/form"}
    raise KeyError(f"no such source: {source_id}")


def form_text(form: dict) -> str:
    """The request exactly as submitted, as readable lines."""
    out = []

    def walk(prefix, v):
        if isinstance(v, dict):
            for k, x in v.items():
                walk(f"{prefix}{k.replace('_', ' ')} > ", x)
        elif isinstance(v, list) and any(isinstance(x, dict) for x in v):
            for i, x in enumerate(v, 1):
                walk(f"{prefix.removesuffix(' > ')} {i} > ", x)
        else:
            shown = "; ".join(map(str, v)) if isinstance(v, list) else ("yes" if v else "no") if isinstance(v, bool) else v
            out.append(f"{prefix.removesuffix(' > ')}: {shown}")
    walk("", form)
    return "\n".join(out)


_TABLE = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2010": "-", "\u2011": "-",
                        "\u2013": "-", "\u2014": "-", "\u00a0": " "})


def normal(s: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", s).translate(_TABLE)).strip().lower()


def has_quote(text: str, quote: str) -> bool:
    """True only if the quote appears word for word (ignoring spacing, quote marks and capitals)."""
    q = normal(quote)
    return len(q) >= 12 and q in normal(text)


_ANY = {"'": "['\u2018\u2019]", '"': '["\u201c\u201d]', "-": "[-\u2010\u2011\u2013\u2014]"}


def find_quote(text: str, quote: str) -> tuple[int, int] | None:
    """Where a saved quote sits in the original text, for highlighting."""
    words = unicodedata.normalize("NFKC", quote).translate(_TABLE).split()
    m = re.search(r"\s+".join("".join(_ANY.get(c, re.escape(c)) for c in w) for w in words), text, re.I)
    return m.span() if m else None


def link(source: dict, quote: str) -> str:
    """The web address to cite. For the law sites it also asks the browser to jump to the quote."""
    if source["id"].startswith("rule:"):
        return source["url"] + "#:~:text=" + urlquote(" ".join(quote.split("\n")[0].split()[:10]), safe="").replace("-", "%2D")
    return source["url"]
