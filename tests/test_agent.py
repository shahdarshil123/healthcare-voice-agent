"""Tests for the chat agent (app/agent.py) and its read-only tools (app/agent_tools.py).

The language model is replaced by a SCRIPTED fake: each call returns the next step of a script (ask for a tool,
or answer), so the loop's behaviour can be checked exactly, instantly, and without Ollama.
The availability tool reads the test database (needs PostgreSQL: docker compose up -d).
"""

# pylint: disable=redefined-outer-name,unused-argument

import json
from datetime import date

import pytest
from sqlalchemy.orm import sessionmaker

from app import agent, agent_tools, assistant
from app.config import settings

NOW = "2026-10-20T12:00"  # the seed data's reference moment (a Tuesday, noon)


class ScriptedLLM:
    """Stands in for app.llm.chat. Each step is a reply (str) or a list of tool calls (name, arguments)."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.calls = []  # what each call received: (messages, tools, system_prompt)

    def __call__(self, messages, *, tools=None, system_prompt=""):
        self.calls.append((list(messages), tools, system_prompt))
        step = self.steps.pop(0) if self.steps else "Final answer."
        tool_calls = [] if isinstance(step, str) else [{"name": n, "arguments": a} for n, a in step]
        message = {"role": "assistant", "content": step if isinstance(step, str) else ""}
        if tool_calls:
            message["tool_calls"] = [{"function": call} for call in tool_calls]
        return {"reply": message["content"], "message": message, "tool_calls": tool_calls, "model": "fake-model",
                "prompt_version": "test", "input_tokens": 10, "output_tokens": 5, "seconds": 0.0}


@pytest.fixture
def scripted(monkeypatch):
    def install(*steps):
        fake = ScriptedLLM(*steps)
        monkeypatch.setattr(agent, "chat", fake)
        return fake
    return install


@pytest.fixture
def agent_mode(monkeypatch, no_documents, no_availability):
    monkeypatch.setattr(settings, "assistant_mode", "agent")
    monkeypatch.setenv("CAREVOICE_NOW", NOW)


@pytest.fixture
def tool_db(db_engine, monkeypatch):
    """Point the tools at the test database, read-only inside a transaction undone after the test."""
    connection = db_engine.connect()
    transaction = connection.begin()
    monkeypatch.setattr(agent_tools, "database", sessionmaker(bind=connection))
    monkeypatch.setenv("CAREVOICE_NOW", NOW)
    yield
    transaction.rollback()
    connection.close()


def tool_results(fake: ScriptedLLM, call_number: int) -> list[dict]:
    """The tool results the model was shown on its Nth call."""
    return [json.loads(m["content"]) for m in fake.calls[call_number][0] if m["role"] == "tool"]


# ---------- The loop ----------

def test_a_plain_answer_needs_no_tools(agent_mode, scripted):
    fake = scripted("Hello! How can I help?")
    result = assistant.answer("c1", "Hi")
    assert result["reply"] == "Hello! How can I help?"
    assert result["tool_calls"] == [] and len(fake.calls) == 1
    assert fake.calls[0][1] == agent_tools.TOOL_SPECS  # the model was offered the tools


def test_the_agent_runs_the_tool_and_shows_the_model_its_result(agent_mode, scripted):
    fake = scripted([("search_doctors", {"language": "Spanish"})], "Dr. Elena Rivera and Dr. Grace Morales.")
    result = assistant.answer("c1", "Which doctors speak Spanish?")
    assert result["reply"] == "Dr. Elena Rivera and Dr. Grace Morales."
    assert result["tool_calls"] == [{"tool": "search_doctors", "arguments": {"language": "Spanish"},
                                     "status": "ok"}]
    [shown] = tool_results(fake, 1)
    assert {d["name"] for d in shown["doctors"]} == {"Dr. Elena Rivera", "Dr. Grace Morales"}
    assert result["input_tokens"] == 20 and result["prompt_version"] == "test+agent2"


def test_the_loop_always_ends_even_if_the_model_keeps_asking_for_tools(agent_mode, scripted):
    keep_asking = [("list_departments", {})]
    fake = scripted(*[keep_asking] * 10)
    result = assistant.answer("c1", "Hi")
    assert len(fake.calls) == agent.MAX_TOOL_ROUNDS + 1
    assert fake.calls[-1][1] is None  # the last call offers no tools, so the model must answer
    assert len(result["tool_calls"]) == agent.MAX_TOOL_ROUNDS


def test_a_bad_tool_call_is_reported_to_the_model_not_raised(agent_mode, scripted):
    fake = scripted([("delete_everything", {}), ("search_doctors", {"name": 42})], "Sorry.")
    result = assistant.answer("c1", "Hi")
    assert result["reply"] == "Sorry."
    assert [call["status"] for call in result["tool_calls"]] == ["error", "error"]
    shown = tool_results(fake, 1)  # both calls were in one step, so their results come together
    assert "no tool named" in shown[0]["message"] and "Invalid arguments" in shown[1]["message"]


def test_the_model_is_told_today_and_the_coming_days(agent_mode, scripted):
    fake = scripted("OK")
    assistant.answer("c1", "Is Dr. Chen free next Wednesday?")
    system_prompt = fake.calls[0][2]
    assert "Today is Tuesday 20 October 2026 (2026-10-20)" in system_prompt
    assert "Wednesday 21 October = 2026-10-21" in system_prompt  # read off, not worked out


def test_the_reminder_goes_to_the_model_but_the_history_keeps_the_plain_message(agent_mode, scripted):
    fake = scripted("First.", "Second.")
    assistant.answer("c1", "When is Dr. Chen free?")
    assert fake.calls[0][0][-1]["content"].endswith(agent.TOOL_REMINDER)
    assistant.answer("c1", "Thanks")
    earlier = fake.calls[1][0][:-1]
    assert earlier == [{"role": "user", "content": "When is Dr. Chen free?"},
                       {"role": "assistant", "content": "First."}]


def test_pipeline_mode_never_offers_tools(fake_llm, no_documents, no_availability):
    result = assistant.answer("c1", "Hi")
    assert result["tool_calls"] == [] and "message" not in result


def test_the_calendar_lists_two_weeks_with_weekdays():
    text = agent.calendar(date(2026, 10, 20))
    assert "Today is Tuesday 20 October 2026" in text
    assert "Tuesday 27 October = 2026-10-27" in text and "Tuesday 03 November = 2026-11-03" in text
    assert "2026-11-04" not in text


# ---------- The tools ----------

def test_search_doctors_by_language():
    result = agent_tools.run_tool("search_doctors", {"language": "mandarin"})
    assert [d["name"] for d in result["doctors"]] == ["Dr. Maya Chen"]
    assert "follow_up" in result["doctors"][0]["appointment_types"]


def test_list_departments():
    result = agent_tools.run_tool("list_departments", {})
    assert result["status"] == "ok" and "cardiology" in {d["department_id"] for d in result["departments"]}


def test_availability_on_a_day(tool_db):
    result = agent_tools.run_tool("get_doctor_availability", {"doctor_id": "dr-maya-chen",
                                                              "appointment_type": "follow_up", "day": "2026-10-28"})
    assert result["status"] == "ok" and result["day"] == "Wednesday 28 October 2026"
    assert result["free_start_times"].startswith("08:00")


def test_next_free_times(tool_db):
    result = agent_tools.run_tool("get_doctor_availability", {"doctor_id": "dr-maya-chen",
                                                              "appointment_type": "follow_up"})
    assert result["status"] == "ok" and "2026" in result["next_free_start_times"]


def test_a_past_day_is_refused_with_todays_date(tool_db):
    result = agent_tools.run_tool("get_doctor_availability", {"doctor_id": "dr-maya-chen",
                                                              "appointment_type": "follow_up", "day": "2023-10-18"})
    assert result["status"] == "error" and "Today is Tuesday 2026-10-20" in result["message"]


@pytest.mark.parametrize("arguments, expected", [
    ({"doctor_id": "dr-nobody", "appointment_type": "follow_up"}, "no doctor"),
    ({"doctor_id": "dr-maya-chen", "appointment_type": "brain_surgery"}, ""),
    ({"doctor_id": "DROP TABLE", "appointment_type": "follow_up"}, "Invalid arguments"),
    ({"doctor_id": "dr-maya-chen", "appointment_type": "follow_up", "day": "next week"}, "Invalid arguments"),
])
def test_bad_availability_requests_are_errors(tool_db, arguments, expected):
    result = agent_tools.run_tool("get_doctor_availability", arguments)
    assert result["status"] == "error" and expected in result["message"]


def test_the_tools_cannot_change_anything():
    """6.2's tools only look things up: nothing that books, moves or cancels is offered to the model."""
    names = {spec["function"]["name"] for spec in agent_tools.TOOL_SPECS}
    assert names == set(agent_tools.TOOLS) == {"search_documents", "search_doctors", "list_departments",
                                               "get_doctor_availability"}
