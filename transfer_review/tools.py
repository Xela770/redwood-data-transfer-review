"""Everything the investigator may do, bound to ONE request.

There is no tool that approves, sends, changes or deletes anything. Tools that a request type
does not need are not offered and are refused if called anyway. Every call is logged."""
from __future__ import annotations

import json
import re
from typing import Any, Callable

from . import checker, documents, rules, sources

READ_SIZE = 4500
SOURCES = ("confluence", "jira", "slack", "gmail", "google_drive", "hubspot", "fireflies", "github", "linear")


WRITING_UP = ("check_limits", "check_capacity", "check_software", "save_evidence", "submit_ruling")    # still open near the step limit


class Refused(Exception):
    """The call was not carried out. The message says what to do instead."""


def _s(desc: str, **kw) -> dict:
    return {"type": "string", "description": desc, **kw}


def _obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required if required is not None else list(props)}


_POINT = _obj({"text": _s("One plain sentence that makes one claim, no more than the quotes show. Put your reasoning in the summary."),
               "evidence": {"type": "array", "items": {"type": "integer"}, "description": "Evidence numbers from save_evidence."}})
_STRINGS = {"type": "array", "items": {"type": "string"}}
ALL = ("sharing", "capacity", "security")

SPECS: dict[str, dict] = {
    "search_company": {"kinds": ALL, "description": "Search Redwood's 512,000 internal documents by keyword. Returns ids and one passage each. "
                       "Use 3 to 6 plain words. Wiki pages (source 'confluence') hold policy; emails, chats and calls show what people said.",
                       "schema": _obj({"query": _s("3 to 6 plain words."), "source": _s("Optional: look in one place only.", enum=list(SOURCES))}, ["query"])},
    "read_company": {"kinds": ALL, "description": "Read one Redwood document. Long ones come in parts; give 'about' to see the most relevant stretches first.",
                     "schema": _obj({"doc_id": _s("Id from search_company, without the 'company:' prefix."), "about": _s("Optional words to look for."),
                                     "part": {"type": "integer", "description": "Optional part number, from 1."}}, ["doc_id"])},
    "search_rules": {"kinds": ALL, "description": "Search the official US and EU rules by keyword. Returns section ids and titles.",
                     "schema": _obj({"query": _s("Plain words.")})},
    "read_rule": {"kinds": ALL, "description": "Read one section of an official rule.",
                  "schema": _obj({"rule_id": _s("Id from search_rules, without the 'rule:' prefix."), "about": _s("Optional words to look for."),
                                  "part": {"type": "integer", "description": "Optional part number, from 1."}}, ["rule_id"])},
    "check_limits": {"kinds": ("sharing",), "description": "Exact code check of this request against head-count limits and country lists. Take these results as correct.",
                     "schema": _obj({})},
    "check_capacity": {"kinds": ("capacity",), "description": "Exact arithmetic: does this job fit in the room left before its deadline? "
                       "First find in Redwood's documents what share of this pool must stay free.",
                       "schema": _obj({"reserve_percent": {"type": "number", "description": "Share that must stay free, from a Redwood document, for example 20."}})},
    "check_software": {"kinds": ("security",), "description": "Look up a product in the US government's list of software flaws known to be under attack.",
                       "schema": _obj({"product": _s("Product name, for example 'Grafana'.")})},
    "save_evidence": {"kinds": ALL, "description": "Keep one exact quote for the ruling. The quote must be copied word for word from the source, or it is refused. "
                      "Source ids start with company:, rule:, flaw:, calc:, partnership: or form:. Saved evidence stays in view; older reading does not.",
                      "schema": _obj({"source": _s("For example 'rule:28cfr202.205' or 'company:confluence/...'."),
                                      "quote": _s("One or two sentences, word for word."), "point": _s("What this shows for this request.")})},
    "submit_ruling": {"kinds": ALL, "description": "Hand the finished draft to the human reviewer. The first time, it comes back once for you to check. It does not approve anything.",
                      "schema": _obj({"answer": _s("The ruling.", enum=["yes", "no", "only_if"]),
                                      "summary": _s("Two or three plain sentences a manager can act on."),
                                      "reasons": {"type": "array", "items": _POINT, "description": "Every fact the ruling relies on, each with evidence."},
                                      "conditions": {"type": "array", "items": _POINT, "description": "For only_if: exactly what must be true first, each with evidence."},
                                      "conflicts": {**_STRINGS, "description": "Sources that disagree, and which one you followed and why."},
                                      "missing": {**_STRINGS, "description": "Facts you needed and could not find."},
                                      "would_change_it": _s("The one fact that would flip this answer.")},
                                     ["answer", "summary", "reasons", "would_change_it"])},
}


