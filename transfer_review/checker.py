"""Plain code for anything with a hard line: head counts, country lists, arithmetic, name matches.

It never decides a request. It reports facts, each with the source it relies on, and at the end
it compares the drafted answer with those facts and flags anything that needs a second look."""
from __future__ import annotations

import csv
import re
from datetime import datetime

from . import config, rules, sources


def _fact(finding: str, source: str, quote: str, effect: str) -> dict:
    return {"finding": finding, "source": source, "quote": quote, "effect": effect}


def _limit(name: str) -> dict:
    return rules.limits()[name]


def laws(form: dict) -> list[dict]:
    """The bodies of law this kind of data always touches. It says where to look, never what the answer is."""
    if form["kind"] != "sharing" or form["data"]["identifiability"] in ("public", "aggregate"):
        return []
    out = []
    if "US" in form["data"]["subjects_from"]:
        out.append({"name": "US health privacy rules (HIPAA)", "prefix": "rule:45cfr", "start": "45cfr164.502, 45cfr164.512 and 45cfr164.514"})
        out.append({"name": "US bulk data rule", "prefix": "rule:28cfr202", "start": "28cfr202.205, 28cfr202.206 and 28cfr202.214"})
    if "EU" in form["data"]["subjects_from"]:
        out.append({"name": "EU data protection law (GDPR)", "prefix": "rule:gdpr", "start": "gdpr-article9, gdpr-article44 and gdpr-article46"})
    return out


def sharing(form: dict) -> list[dict]:
    d, to = form["data"], form["recipient"]
    facts: list[dict] = []
    personal = d["identifiability"] not in ("public", "aggregate")
    people, category = int(d.get("people") or 0), d.get("category", "personal_health")
    places = {to["country"], *form.get("processing", {}).get("countries", [])}
    if not personal:
        lim = _limit("us_bulk")
        for p in sorted(places & set(lim["countries"])):
            facts.append(_fact(f"{p} is a listed country of concern under the US bulk data rule. Check whether this data falls under that rule at all.",
                               lim["countries_source"], lim["countries_quote"], "check"))
        facts.append(_fact(f"The form describes this data as {d['identifiability']}, not records about individual people. "
                           "Confirm that before relying on it.", f"form:{form['id']}", f"identifiability: {d['identifiability']}", "check"))
    if personal and "US" in d["subjects_from"]:
        lim = _limit("us_bulk")
        t = lim["thresholds"][category]
        over = people > t["people"]
        facts.append(_fact(f"{people:,} US people is {'over' if over else 'not over'} the bulk limit of {t['people']:,} for "
                           f"{category.replace('_', ' ')} data.", lim["source"], t["quote"], "applies" if over else "clear"))
        listed = sorted(places & set(lim["countries"]))
        if over and listed:
            facts.append(_fact(f"{', '.join(listed)} is a listed country of concern, so the bulk data rule is in play. Whether it "
                               "blocks this request depends on the kind of deal: read sections 202.214, 202.301, 202.401, 202.510 "
                               "and 202.511.", lim["countries_source"], lim["countries_quote"], "restricts"))
        elif over and places - {"US"}:
            facts.append(_fact("The recipient is outside the US but not in a listed country. If this is a commercial deal, "
                               "section 202.302 asks for a contract term against passing the data on.",
                               lim["onward_source"], lim["onward_quote"], "check"))
    if personal and "EU" in d["subjects_from"]:
        adq = _limit("eu_approved")
        outside = sorted(p for p in places if p not in adq["eea"])
        if not outside:
            facts.append(_fact("Every place named on the form is inside the European Economic Area, so the form shows no transfer "
                               "out of Europe.", f"form:{form['id']}", f"recipient > country: {to['country']}", "clear"))
        for p in outside:
            if p in adq["approved"]:
                a = adq["approved"][p]
                facts.append(_fact(f"{p} is on the EU's approved list" + (f", limited to {a['scope']}." if a.get("scope") else "."),
                                   a.get("source", adq["source"]), a["quote"], "check" if a.get("scope") else "clear"))
            elif p in adq["other_approved"]:
                facts.append(_fact(f"The EU has approved {p}, but that decision is not in this library. Check its limits before relying on it.",
                                   adq["source"], adq["quote"], "check"))
            else:
                facts.append(_fact(f"{p} is not on the EU's approved list, so the transfer needs another legal basis such as "
                                   "Article 46 safeguards.", adq["fallback_source"], adq["fallback_quote"], "restricts"))
    return facts


