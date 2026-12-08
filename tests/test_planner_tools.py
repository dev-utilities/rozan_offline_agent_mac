"""The planner's example matches the tools that exist, and a plan naming a missing tool is sent back once."""
import json

from agent.fakes import FakeLLM
from agent.planner import EXAMPLE_BROWSER_MAIL, EXAMPLE_GMAIL, Planner

BROWSER_PLAN = {"goal": "g", "steps": [{"id": "o", "tool": "browser.open", "args": {"url": "https://mail.google.com"}},
                                       {"id": "s", "tool": "show", "args": {"text": "done"}}]}
GMAIL_PLAN = {"goal": "g", "steps": [{"id": "l", "tool": "gmail.list", "args": {}},
                                     {"id": "e", "foreach": {"$ref": "l"}, "as": "m",
                                      "steps": [{"id": "t", "tool": "gmail.trash", "args": {"id": {"$ref": "m.id"}}}]}]}
NAMES = {"show", "browser.open", "browser.read"}


def test_without_gmail_tools_the_example_uses_the_browser():
    p = Planner(FakeLLM([]), "show ...\nbrowser.open ...", NAMES)
    assert "gmail.list" not in p.system and "mail.google.com" in p.system
    assert EXAMPLE_GMAIL.splitlines()[0] in Planner(FakeLLM([]), "", NAMES | {"gmail.list"}).system
    assert EXAMPLE_BROWSER_MAIL.splitlines()[0] not in Planner(FakeLLM([]), "", {"show"}).system


def test_unknown_tool_is_sent_back_with_the_real_list():
    llm = FakeLLM([json.dumps(GMAIL_PLAN), json.dumps(BROWSER_PLAN)])
    plan = Planner(llm, "", NAMES).plan("which emails can I delete in my browser gmail?")
    assert [s.tool for s in plan.steps] == ["browser.open", "show"]
    retry = llm.calls[1][1]
    assert "gmail.list, gmail.trash" in retry and "browser.open" in retry


def test_good_plan_is_not_retried():
    llm = FakeLLM([json.dumps(BROWSER_PLAN)])
    Planner(llm, "", NAMES).plan("x")
    assert len(llm.calls) == 1


def test_made_up_show_after_a_read_becomes_the_readers_answer():
    from agent.planner import Plan
    from agent.server import AgentService
    plan = Plan.model_validate({"goal": "g", "steps": [
        {"id": "open", "tool": "browser.open", "args": {"url": "https://example.com/news"}},
        {"id": "read", "tool": "browser.read", "args": {}},
        {"id": "s", "tool": "show", "args": {"text": "Here are the headlines: [Insert summary]"}}]})
    AgentService._answer_from_read(plan, "which emails can be deleted?")
    q = plan.steps[2]
    assert q.quarantine["input"] == {"$ref": "read.text"} and q.quarantine["schema"] == "Answer"
    assert q.quarantine["question"].startswith("Task: g\n")
    assert plan.steps[3].args["text"] == {"$ref": "read_answer.answer"}


def test_read_that_is_already_used_is_left_alone():
    from agent.planner import Plan
    from agent.server import AgentService
    steps = [{"id": "page", "tool": "browser.read", "args": {}},
             {"id": "v", "quarantine": {"input": {"$ref": "page.text"}, "schema": "Answer", "question": "q"}},
             {"id": "s", "tool": "show", "args": {"text": "done"}}]
    plan = Plan.model_validate({"goal": "g", "steps": steps})
    AgentService._answer_from_read(plan, "x")
    assert len(plan.steps) == 3 and plan.steps[2].args["text"] == "done"


def test_mail_permission_covers_the_browser_when_gmail_is_not_set_up():
    from agent.scope import TaskScope, mail_via_browser
    s = mail_via_browser(TaskScope.model_validate({"capabilities": ["mail.read"], "open_ended": False}))
    assert {"browser.open", "browser.read"} <= s.allowed_tools() and "browser.click" not in s.allowed_tools()
    t = mail_via_browser(TaskScope.model_validate({"capabilities": ["mail.trash"], "open_ended": False}))
    assert "browser.click" in t.allowed_tools()
    u = mail_via_browser(TaskScope.model_validate({"capabilities": ["files.read"], "open_ended": False}))
    assert "browser.open" not in u.allowed_tools()