class ToolBox:
    def __init__(self, form: dict, log: Callable[[str, dict], None] | None = None):
        self.form, self.log = form, log or (lambda kind, data: None)
        self.evidence: list[dict] = []
        self.ruling: dict | None = None
        self.draft: dict | None = None  # the first version, waiting for the investigator's own check
        self.salvage: dict | None = None  # the supported part of a refused draft, used only if time runs out
        self.closing = False            # near the step limit: only saving quotes and submitting still work
        self.seen: set[str] = {f"form:{form['id']}", "partnership:overview"}

    def specs(self) -> list[dict]:
        return [{"name": n, "description": s["description"], "input_schema": s["schema"]}
                for n, s in SPECS.items() if self.form["kind"] in s["kinds"]]

    def call(self, name: str, args: dict[str, Any]) -> tuple[str, bool]:
        """(text for the investigator, refused?)"""
        try:
            if name not in SPECS or self.form["kind"] not in SPECS[name]["kinds"]:
                raise Refused(f"'{name}' is not available for this request.")
            if self.ruling:
                raise Refused("The ruling is already submitted.")
            if self.closing and name not in WRITING_UP:
                raise Refused("Lookups are over for this request. Save any last quotes, then submit the ruling.")
            schema = SPECS[name]["schema"]
            unknown = set(args) - set(schema["properties"])
            missing = [r for r in schema["required"] if args.get(r) in (None, "")]
            if unknown or missing:
                raise Refused(f"Unknown fields: {sorted(unknown)}. Missing fields: {missing}.")
            text, refused = getattr(self, "_" + name)(**args), False
        except Refused as e:
            text, refused = f"REFUSED: {e}", True
        except KeyError as e:
            text, refused = f"REFUSED: {e.args[0]}", True
        except (TypeError, ValueError, AttributeError) as e:
            text, refused = f"REFUSED: badly formed input ({e}).", True
        self.log("tool", {"name": name, "input": args, "result": text, "refused": refused})
        return text, refused

    # ---- looking things up ----
    def _search_company(self, query: str, source: str | None = None) -> str:
        if source and source not in SOURCES:
            raise Refused(f"source must be one of {', '.join(SOURCES)}")
        hits = documents.search(query, source, 6)
        return "\n\n".join(f"company:{h['id']}\n{h['title'][:120]}\n...{h['passage']}..." for h in hits) or "Nothing found. Try fewer or different words."

    def _read(self, source_id: str, about: str | None, part: int | None) -> str:
        s = sources.get(source_id, self.form)
        self.seen.add(source_id)
        text, parts = s["text"], max(1, -(-len(s["text"]) // READ_SIZE))
        head = f"{source_id}\n{s['title']}\n"
        if part:
            if not 1 <= int(part) <= parts:
                raise Refused(f"part must be 1 to {parts}")
            return head + f"(part {part} of {parts})\n" + text[(int(part) - 1) * READ_SIZE:int(part) * READ_SIZE]
        if about and parts > 1:
            found = documents.passages(text, re.findall(r"\w{3,}", about), 3, READ_SIZE // 3)
            return head + f"(best matching stretches; the whole is {parts} parts)\n" + "\n[...]\n".join(found)
        return head + f"(part 1 of {parts})\n" + text[:READ_SIZE]

    def _read_company(self, doc_id: str, about: str | None = None, part: int | None = None) -> str:
        return self._read("company:" + doc_id.removeprefix("company:"), about, part)

    def _read_rule(self, rule_id: str, about: str | None = None, part: int | None = None) -> str:
        return self._read("rule:" + rule_id.removeprefix("rule:"), about, part)

    def _search_rules(self, query: str) -> str:
        return "\n".join(f"rule:{h['id']}  {h['law']}: {h['title']}" for h in rules.search(query)) or "Nothing found."

    # ---- exact checks ----
    def _facts_text(self, facts: list[dict]) -> str:
        for f in facts:
            self.seen.add(f["source"])
        return "\n".join(f"- {f['finding']}\n  source: {f['source']}\n  quote: {f['quote']}" for f in facts)

    def _check_limits(self) -> str:
        return self._facts_text(checker.sharing(self.form)) or "No hard limit applies to what is on the form."

    def _check_capacity(self, reserve_percent: float) -> str:
        r, sid = checker.capacity(self.form, float(reserve_percent)), f"calc:capacity@{float(reserve_percent):g}"
        rows = "; ".join(f"{t['hour']:02d}:00 {t['busy_share']:.0%} busy, {t['used']:,} tokens done" for t in r["table"][:24])
        self.seen.add(sid)
        return f"{r['finding']}\nHour by hour (UTC): {rows}\nsource: {sid}\nquote: {r['finding'].split(' This assumes')[0]}"

    def _check_software(self, product: str) -> str:
        hits = checker.software(product)
        if not hits:
            return f"No entry for '{product}'. The list only holds flaws known to be under attack, so this does not prove the product is safe."
        for h in hits[:4]:
            self.seen.add("flaw:" + h["cveID"])
        return (f"{len(hits)} entries, newest first. The list gives no version numbers, so it cannot show whether the version on the form is affected.\n\n" +
                "\n\n".join(f"flaw:{h['cveID']}\n{sources.flaw_text(h)}" for h in hits[:4]))

    # ---- writing it down ----
    def _save_evidence(self, source: str, quote: str, point: str) -> str:
        text = sources.get(source, self.form)["text"]
        if source not in self.seen:
            raise Refused("Read this source before quoting it.")
        if not sources.has_quote(text, quote):
            raise Refused("That quote is not in the source word for word. Copy it exactly, or read the source again.")
        n = len(self.evidence) + 1
        self.evidence.append({"n": n, "source": source, "quote": quote.strip(), "point": point.strip()})
        return f"Saved as evidence {n}."

    def _submit_ruling(self, answer: str, summary: str, reasons: list, would_change_it: str,
                       conditions: list | None = None, conflicts: list | None = None, missing: list | None = None) -> str:
        if answer not in ("yes", "no", "only_if"):
            raise Refused("answer must be yes, no or only_if")
        conditions = conditions or []
        if answer == "only_if" and not conditions:
            raise Refused("only_if needs at least one condition.")
        if answer != "only_if" and conditions:
            raise Refused("Conditions belong to only_if. Either change the answer or remove them.")
        if not reasons:
            raise Refused("Give at least one reason.")
        byn = {e["n"]: e for e in self.evidence}

        def supported(points):
            good = [p for p in points if isinstance(p, dict) and p.get("evidence") and all(n in byn for n in p["evidence"])]
            return [{"text": p["text"], "evidence": [byn[n] for n in p["evidence"]]} for p in good]
        rest = {"answer": answer, "summary": summary, "conflicts": conflicts or [], "missing": missing or [], "would_change_it": would_change_it}
        if supported(reasons) and len(supported(conditions)) == len(conditions):       # a dropped condition would change the answer
            self.salvage = {**rest, "reasons": supported(reasons), "conditions": supported(conditions)}

        def linked(points):
            out = []
            for p in points:
                nums = p.get("evidence") or []
                bad = [n for n in nums if n not in byn]
                if not nums or bad:
                    raise Refused(f"Every reason and condition needs saved evidence. Problem with: {p.get('text', '')[:80]!r} {bad or ''}")
                out.append({"text": p["text"], "evidence": [byn[n] for n in nums]})
            return out
        ruling = {**rest, "reasons": linked(reasons), "conditions": linked(conditions)}
        if self.draft is None:
            self.draft = ruling
            pairs = "\n".join(f"- You say: {p['text']}\n" + "\n".join(f"  Quote {e['n']} ({e['source']}): {e['quote']}" for e in p["evidence"])
                              for p in ruling["reasons"] + ruling["conditions"])
            return ("Not sent yet. Check your draft against its quotes. A reader who sees only the quote must be able to confirm the sentence. "
                    "Facts about this request, such as how many people or whether it is paid, need a quote from the form. "
                    "Where a quote does not show it, cite the right quote, save a better one, soften the sentence or drop it. "
                    "Check that the answer still follows, then call submit_ruling again with the final version.\n" + pairs)
        self.ruling = ruling
        return "Sent to the human reviewer."
