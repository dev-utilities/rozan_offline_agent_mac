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
        {"id": "open", "tool": "browser.open", "args": {"url": "https://mail.google.com"}},
        {"id": "read", "tool": "browser.read", "args": {}},
        {"id": "s", "tool": "show", "args": {"text": "Here are deletable emails: [Insert summary]"}}]})
    AgentService._answer_from_read(plan, "which emails can be deleted?")
    q = plan.steps[2]
    assert q.quarantine["input"] == {"$ref": "read.text"} and q.quarantine["schema"] == "Answer"
    assert "which emails can be deleted?" in q.quarantine["question"]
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
