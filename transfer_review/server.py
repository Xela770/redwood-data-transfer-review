"""The review screen. A person reads the draft, follows any citation to its source, and decides.

    python -m transfer_review.server        then open http://127.0.0.1:8790"""
from __future__ import annotations

import asyncio
import csv
import os
from html import escape as e
from pathlib import Path
from urllib.parse import urlencode, urlparse

import uvicorn
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import config, investigator, llm, requests, sources, store

PORT = int(os.environ.get("RTR_PORT", "8790"))
ANSWERS = {"yes": "Yes", "no": "No", "only_if": "Only if"}
KINDS = {"sharing": "Data sharing", "capacity": "Capacity", "security": "Security"}
app = FastAPI(title=config.PRODUCT_NAME, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
_tasks: set[asyncio.Task] = set()


@app.middleware("http")
async def guard(request: Request, call_next):
    """Only this machine's own pages may post, and nothing from outside may run in the page."""
    if request.method == "POST":
        origin = request.headers.get("origin")
        if origin is None or urlparse(origin).netloc != request.headers.get("host"):
            return HTMLResponse("Refused: this form was not sent from the review screen.", status_code=403)
    r = await call_next(request)
    r.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    return r


def page(title: str, body: str, refresh: bool = False, here: str = "") -> HTMLResponse:
    nav = "".join(f'<a href="{u}"{" aria-current=page" if u == here else ""}>{n}</a>' for u, n in (("/", "Requests"), ("/costs", "Cost and speed"), ("/partnership", "The partnership")))
    return HTMLResponse(f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
{'<meta http-equiv="refresh" content="3">' if refresh else ''}<title>{e(title)} | {e(config.PRODUCT_NAME)}</title><link rel="stylesheet" href="/static/app.css"></head>
<body><header class="top"><a class="brand" href="/">{e(config.PRODUCT_NAME)}</a><nav>{nav}</nav></header><main>{body}</main></body></html>""")


def answer_mark(answer: str | None) -> str:
    return f'<span class="mark {answer}">{ANSWERS[answer]}</span>' if answer in ANSWERS else '<span class="mark none">No answer</span>'


def state(run: dict | None) -> tuple[str, str]:
    """(short label, css class) for where a request stands."""
    if not run:
        return "Not investigated", "idle"
    d = store.latest_decision(run["id"])
    if d:
        return {"approve": "Approved", "change": "Changed", "reject": "Sent back"}[d["action"]] + " by " + d["reviewer"], "done"
    return {"running": ("Investigating", "live"), "ready": ("Ready for review", "wait"),
            "escalated": ("Needs a closer look", "alert"), "failed": ("Did not finish", "alert")}[run["status"]]


def _form(request_id: str) -> dict:
    try:
        return requests.get(request_id)
    except KeyError:
        raise HTTPException(404, "No such request") from None


@app.get("/")
def home():
    rows = []
    for f in requests.load_all().values():
        past = store.runs(f["id"])
        run = past[0] if past else None
        label, css = state(run)
        d = store.latest_decision(run["id"]) if run else None
        ans = (d or {}).get("final_answer") or ((run or {}).get("ruling") or {}).get("answer")
        rows.append(f'<tr><td><a href="/requests/{e(f["id"])}">{e(f["title"])}</a><small>{e(f["id"])}</small></td><td>{KINDS[f["kind"]]}</td>'
                    f'<td>{answer_mark(ans) if ans else ""}</td><td><span class="state {css}">{e(label)}</span></td></tr>')
    return page("Requests", '<h1>Requests</h1><div class="scroll"><table><thead><tr><th>Request</th><th>Type</th><th>Answer</th><th>Status</th></tr></thead><tbody>'
                + "".join(rows) + "</tbody></table></div>", here="/")


def _cited(ruling: dict) -> dict[int, dict]:
    return {ev["n"]: ev for p in ruling["reasons"] + ruling["conditions"] for ev in p["evidence"]}


def _source(ev: dict, form: dict) -> dict:
    try:
        s = sources.get(ev["source"], form)
        return {**s, "href": sources.link(s, ev["quote"])}
    except (KeyError, RuntimeError):
        return {"id": ev["source"], "kind": "Source not found on this machine", "title": ev["source"], "href": ""}


def _anchor(s: dict, inner: str, cls: str = "") -> str:
    if urlparse(s["href"]).scheme not in ("https", "") or not s["href"]:
        return f"<span>{inner}</span>"
    out = ' target="_blank" rel="noopener noreferrer"' if s["href"].startswith("https") else ""
    return f'<a class="{cls}" href="{e(s["href"])}"{out}>{inner}</a>'


def _points(points: list[dict], src: dict[int, dict]) -> str:
    items = []
    for p in points:
        links = " ".join(_anchor(src[ev["n"]], f'<span class="sr">Source </span>{ev["n"]}', "cite") for ev in p["evidence"])
        items.append(f"<li>{e(p['text'])} {links}</li>")
    return "<ul class=points>" + "".join(items) + "</ul>"


def _plain(title: str, items: list[str]) -> str:
    return f"<h3>{title}</h3><ul class=points>" + "".join(f"<li>{e(str(i))}</li>" for i in items) + "</ul>" if items else ""


def _ruling(run: dict, form: dict) -> str:
    r = run["ruling"]
    warn = "".join(f"<li>{e(f)}</li>" for f in run["flags"])
    warn = f'<div class="notice"><strong>Look closer before you decide</strong><ul>{warn}</ul></div>' if warn else ""
    if run["note"]:
        warn += f'<div class="notice"><strong>{e(run["note"])}</strong></div>'
    if not r:
        return warn
    cited = _cited(r)
    src = {n: _source(ev, form) for n, ev in cited.items()}
    cards = "".join(f'<li id="s{n}"><span class="num">{n}</span><div><small>{e(src[n]["kind"])}</small>{_anchor(src[n], e(src[n]["title"]), "title")}'
                    f'<blockquote>{e(ev["quote"])}</blockquote><a class="ctx" href="/source?{e(urlencode({"run": run["id"], "n": n}))}">See the quote in its full text</a></div></li>'
                    for n, ev in sorted(cited.items()))
    return f"""{warn}<div class="split"><section class="ruling"><p class="eyebrow">Drafted answer</p><div class="big">{answer_mark(r["answer"])}</div>
<p class="lead">{e(r["summary"])}</p>{"<h3>Conditions</h3>" + _points(r["conditions"], src) if r["conditions"] else ""}
<h3>Why</h3>{_points(r["reasons"], src)}{_plain("Where sources disagree", r["conflicts"])}{_plain("Not found", r["missing"])}
<h3>What would change this answer</h3><p>{e(r["would_change_it"])}</p></section>
<aside><h2>Sources</h2><ol class="sources">{cards}</ol></aside></div>"""


def _decision(run: dict) -> str:
    d = store.latest_decision(run["id"])
    if d:
        what = {"approve": "approved the draft", "change": f"changed the answer to {ANSWERS.get(d['final_answer'], '')}", "reject": "sent it back"}[d["action"]]
        return f'<section class="decision"><h2>Decision</h2><p><strong>{e(d["reviewer"])}</strong> {what} on {e(d["at"][:10])}.</p>{"<p>" + e(d["note"]) + "</p>" if d["note"] else ""}</section>'
    if run["status"] not in ("ready", "escalated"):
        return ""
    approve = '<button name="action" value="approve" class="main">Approve this answer</button>' if run["ruling"] else ""
    options = "".join(f'<option value="{k}">{v}</option>' for k, v in ANSWERS.items())
    return f"""<section class="decision"><h2>Your decision</h2><form method="post" action="/runs/{run["id"]}/decide">
<label>Your name<input name="reviewer" required maxlength="80" autocomplete="name"></label>
<label>Reason <span class="hint">needed to change the answer or send it back</span><textarea name="note" rows="3" maxlength="2000"></textarea></label>
<div class="actions">{approve}<span class="group"><label class="inline"><span class="sr">New answer</span><select name="final_answer">{options}</select></label>
<button name="action" value="change">Change the answer</button></span><button name="action" value="reject">Send back</button></div></form></section>"""


def _steps(run: dict) -> str:
    rows = []
    for ev in store.events(run["id"]):
        d = ev["data"]
        if ev["kind"] == "step":
            rows.append(f'<li class="think"><b>Step {d["n"]}</b> <small>{d["tokens_in"]:,} tokens read, ${d["cost_usd"]:.4f}, {d["ms"] / 1000:.1f}s</small>{"<p>" + e(d["text"]) + "</p>" if d["text"] else ""}</li>')
        elif ev["kind"] == "tool":
            args = ", ".join(f"{k}: {v}" for k, v in d["input"].items() if isinstance(v, (str, int, float)))
            rows.append(f'<li class="{"refused" if d["refused"] else ""}"><details><summary>{e(d["name"].replace("_", " "))} <small>{e(args[:180])}{" (refused)" if d["refused"] else ""}</small></summary><pre>{e(d["result"])}</pre></details></li>')
        else:
            rows.append(f'<li class="refused">{e(str(d.get("message", "")))}</li>')
    return f'<details class="trail"{" open" if run["status"] == "running" else ""}><summary>Every step it took ({len(rows)})</summary><ol>{"".join(rows)}</ol></details>'


def _models() -> list[str]:
    with open(llm._catalog_path(), newline="", encoding="utf-8-sig") as f:
        return [r["ref"] for r in csv.DictReader(f) if "*" not in r["ref"]]


def _start(form: dict, again: bool) -> str:
    chosen = os.environ.get("RTR_MODEL_DEFAULT", "")
    names = ([chosen] if chosen else []) + [m for m in _models() if m != chosen]
    options = "".join(f'<option value="{e(m)}">{e(m)}</option>' for m in names)
    return f"""<form class="start" method="post" action="/requests/{e(form["id"])}/run"><label class="inline">Model <select name="model">{options}</select></label>
<button class="{"" if again else "main"}">{"Investigate again" if again else "Investigate"}</button><span class="hint">Stops at ${config.MAX_COST_USD:.2f}</span></form>"""


@app.get("/requests/{request_id}")
def show(request_id: str, run: int | None = None):
    f = _form(request_id)
    past = store.runs(request_id)
    current = next((r for r in past if r["id"] == run), None) if run else (past[0] if past else None)
    label, css = state(current)
    body = f"""<p class="crumb">{KINDS[f["kind"]]} request {e(f["id"])}</p><h1>{e(f["title"])}</h1><p class="lead">{e(f["summary"])}</p>
<p class="bar"><span class="state {css}">{e(label)}</span><a href="/requests/{e(request_id)}/form">Read the request form</a></p>"""
    if current:
        live = current["status"] == "running"
        body += ("" if live else _ruling(current, f) + _decision(current)) + _steps(current)
        if not live:
            body += f'<p class="hint">{e(current["model"])}: {current["steps"]} steps, {current["seconds"]:.0f} seconds, ${current["cost_usd"]:.4f}</p>'
        if len(past) > 1:
            body += "<p class=hint>Earlier runs: " + " ".join(f'<a href="/requests/{e(request_id)}?run={r["id"]}">{e(r["started"][:16].replace("T", " "))} UTC</a>' for r in past if r["id"] != current["id"]) + "</p>"
    if not current or current["status"] != "running":
        body += _start(f, bool(current))
    return page(f["title"], body, refresh=bool(current and current["status"] == "running"))


@app.post("/requests/{request_id}/run")
async def run_now(request_id: str, model: str = Form(...)):
    _form(request_id)
    try:
        llm.model_info(model)
    except llm.LLMError as err:
        raise HTTPException(400, str(err)) from None
    if any(r["status"] == "running" for r in store.runs(request_id)):
        raise HTTPException(409, "This request is already being investigated.")
    run_id = store.start(request_id, model)
    task = asyncio.create_task(investigator.investigate(request_id, model, run_id))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return RedirectResponse(f"/requests/{request_id}", status_code=303)


@app.post("/runs/{run_id}/decide")
def decide(run_id: int, action: str = Form(...), reviewer: str = Form(""), note: str = Form(""), final_answer: str = Form("")):
    if action not in ("approve", "change", "reject"):
        raise HTTPException(400, "Unknown action")
    try:
        store.decide(run_id, reviewer, action, note, final_answer or None)
    except ValueError as err:
        return page("Not saved", f"<h1>Not saved</h1><p class=lead>{e(str(err))}</p><p>Use your browser's back button to return to the form.</p>")
    return RedirectResponse(f"/requests/{store.run(run_id)['request_id']}?run={run_id}", status_code=303)


def _marked(text: str, quote: str) -> str:
    span = sources.find_quote(text, quote)
    return e(text) if not span else f'{e(text[:span[0]])}<mark id="quote">{e(text[span[0]:span[1]])}</mark>{e(text[span[1]:])}'


@app.get("/source")
def source(run: int, n: int):
    r = store.run(run)
    ev = _cited(r["ruling"]).get(n) if r and r["ruling"] else None
    if not ev:
        raise HTTPException(404, "No such citation")
    s = _source(ev, _form(r["request_id"]))
    if "text" not in s:
        raise HTTPException(404, "This source is not on this machine")
    jump = '<a href="#quote">Jump to the quote</a>'
    outside = _anchor(s, "Open the original")
    return page(s["title"], f"""<p class="crumb">{e(s["kind"])}</p><h1>{e(s["title"])}</h1><p class="bar">{jump}{outside}<a href="/requests/{e(r["request_id"])}?run={run}">Back to the ruling</a></p>
<div class="document">{_marked(s["text"], ev["quote"])}</div>""")


@app.get("/requests/{request_id}/form")
def show_form(request_id: str):
    f = _form(request_id)
    rows = "".join(f"<tr><th>{e(k)}</th><td>{e(v)}</td></tr>" for k, _, v in (line.partition(": ") for line in sources.form_text(f).splitlines()))
    return page("Request form", f'<p class="crumb"><a href="/requests/{e(request_id)}">Back to the request</a></p><h1>Request form {e(request_id)}</h1><div class="scroll"><table class="form">{rows}</table></div>')


@app.get("/partnership")
def partnership():
    title, *paras = sources.get("partnership:overview")["text"].strip().split("\n\n")
    return page("The partnership", f"<h1>{e(title.lstrip('# '))}</h1><div class=prose>" + "".join(f"<p>{e(p)}</p>" for p in paras) + "</div>", here="/partnership")


@app.get("/costs")
def costs():
    groups: dict[str, list[dict]] = {}
    for r in store.runs():
        if r["steps"]:
            groups.setdefault(r["model"], []).append(r)
    if not groups:
        return page("Cost and speed", "<h1>Cost and speed</h1><p class=lead>Nothing has been investigated yet.</p>", here="/costs")
    rows = ""
    for m, rs in sorted(groups.items()):
        n, sec = len(rs), sorted(r["seconds"] for r in rs)
        closer = sum(r["status"] != "ready" for r in rs)
        rows += (f"<tr><td>{e(m)}</td><td>{n}</td><td>{closer}</td><td>{sum(r['steps'] for r in rs) / n:.1f}</td><td>{sec[n // 2]:.0f}s</td>"
                 f"<td>${sum(r['cost_usd'] for r in rs) / n:.4f}</td><td>${sum(r['cost_usd'] for r in rs):.2f}</td></tr>")
    return page("Cost and speed", '<h1>Cost and speed</h1><div class="scroll"><table class="numbers"><thead><tr><th>Model</th><th>Investigations</th><th>Sent for a closer look</th><th>Steps each</th>'
                f"<th>Middle time</th><th>Cost each</th><th>Total</th></tr></thead><tbody>{rows}</tbody></table></div>", here="/costs")


def main():
    store.close_interrupted()
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