def traffic_shape() -> list[float]:
    """Share of the weekly peak used in each hour of the day (UTC), at its busiest across the week."""
    with open(config.TRAFFIC_CSV, newline="") as f:
        rows = [(r["hour_utc"], int(r["tokens_in"]) + int(r["tokens_out"])) for r in csv.DictReader(f)]
    peak = max(t for _, t in rows)
    return [max(t for h, t in rows if int(h[11:13]) == i) / peak for i in range(24)]


def capacity(form: dict, reserve_percent: float) -> dict:
    """Can the job finish on time in the room left over? The hourly pattern is Microsoft's real
    traffic; applying it to Redwood is an assumption, and every result says so. The share that must
    stay free is not on the form: the investigator has to find it in Redwood's own policy."""
    if not 0 <= reserve_percent <= 90:
        raise ValueError("reserve_percent must be between 0 and 90")
    c = form["capacity"]
    shape, start = traffic_shape(), datetime.fromisoformat(c["start_utc"].replace("Z", "+00:00"))
    left, hours, table = float(c["job_tokens"]), None, []
    for i in range(int(c["deadline_hours"])):
        busy = c["committed_share_at_peak"] * shape[(start.hour + i) % 24]
        room = max(0.0, 1 - reserve_percent / 100 - busy) * c["pool_tokens_per_hour"]
        used = min(room, left)
        left -= used
        table.append({"hour": (start.hour + i) % 24, "busy_share": round(busy, 3), "room": round(room), "used": round(used)})
        if left <= 0:
            hours = i + 1
            break
    done = round(100 * (1 - left / float(c["job_tokens"])), 1)
    finding = (f"With {reserve_percent:g}% kept free, the job fits: it finishes in hour {hours} of {c['deadline_hours']}." if hours else
               f"With {reserve_percent:g}% kept free, the job does not fit: only {done}% is done by the {c['deadline_hours']}-hour deadline.")
    return {"fits": hours is not None, "finding": finding + " This assumes Redwood's daily pattern looks like Microsoft's public "
            "traffic record.", "hours": hours, "percent_done": done, "table": table, "source_url": sources.TRAFFIC_PAGE}


def software(name: str) -> list[dict]:
    """Known exploited flaws whose vendor or product matches every word of the name."""
    words = [w for w in re.findall(r"[a-z0-9]+", name.lower()) if w not in ("server", "software", "inc")]
    if not words:
        return []
    hits = [r for r in sources.flaws()
            if all(w in re.findall(r"[a-z0-9]+", (r["vendorProject"] + " " + r["product"]).lower()) for w in words)]
    return sorted(hits, key=lambda r: r["dateAdded"], reverse=True)


def second_look(form: dict, ruling: dict, facts: list[dict]) -> list[str]:
    """Reasons a person should look harder at this draft."""
    flags = []
    ans = ruling["answer"]
    used = {e["source"] for r in ruling["reasons"] + ruling.get("conditions", []) for e in r["evidence"]}
    if ans == "yes" and any(f["effect"] == "restricts" for f in facts):
        flags.append("The answer is an unconditional yes, but a hard limit restricts this request.")
    if ans == "no" and facts and all(f["effect"] == "clear" for f in facts) and not any(s.startswith("company:") for s in used):
        flags.append("The answer is no, but no hard limit was hit and no Redwood document is cited.")
    if form["kind"] == "sharing" and ans != "no" and not any(s.startswith("rule:") for s in used):
        flags.append("No official rule is cited.")
    if ans != "no":
        for law in laws(form):
            if not any(s.startswith(law["prefix"]) for s in used):
                flags.append(f"This data falls under the {law['name']}, but the ruling cites none of it.")
    if form["kind"] == "capacity":
        sums = [capacity(form, float(s.split("@")[1])) for s in used if s.startswith("calc:capacity@")]
        if not sums:
            flags.append("The capacity arithmetic is not cited.")
        elif ans == "yes" and not all(c["fits"] for c in sums):
            flags.append("The answer is yes, but the arithmetic says the job misses its deadline.")
        elif ans == "no" and all(c["fits"] for c in sums):
            flags.append("The answer is no, but the arithmetic says the job fits.")
    if ruling.get("missing") and ans != "no":
        flags.append("The answer lets this go ahead, but the investigator says information is missing.")
    return flags