def test_inbox_read_gets_an_email_table():
    from agent.planner import Plan
    from agent.server import AgentService
    plan = Plan.model_validate({"goal": "g", "steps": [
        {"id": "open", "tool": "browser.open", "args": {"url": "https://mail.google.com/mail/u/0/#inbox"}},
        {"id": "read", "tool": "browser.read", "args": {}},
        {"id": "s", "tool": "show", "args": {"text": "here you go"}}]})
    AgentService._answer_from_read(plan, "table of my emails")
    assert plan.steps[2].quarantine["schema"] == "EmailList"
    assert plan.steps[3].args["text"] == {"$ref": "read_answer"}


def test_email_list_schema_is_capped_and_strict():
    import pytest
    from pydantic import ValidationError
    from agent.schemas import EmailList, catalog
    ok = EmailList.model_validate({"rows": [{"sender": "A", "subject": "Sale", "preview": "25% off", "delete": True,
                                             "reason": "promotion"}]})
    assert ok.rows[0].delete is True and "EmailList" in catalog() and '"delete": bool' in catalog()
    mixed = EmailList.model_validate({"rows": [{"subject": "x", "do": "rm -rf"}, {"subject": "ok"}, "junk", {"],": -3}]})
    assert [r.subject for r in mixed.rows] == ["ok"]
    with pytest.raises(ValidationError):
        EmailList.model_validate({"rows": [], "extra": 1})
    long = EmailList.model_validate({"rows": [{"subject": "x" * 500, "preview": "p" * 500}] * 30})
    assert len(long.rows) == 20 and len(long.rows[0].subject) == 150 and len(long.rows[0].preview) == 90


def test_reader_input_is_tidied():
    from agent.quarantine import tidy
    page = "Inbox\n\n\n   \t\nStarred\nNot starred\nNot starred\nNot starred\nNot starred\nNot starred\nSale   now on"
    out = tidy(page)
    assert out.count("Not starred") == 3 and "Sale now on" in out and "\n\n" not in out


def test_repeat_limit_is_retried_with_sampling(monkeypatch):
    import httpx
    from agent.llm import OllamaLLM
    llm, sent = OllamaLLM("m"), []

    def post(payload):
        sent.append(dict(payload["options"]))
        if len(sent) == 1:
            req = httpx.Request("POST", "http://x")
            raise httpx.HTTPStatusError("Ollama error 500: prediction aborted, token repeat limit reached",
                                        request=req, response=httpx.Response(500, request=req))
        return {"message": {"content": "{}"}}
    monkeypatch.setattr(llm, "_post", post)
    assert llm.complete_json("s", "u") == "{}"
    assert sent[0]["temperature"] == 0 and sent[1]["temperature"] > 0


def test_security_and_payment_mail_is_never_suggested_for_deletion():
    from agent.schemas import EmailList
    rows = EmailList.model_validate({"rows": [
        {"sender": "Google", "subject": "Someone added you as their recovery email", "delete": True, "reason": "notification"},
        {"sender": "Store Card", "subject": "Your payment has processed", "delete": True, "reason": "spam"},
        {"sender": "Nike", "subject": "Extra 25% off everything", "delete": True, "reason": "promotion"}]}).rows
    assert [r.delete for r in rows] == [False, False, True] and rows[0].reason.startswith("Kept")


def test_tables_are_not_summarised_again():
    from agent.executor import Executor
    ex = Executor.__new__(Executor)
    ex.request, ex.reader = "make me a table", None          # reader would crash if it were called
    table = {"rows": [{"subject": "x" * 300}] * 5}
    assert ex._readable(table, frozenset({"quarantine"})) is table


def test_cut_off_table_keeps_its_complete_rows():
    import json as _j
    from agent.quarantine import close_truncated
    cut = '{"rows":[{"subject":"a \\"q\\" }","delete":true},{"subject":"b","delete":false},{"subject":"c","del'
    assert [r["subject"] for r in _j.loads(close_truncated(cut))["rows"]] == ['a "q" }', "b"]


