"""Offline tests: no keys, no internet, no cost. A scripted stand-in plays the model.
Run: python -m pytest -q     (tests that need the document library are skipped, with the reason, if it is not here)"""
import asyncio
import json
import os
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import pytest
from fastapi.testclient import TestClient
from mcp import Client

from transfer_review import checker, config, documents, investigator, llm, mcp_server, requests, rules, server, sources, store
from transfer_review.tools import ToolBox

HQ = "hubspot/company-euroguard-health-systems"
needs_library = pytest.mark.skipif(
    not (config.COMPANY_INDEX.is_file() and config.COMPANY_ROOT.is_dir()),
    reason="needs Redwood's document library: clone EnterpriseRAG-Bench, set RTR_COMPANY_DOCS, then run scripts/build_company_index.py (see 'Run it' in the README)")


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RECORDS", tmp_path / "records.sqlite")
    monkeypatch.setattr(config, "MAX_COST_USD", 0.60)      # whatever this machine's own settings say


def play(*turns):
    """A stand-in model that plays fixed turns. Each turn is a list of (tool, input) or a string."""
    sizes, left = [], list(turns)

    def chat(model, *, messages, system, tools, max_tokens):
        sent = len(json.dumps([messages, system, tools], ensure_ascii=False)) // 4       # roughly what a real model counts
        sizes.append(sent + max_tokens)
        turn = left.pop(0) if left else "nothing more to say"
        content = [{"type": "text", "text": turn}] if isinstance(turn, str) else [
            {"type": "tool_use", "id": f"t{len(sizes)}_{i}", "name": n, "input": a} for i, (n, a) in enumerate(turn)]
        return llm.Reply(content, "end_turn", llm.Usage(model, sent, 100, cost_usd=0.01), 5)
    chat.sizes = sizes
    return chat


def go(request_id, *turns):
    last = turns[-1]
    if not isinstance(last, str) and last[-1][0] == "submit_ruling":
        turns = (*turns, [last[-1]])                 # the draft comes back once, so it is sent twice
    chat = play(*turns)
    run = store.run(asyncio.run(investigator.investigate(request_id, "stand-in", chat=chat)))
    return run, chat


GOOD_P2 = [
    [("check_limits", {}), ("read_company", {"doc_id": HQ})],
    [("save_evidence", {"source": "company:" + HQ, "quote": "EU-only data residency (data and logs must stay in EU", "point": "Customer condition"}),
     ("save_evidence", {"source": "rule:dpf-article1", "quote": "organisations in the United States that are included in the 'Data Privacy Framework List'", "point": "Law"})],
    [("submit_ruling", {"answer": "no", "summary": "The customer requires its data to stay in the EU.",
                        "reasons": [{"text": "EuroGuard requires EU-only storage.", "evidence": [1]}, {"text": "The law allows it only for listed companies.", "evidence": [2]}]})]]


# ---- the tools stay locked ----
def test_no_tool_can_approve_send_or_delete():
    for kind_id in ("P1", "P5", "P6"):
        names = {s["name"] for s in ToolBox(requests.get(kind_id)).specs()}
        assert not [n for n in names if re.search("approve|send|delete|write|decide|email", n)]


def test_tools_of_another_request_type_are_refused():
    assert ToolBox(requests.get("P1")).call("check_capacity", {"reserve_percent": 30})[1]
    assert ToolBox(requests.get("P5")).call("check_limits", {})[1]
    assert ToolBox(requests.get("P6")).call("check_software", {"product": "Grafana"})[1] is False


@pytest.mark.parametrize("bad", ["../../../../../etc/passwd", "../README", "/etc/passwd", "confluence/../../../README"])
def test_cannot_read_outside_the_company_folder(bad):
    assert ToolBox(requests.get("P1")).call("read_company", {"doc_id": bad})[1]


def test_cannot_read_another_request():
    assert ToolBox(requests.get("P1")).call("save_evidence", {"source": "form:P4", "quote": "Yearly license fee", "point": "x"})[1]


