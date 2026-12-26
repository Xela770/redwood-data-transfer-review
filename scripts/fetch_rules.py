"""Download the official rules, split them by section, and check every hard limit against its text.
Usage: python scripts/fetch_rules.py"""
import gzip
import html
import json
import re
import sys
import urllib.request
from datetime import date
from pathlib import Path
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from transfer_review import config
from transfer_review.sources import has_quote

ECFR = "https://www.ecfr.gov/api/versioner/v1"
EU_FILES = "https://publications.europa.eu/resource/celex/"   # the EU's download service for the same official text
US_PARTS = [("28", "202", "US bulk data rule"), ("45", "160", "US HIPAA rules"), ("45", "164", "US HIPAA rules")]
EU_LAWS = [("32016R0679", "gdpr", "EU data protection law (GDPR)"), ("32021D0914", "scc", "EU standard contract clauses"),
           ("32023D1795", "dpf", "EU decision on the US Data Privacy Framework"), ("32019D0419", "japan", "EU decision on Japan"), ("32022D0254", "korea", "EU decision on South Korea")]


class SecureRedirect(urllib.request.HTTPRedirectHandler):
    """The EU service redirects to a plain http address; ask for the same page over https."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, newurl.replace("http://", "https://", 1))


urllib.request.install_opener(urllib.request.build_opener(SecureRedirect))


def get(url: str, **headers) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "transfer-review-rule-reader", "Accept-Encoding": "gzip", **headers})
    with urllib.request.urlopen(req, timeout=60) as r:
        body = r.read()
        return gzip.decompress(body) if r.headers.get("Content-Encoding") == "gzip" else body


def clean(node) -> str:
    """Text of an XML element, one line per paragraph."""
    lines = [re.sub(r"\s+", " ", "".join(p.itertext())).strip() for p in node.iter() if p.tag in ("P", "FP", "HD1", "HD2", "HD3", "TD", "TH")]
    return "\n".join(x for x in lines if x)


def us_part(title: str, part: str, law: str) -> list[dict]:
    dates = {t["number"]: t["up_to_date_as_of"] for t in json.loads(get(f"{ECFR}/titles.json"))["titles"]}
    day = dates[int(title)]
    root = ElementTree.fromstring(get(f"{ECFR}/full/{day}/title-{title}.xml?part={part}"))
    rows = []
    for sec in root.iter("DIV8"):
        num = sec.get("N").replace("§", "").strip()
        head = re.sub(r"\s+", " ", "".join(sec.find("HEAD").itertext())).strip()
        rows.append({"id": f"{title}cfr{num}", "law": f"{law}, {title} CFR {num}", "title": head, "text": clean(sec),
                     "url": f"https://www.ecfr.gov/on/{day}/title-{title}/section-{num}", "as_of": day})
    return rows


def eu_law(celex: str, short: str, law: str) -> list[dict]:
    raw = get(EU_FILES + celex, **{"Accept": "application/xhtml+xml", "Accept-Language": "eng"}).decode("utf-8")
    raw = re.sub(r"(?s)<(script|style).*?</\1>", "", raw)
    text = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"(?i)</(p|div|td|tr|table)>|<br[^>]*>", "\n", raw)))
    text = re.sub(r"\n\s*\n+", "\n", re.sub(r"[ \t\u00a0]+", " ", text))
    page = f"https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:{celex}"
    heads = list(re.finditer(r"(?m)^ ?(Article|Clause) (\d+)\s*$", text))
    rows = [{"id": f"{short}-intro", "law": law, "title": f"{law}: opening text", "text": text[:heads[0].start()].strip(), "url": page, "as_of": str(date.today())}]
    seen = set()
    for h, nxt in zip(heads, heads[1:] + [None]):
        body = text[h.end():nxt.start() if nxt else len(text)].strip()
        key = f"{short}-{h[1].lower()}{h[2]}"
        if key in seen or len(body) < 40:
            continue
        seen.add(key)
        first = body.split("\n")[0].strip()              # some articles have no heading, only their text
        rows.append({"id": key, "law": f"{law}, {h[1]} {h[2]}", "title": first if len(first) <= 120 else f"{law}, {h[1]} {h[2]}", "text": body, "url": page, "as_of": str(date.today())})
    return rows


def check_limits(rows: list[dict]) -> list[str]:
    """Every hard limit names a section and quotes it. The quote must really be there."""
    text, bad = {f"rule:{r['id']}": r["text"] for r in rows}, []

    def walk(node, path):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "quote" or k.endswith("_quote"):
                    src = node.get("source" if k == "quote" else k[:-5] + "source") or parent_source[-1]
                    if not has_quote(text.get(src, ""), v):
                        bad.append(f"{path}{k}: not found in {src}: {v!r}")
                else:
                    if isinstance(v, dict) and node.get("source"):
                        parent_source.append(node["source"])
                    walk(v, f"{path}{k}.")
    parent_source = [""]
    walk(json.loads((config.RULES_DIR / "limits.json").read_text(encoding="utf-8")), "")
    return bad


def main():
    rows = [r for p in US_PARTS for r in us_part(*p)] + [r for p in EU_LAWS for r in eu_law(*p)]
    config.RULES_DIR.mkdir(exist_ok=True)
    (config.RULES_DIR / "sections.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    print(len(rows), "sections saved")
    bad = check_limits(rows)
    print("\n".join(bad) or "every hard limit matches its source text")
    sys.exit(bool(bad))


if __name__ == "__main__":
    main()