def test_cut_off_reader_reply_is_recovered_for_tables_only():
    import pytest
    from agent.fakes import FakeLLM
    from agent.quarantine import QuarantinedReader, QuarantineError
    from agent.tainted import taint
    cut = '{"rows":[{"subject":"Sale","delete":true},{"subject":"Mo'
    v = QuarantinedReader(FakeLLM([cut])).ask("q", taint("page", "browser.read"), "EmailList").value
    assert [r["subject"] for r in v["rows"]] == ["Sale"]
    with pytest.raises(QuarantineError):
        QuarantinedReader(FakeLLM(['{"answer": "cut', '{"answer": "cut'])).ask("q", taint("p", "browser.read"), "Answer")


def test_to_delete_is_computed_by_code_not_taken_from_the_model():
    from agent.schemas import EmailList
    v = EmailList.model_validate({"to_delete": ["Mom"], "rows": [
        {"subject": "Sale", "delete": True}, {"subject": "Mom", "delete": False}, {"subject": "Sale", "delete": True}]})
    assert v.to_delete == ["- | Sale | "] and v.model_dump()["to_delete"] == ["- | Sale | "]
    w = EmailList.model_validate({"rows": [{"sender": "Shop | US", "subject": "Big sale", "preview": "25% off", "delete": True}]})
    assert w.to_delete == ["Shop / US | Big sale | 25% off"]


def test_gmail_trash_only_takes_subjects_the_owner_picked():
    from pathlib import Path
    from agent.policy import Policy, PolicyViolation
    import pytest
    pol = Policy.load(Path(__file__).resolve().parents[1] / "policy.yaml")
    pol.check_flow("browser.gmail_trash", frozenset({"user"}))
    with pytest.raises(PolicyViolation):
        pol.check_flow("browser.gmail_trash", frozenset({"browser", "quarantine"}))


def test_foreach_written_as_a_tool_is_repaired():
    from agent.planner import ForEachStep, Plan, repair_steps
    raw = {"goal": "g", "steps": [{"id": "pick", "tool": "ask.choose", "args": {"question": "q", "options": ["a"]}},
           {"id": "each", "tool": "foreach", "args": {"$ref": "pick", "as": "p"},
            "steps": [{"id": "d", "tool": "browser.gmail_trash", "args": {"subject": {"$ref": "p"}}}]}]}
    plan = Plan.model_validate(repair_steps(raw))
    loop = plan.steps[1]
    assert isinstance(loop, ForEachStep) and loop.foreach == {"$ref": "pick"} and loop.item == "p"


def test_keep_rule_steps_aside_only_for_what_the_owner_named():
    from agent.schemas import OWNER_REQUEST, EmailList
    rows = {"rows": [{"sender": "Bank of America", "subject": "You received money with Zelle", "preview": "$20 from Sam",
                      "delete": True, "reason": "matches"},
                     {"sender": "Chase", "subject": "Your statement is ready", "preview": "view it", "delete": True}]}
    assert EmailList.model_validate(rows).to_delete == []          # no request: both kept
    tok = OWNER_REQUEST.set("delete bank of america emails about zelle transactions")
    try:
        t = EmailList.model_validate(rows)
    finally:
        OWNER_REQUEST.reset(tok)
    assert t.to_delete == ["Bank of America | You received money with Zelle | $20 from Sam"]


def test_reader_question_carries_the_owners_request(policy, audit):
    from agent.executor import Executor
    from agent.planner import Plan
    from agent.quarantine import QuarantinedReader
    from agent.tools import Registry, ToolSpec
    seen = []

    class LLM:
        def complete_json(self, system, user):
            seen.append(user)
            return json.dumps({"rows": []})
    reg = Registry()
    reg.add(ToolSpec("browser.read", lambda: {"text": "inbox"}, "", {}, source="browser"))
    plan = Plan.model_validate({"goal": "g", "steps": [
        {"id": "page", "tool": "browser.read", "args": {}},
        {"id": "v", "quarantine": {"input": {"$ref": "page.text"}, "schema": "EmailList",
                                   "question": "List the emails shown and say which look safe to delete."}}]})
    Executor(policy, reg, QuarantinedReader(LLM()), None, audit, printer=lambda *a, **k: None,
             request="delete my zelle emails").run(plan)
    assert "delete my zelle emails" in seen[0]