@needs_library
def test_made_up_quote_and_unread_source_are_refused():
    box = ToolBox(requests.get("P2"))
    ok = {"source": "company:" + HQ, "quote": "EU-only data residency (data and logs must stay in EU", "point": "p"}
    assert "Read this source" in box.call("save_evidence", ok)[0]
    box.call("read_company", {"doc_id": HQ})
    assert "word for word" in box.call("save_evidence", {**ok, "quote": "EU-only data residency is not needed"})[0]
    assert box.call("save_evidence", ok) == ("Saved as evidence 1.", False)


@pytest.mark.parametrize("change", [{"answer": "maybe"}, {"reasons": []}, {"answer": "only_if"}, {"reasons": [{"text": "trust me", "evidence": []}]},
                                    {"reasons": [{"text": "trust me", "evidence": [9]}]}, {"reasons": ["just text"]}, {"approved": True}])
def test_bad_rulings_are_refused(change):
    box = ToolBox(requests.get("P2"))
    box.call("save_evidence", {"source": "form:P2", "quote": "Deleted after 7 days", "point": "p"})
    good = {"answer": "no", "summary": "s", "reasons": [{"text": "r", "evidence": [1]}]}
    assert box.call("submit_ruling", {**good, **change})[1] and box.ruling is None
    assert not box.call("submit_ruling", good)[1] and box.ruling is None
    assert not box.call("submit_ruling", good)[1] and box.ruling["answer"] == "no"


def test_the_mcp_server_gives_the_same_locked_tools():
    async def run():
        async with Client(mcp_server.build(ToolBox(requests.get("P1")))) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            refused = await c.call_tool("check_capacity", {"reserve_percent": 10})
            return names, refused
    names, refused = asyncio.run(run())
    assert "check_limits" in names and "check_capacity" not in names and refused.is_error


# ---- the exact checks ----
def _share(**kw):
    f = json.loads(json.dumps(requests.get("P1")))
    f["data"].update(kw.get("data", {}))
    f["recipient"].update(kw.get("recipient", {}))
    return checker.sharing(f)


def test_every_hard_limit_matches_the_law_and_a_wrong_one_is_caught():
    import fetch_rules
    rows = list(rules.sections().values())
    assert fetch_rules.check_limits(rows) == []
    changed = [{**r, "text": r["text"].replace("10,000", "20,000")} if r["id"] == "28cfr202.205" else r for r in rows]
    assert len(fetch_rules.check_limits(changed)) == 2


@pytest.mark.parametrize("people,over", [(9999, False), (10000, False), (10001, True)])
def test_head_count_line(people, over):
    f = _share(data={"people": people}, recipient={"country": "CN"})
    assert any(x["effect"] == "restricts" for x in f) is over


def test_country_checks():
    eu = {"subjects_from": ["EU"], "people": 50}
    assert [f["effect"] for f in _share(data=eu, recipient={"country": "FR"})] == ["clear"]
    for country, effect in (("CN", "restricts"), ("IN", "restricts"), ("US", "check"), ("JP", "check"), ("GB", "check")):
        assert [f["effect"] for f in _share(data=eu, recipient={"country": country})] == [effect], country


def test_every_fact_the_checks_report_can_be_quoted():
    for rid in ("P1", "P2", "P3", "P4"):
        form = requests.get(rid)
        for f in checker.sharing(form):
            assert sources.has_quote(sources.get(f["source"], form)["text"], f["quote"]), f


def test_capacity_arithmetic(monkeypatch):
    monkeypatch.setattr(checker, "traffic_shape", lambda: [0.5] * 24)
    form = {"capacity": {"start_utc": "2026-01-01T00:00:00Z", "deadline_hours": 4, "committed_share_at_peak": 0.6, "pool_tokens_per_hour": 100, "job_tokens": 160}}
    assert checker.capacity(form, 30)["hours"] == 4            # 100 * (1 - .30 - .30) = 40 an hour
    assert checker.capacity(form, 31)["fits"] is False
    with pytest.raises(ValueError):
        checker.capacity(form, 120)


def test_software_match_is_by_whole_word():
    assert checker.software("Grafana") and checker.software("grafana labs grafana")
    assert checker.software("Graf") == [] and checker.software("") == []


# ---- the investigation ----
@needs_library
def test_full_run_keeps_quotes_and_waits_for_a_person():
    run, _ = go("P2", *GOOD_P2)
    assert run["status"] == "ready" and run["ruling"]["answer"] == "no" and run["steps"] == 4
    assert run["cost_usd"] == pytest.approx(0.04) and store.latest_decision(run["id"]) is None


@needs_library
def test_yes_against_a_hard_limit_is_flagged():
    run, _ = go("P4", [("check_limits", {}), ("save_evidence", {"source": "rule:28cfr202.601", "quote": "(1) China;\n(2) Cuba;", "point": "p"})],
                [("submit_ruling", {"answer": "yes", "summary": "s", "reasons": [{"text": "r", "evidence": [1]}]})])
    assert run["status"] == "escalated" and "hard limit" in run["flags"][0]


@needs_library
def test_stopping_early_and_step_limit_go_to_a_person(monkeypatch):
    run, _ = go("P1", "I think yes.", "Yes.")
    assert run["status"] == "escalated" and run["ruling"] is None
    monkeypatch.setattr(config, "MAX_STEPS", 4)
    run, _ = go("P1", *[[("search_rules", {"query": "health"})]] * 9)
    assert run["status"] == "escalated" and run["steps"] == 4
    monkeypatch.setattr(config, "MAX_STEPS", 9)
    monkeypatch.setattr(config, "MAX_COST_USD", 0.02)
    run, _ = go("P1", *[[("search_rules", {"query": "health"})]] * 9)
    assert "spending" in run["note"]


@needs_library
def test_a_crash_is_recorded_not_lost():
    def broken(*a, **k):
        raise llm.ProviderError("the provider is down")
    run = store.run(asyncio.run(investigator.investigate("P1", "x", chat=broken)))
    assert run["status"] == "failed" and "provider is down" in run["note"]


@needs_library
def test_steps_stay_under_the_size_limit_and_keep_evidence():
    big = [("read_rule", {"rule_id": f"gdpr-article{n}"}) for n in (4, 6, 9, 28, 40, 46, 47, 49)]
    save = [("save_evidence", {"source": "form:P1", "quote": "Aurora keeps the key.", "point": "p"})]
    run, chat = go("P1", save, *[big[:4], big[4:]] * 5)
    assert max(chat.sizes) <= config.MAX_STEP_TOKENS and len(chat.sizes) == 13
    assert any(ev["data"].get("dropped") for ev in store.events(run["id"]))


@needs_library
def test_the_last_steps_are_for_writing_up_not_looking_up(monkeypatch):
    monkeypatch.setattr(config, "MAX_STEPS", 7)
    look, save = [("search_rules", {"query": "health"})], ("save_evidence", {"source": "form:P1", "quote": "Aurora keeps the key.", "point": "p"})
    end = ("submit_ruling", {"answer": "no", "summary": "s", "reasons": [{"text": "r", "evidence": [1]}]})
    run, _ = go("P1", look, look, look, [save], [end])
    calls = [ev["data"] for ev in store.events(run["id"]) if ev["kind"] == "tool"]
    assert [c["refused"] for c in calls] == [False] * 5 + [True, False, False, False] and run["ruling"]["answer"] == "no"


@needs_library
def test_a_draft_is_returned_once_beside_its_quotes_and_kept_if_time_runs_out(monkeypatch):
    save = ("save_evidence", {"source": "form:P1", "quote": "Aurora keeps the key.", "point": "p"})
    end = ("submit_ruling", {"answer": "no", "summary": "s", "reasons": [{"text": "Nobody holds a key", "evidence": [1]}]})
    box = ToolBox(requests.get("P1"))
    box.call(*save)
    text, _ = box.call(*end)
    assert "You say: Nobody holds a key" in text and "Aurora keeps the key." in text and box.ruling is None
    monkeypatch.setattr(config, "MAX_STEPS", 2)
    run = store.run(asyncio.run(investigator.investigate("P1", "x", chat=play([save], [end]))))
    assert run["ruling"]["answer"] == "no" and run["status"] == "escalated" and "ran out of room" in run["flags"][-1]


@needs_library
def test_a_reply_cut_off_for_length_does_not_end_the_run():
    chat, first = play([("check_limits", {})], "x", "y"), []

    def cut(*a, **k):
        r = chat(*a, **k)
        if not first:
            first.append(1)
            r.content, r.stop_reason = [], "max_tokens"
        return r
    run = store.run(asyncio.run(investigator.investigate("P1", "x", chat=cut)))
    assert run["steps"] == 3 and "cut off for length" not in run["note"]


@needs_library
def test_a_refused_draft_is_kept_without_its_unsupported_reasons_if_time_runs_out(monkeypatch):
    monkeypatch.setattr(config, "MAX_STEPS", 2)
    save = ("save_evidence", {"source": "form:P1", "quote": "Aurora keeps the key.", "point": "p"})
    end = ("submit_ruling", {"answer": "no", "summary": "s", "reasons": [{"text": "a", "evidence": [1]}, {"text": "b", "evidence": []}]})
    run = store.run(asyncio.run(investigator.investigate("P1", "x", chat=play([save], [end]))))
    assert [r["text"] for r in run["ruling"]["reasons"]] == ["a"] and run["status"] == "escalated" and "removed" in run["flags"][-1]


def test_a_law_that_was_never_cited_is_flagged():
    r = {"answer": "yes", "reasons": [{"text": "r", "evidence": [{"source": "rule:28cfr202.214"}]}]}
    assert [f for f in checker.second_look(requests.get("P1"), r, []) if "HIPAA" in f]
    assert not checker.laws(requests.get("P3"))


@needs_library
def test_each_partys_customer_record_is_opened_first():
    opened = [a["doc_id"] for n, a in investigator.opening_checks(requests.get("P1")) if n == "read_company"]
    assert opened == ["hubspot/company-aurora-health-systems", "hubspot/company-praxis-clinical-research"]
    assert "hubspot/company-praxis-clinical-research" in str(investigator.opening_checks(requests.get("P6")))
    assert documents.account("Shanghai Drug Safety Research Center") is None


def test_a_short_answer_on_the_form_can_be_quoted():
    assert not ToolBox(requests.get("P3")).call("save_evidence", {"source": "form:P3", "quote": "No payment", "point": "p"})[1]


def test_a_no_against_the_capacity_arithmetic_is_flagged():
    form = requests.get("P5")
    r = {"answer": "no", "reasons": [{"text": "r", "evidence": [{"source": "calc:capacity@10"}]}]}
    assert checker.second_look(form, r, []) == ["The answer is no, but the arithmetic says the job fits."]


@needs_library
def test_search_finds_real_company_documents():
    assert HQ in [h["id"] for h in documents.search("EuroGuard Health Systems", "hubspot")]


@needs_library
def test_one_search_never_floods_the_step():
    for q in ("capacity reservation pool policy", "shared pool Standard capacity reserve", "data sharing request review ruling"):
        assert len(ToolBox(requests.get("P5")).call("search_company", {"query": q})[0]) < 4500


def test_missing_facts_send_a_yes_but_not_a_no_for_a_closer_look():
    form, base = requests.get("P2"), {"reasons": [{"text": "r", "evidence": [{"source": "company:" + HQ}]}], "conditions": [], "missing": ["signed addendum"]}
    assert checker.second_look(form, {**base, "answer": "no"}, []) == []
    assert any("missing" in f for f in checker.second_look(form, {**base, "answer": "only_if"}, []))


# ---- the record ----
@needs_library
def test_history_cannot_be_rewritten():
    run, _ = go("P2", *GOOD_P2)
    store.decide(run["id"], "Sam", "approve")
    db = sqlite3.connect(config.RECORDS)
    for sql in ("UPDATE events SET data='x'", "DELETE FROM events", "UPDATE decisions SET action='reject'", "DELETE FROM decisions", "UPDATE runs SET status='ready'", "DELETE FROM runs"):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(sql)
    with pytest.raises(ValueError):
        store.decide(run["id"], "Sam", "reject", "changed my mind")


# ---- the review screen ----
HOST = {"origin": "http://testserver"}


@needs_library
def test_every_citation_is_a_link_and_the_quote_is_highlighted():
    run, _ = go("P2", *GOOD_P2)
    c = TestClient(server.app)
    body = c.get("/requests/P2").text
    assert documents.url(HQ) in body and "https://eur-lex.europa.eu/" in body
    for ev in (1, 2):
        assert len(re.findall(rf'<a class="cite" href="[^"]+"[^>]*><span class="sr">Source </span>{ev}</a>', body)) == 1
        assert '<mark id="quote">' in c.get(f"/source?run={run['id']}&n={ev}").text


def test_all_pages_open():
    c = TestClient(server.app)
    for url in ["/", "/costs", "/partnership", "/static/app.css"] + [f"/requests/{r}{x}" for r in requests.load_all() for x in ("", "/form")]:
        assert c.get(url).status_code == 200, url
    assert c.get("/requests/nope").status_code == 404


@needs_library
def test_decisions_need_a_reason_and_a_local_page():
    run, _ = go("P2", *GOOD_P2)
    c = TestClient(server.app)
    form = {"action": "change", "reviewer": "Sam", "final_answer": "only_if", "note": ""}
    assert c.post(f"/runs/{run['id']}/decide", data=form).status_code == 403
    assert c.post(f"/runs/{run['id']}/decide", data=form, headers={"origin": "https://evil.example"}).status_code == 403
    assert "Say why" in c.post(f"/runs/{run['id']}/decide", data=form, headers=HOST).text
    c.post(f"/runs/{run['id']}/decide", data={**form, "note": "The customer agreed in writing."}, headers=HOST)
    assert store.latest_decision(run["id"])["final_answer"] == "only_if"


def test_text_from_models_and_documents_cannot_run_in_the_page():
    turns = json.loads(json.dumps(GOOD_P2))
    turns[2][0][1]["summary"] = "<script>alert(1)</script>"
    go("P2", *turns)
    r = TestClient(server.app).get("/requests/P2")
    assert "<script>alert" not in r.text and "default-src 'none'" in r.headers["content-security-policy"]


# ---- the real model layer, talking to a local stand-in server ----
@needs_library
def test_a_run_over_the_network_in_openai_format(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    calls = [("check_limits", "{}"), ("save_evidence", '{"source": "form:P1", "quote": "Aurora kee'),       # the second is cut off
             ("save_evidence", json.dumps({"source": "form:P1", "quote": "Aurora keeps the key.", "point": "p"})),
             *[("submit_ruling", json.dumps({"answer": "yes", "summary": "s", "reasons": [{"text": "r", "evidence": [1]}]}))] * 2]
    seen = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            name, args = calls[len(seen) - 1]
            msg = {"role": "assistant", "content": None, "tool_calls": [{"id": f"c{len(seen)}", "type": "function", "function": {"name": name, "arguments": args}}]}
            body = json.dumps({"id": "x", "object": "chat.completion", "created": 0, "model": "m", "choices": [{"index": 0, "finish_reason": "tool_calls", "message": msg}],
                               "usage": {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100}}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    web = HTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    monkeypatch.setenv("RTR_ENDPOINT_LOCAL_BASE_URL", f"http://127.0.0.1:{web.server_port}/v1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    run = store.run(asyncio.run(investigator.investigate("P1", "local:test")))
    web.shutdown()
    assert run["steps"] == 5 and run["ruling"]["answer"] == "yes", run["note"]
    assert "No official rule is cited." in run["flags"] and run["status"] == "escalated"
