"""The chat agent: the language model, in a loop, with tools (Phases 6.2-6.4).

Built with LangGraph, a library for describing an AI program as a GRAPH: boxes ("nodes") that each do one step,
and arrows ("edges") saying which step comes next. Ours has two nodes:

    START --(signed-in patient, about appointments)--> [intent] --\\
      \\------------------------------------------------------------> [model]
    [model] --asks for tools--> [tools] --results--> [model] -> ...
            \\--writes an answer--> [check] -> END

- intent: for a signed-in patient, read whether they've now chosen a specific booking, move or cancellation, as a
  checked form (app/booking_intent.py). If so, the code prepares it, for the user to confirm, and tells the model
  in a note. The model still writes the reply, so its rules (911 first, in an emergency) always apply.
- model: send the conversation to the language model, with the list of tools it may use.
- tools: run the tools it asked for (app/agent_tools.py), and add their results to the conversation.
- check: make sure every phone number in the answer is one of the hospital's real numbers. If not, the answer
  is written again WITHOUT tools offered (measured: just offering tools made this small model garble the main
  number in up to 10/10 replies, and 0/10 without tools).

After at most MAX_TOOL_ROUNDS rounds of tools, the model is asked once more WITHOUT tools, so it must answer:
a confused model can never loop forever.

The model never runs anything itself, and nothing it does can book, move or cancel: the intent step only
PREPARES a change, which only the user can confirm (app/chat_actions.py).
The documents, the name lookups and the patient's record are still gathered BEFORE the loop (app/assistant.py).
"""

import json
import logging
import operator
import re
import time
from datetime import date, timedelta
from typing import Annotated, Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from app.agent_tools import ToolContext, run_tool, tool_specs_for
from app.availability_lookup import current_time
from app.clinic import CLINIC_FILE
from app.documents import DOCUMENTS_FOLDER
from app.booking_intent import read_intent
from app.llm import AGENT_RULES, SIGNED_IN_BOOKING_RULES, SYSTEM_PROMPT, VISITOR_BOOKING_RULES, chat

logger = logging.getLogger("carevoice.agent")

MAX_TOOL_ROUNDS = 3
CALENDAR_DAYS = 14
TOOL_REMINDER = ("\n\n(Tools: if this asks when a doctor is free, or who is free soonest, and no <availability_lookup> "
                 "above answers it, call get_doctor_availability now. Don't describe looking it up: call the tool. "
                 "Asking about free times is not a medical question.)")
SIGNED_IN_REMINDER = "\n(Never say you booked, prepared, moved, or cancelled anything.)"
SHORT_ANSWER_WORDS = 8  # "10:00 please", "yes, the first one": short replies may pick a time offered earlier
ABOUT_APPOINTMENTS = re.compile(
    r"\b(free|availab\w*|soon\w*|earliest|next|slots?|times?|today|tomorrow|book\w*|appointments?|"
    r"schedul\w*|reschedul\w*|cancel\w*|move|change|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.IGNORECASE)
PHONE = re.compile(r"\(\d{3}\) \d{3}-\d{4}")
REAL_PHONES = set(PHONE.findall(CLINIC_FILE.read_text(encoding="utf-8") + "".join(
    path.read_text(encoding="utf-8") for path in sorted(DOCUMENTS_FOLDER.glob("*.md")))))
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

VISITOR_PROMPT = SYSTEM_PROMPT + AGENT_RULES
# A signed-in patient's prompt: the same, except the "Booking:" rules, which let the model PREPARE changes.
PATIENT_PROMPT = SYSTEM_PROMPT.replace(VISITOR_BOOKING_RULES, SIGNED_IN_BOOKING_RULES) + AGENT_RULES
assert PATIENT_PROMPT != VISITOR_PROMPT and "Booking (the user is signed in)" in PATIENT_PROMPT


class AgentState(TypedDict):
    """What the graph carries from node to node. `Annotated[..., operator.add]` means "add to it" (a node's
    new messages are appended), instead of replacing it."""

    messages: Annotated[list[dict], operator.add]  # the conversation the model sees, growing as it works
    text: str  # the user's own words in this message
    note: str  # from the intent step, for the model: e.g. why a change couldn't be prepared
    tool_log: Annotated[list[dict], operator.add]  # which tools ran, for the diagnostics
    rounds: int  # how many times the model has been called
    reply: str
    rewritten: bool  # the check step had the answer written again
    last: dict  # the last model call's result (model name, prompt version, token counts)
    input_tokens: Annotated[int, operator.add]
    output_tokens: Annotated[int, operator.add]


def trace(event: str, context: ToolContext | None, **details) -> None:
    """One log line per agent step, so a conversation can be followed step by step (see settings.log_file)."""
    logger.info(json.dumps({"event": event, "conversation_id": context.conversation_id if context else None,
                            **details}, default=str))


def context_of(config: RunnableConfig) -> ToolContext | None:
    """Who is asking: passed by the server with each run (in LangGraph's "config"), never part of the chat."""
    return config.get("configurable", {}).get("context")


def prompt_for(context: ToolContext | None) -> str:
    prompt = PATIENT_PROMPT if context is not None and context.is_patient else VISITOR_PROMPT
    return prompt + calendar(current_time().date())


def wants_intent(state: AgentState, config: RunnableConfig) -> str:
    """Read a booking intent only for a signed-in patient, and only when the message could be one."""
    context, text = context_of(config), state["text"]
    could_be = ABOUT_APPOINTMENTS.search(text) or len(text.split()) <= SHORT_ANSWER_WORDS
    return "intent" if context is not None and context.is_patient and could_be else "model"


def read_booking_intent(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    context = context_of(config)
    assert context is not None
    start = time.perf_counter()
    intent, form = read_intent(state["messages"][:-1], state["text"], context.facts, current_time().date())
    trace("agent_intent", context, action=form.get("action"), emergency=form.get("emergency"),
          will_prepare=intent.tool if intent else None, seconds=round(time.perf_counter() - start, 3))
    if intent is None:
        return {}
    outcome = run_tool(intent.tool, intent.arguments, context, by="intent")
    log = [{"tool": intent.tool, "arguments": intent.arguments, "status": outcome["status"], "by": "intent"}]
    if outcome["status"] == "ok":
        return {"tool_log": log, "note": ("\n\n(Note: the hospital's system has prepared this for the user to "
                                          f"confirm: {outcome['summary']} Nothing has changed yet. The details are "
                                          "shown to the user below your reply, so don't repeat them: in one short "
                                          "sentence, say it's ready for them to check below.)")}
    return {"tool_log": log, "note": (f"\n\n(Note: the hospital's system tried to prepare this {intent.action}, but "
                                      f"couldn't: {outcome['message']} Explain this simply, and offer another "
                                      "option.)")}


def call_model(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    context = context_of(config)
    may_use_tools = state["rounds"] < MAX_TOOL_ROUNDS
    messages = state["messages"]
    if state["note"] and state["rounds"] == 0:  # tell the model, next to the question, what the system found
        messages = messages[:-1] + [{**messages[-1], "content": messages[-1]["content"] + state["note"]}]
    result = chat(messages, tools=tool_specs_for(context) if may_use_tools else None,
                  system_prompt=prompt_for(context))
    trace("agent_model", context, round=state["rounds"] + 1, tools_offered=may_use_tools,
          asked_for=[call.get("name") for call in result["tool_calls"]] or None,
          answered=not result["tool_calls"], input_tokens=result["input_tokens"], seconds=result["seconds"])
    return {"messages": [result["message"]], "rounds": state["rounds"] + 1, "reply": result["reply"],
            "last": result, "input_tokens": result["input_tokens"], "output_tokens": result["output_tokens"]}


def run_tools(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    context = context_of(config)
    results, log = [], []
    for call in state["last"]["tool_calls"]:
        name = call.get("name", "")
        outcome = run_tool(name, call.get("arguments"), context)
        results.append({"role": "tool", "tool_name": name, "content": json.dumps(outcome, default=str)})
        log.append({"tool": name, "arguments": call.get("arguments"), "status": outcome["status"]})
    return {"messages": results, "tool_log": log}


def next_step(state: AgentState) -> str:
    """After the model: run tools if it asked for any (and may still), otherwise check its answer."""
    return "tools" if state["last"]["tool_calls"] and state["rounds"] <= MAX_TOOL_ROUNDS else "check"


def check_answer(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    """Every phone number in the answer must be a real one; otherwise write the answer again, without tools."""
    if not set(PHONE.findall(state["reply"])) - REAL_PHONES:
        return {}
    trace("agent_check", context_of(config), rewritten=True,
          wrong_phones=sorted(set(PHONE.findall(state["reply"])) - REAL_PHONES))
    conversation = state["messages"][:-1]  # without the answer that had the wrong number
    result = chat(conversation, tools=None, system_prompt=prompt_for(context_of(config)))
    return {"reply": result["reply"], "rewritten": True, "last": result,
            "input_tokens": result["input_tokens"], "output_tokens": result["output_tokens"]}


def build_graph():
    graph = StateGraph(AgentState)
    graph.add_node("intent", read_booking_intent)
    graph.add_node("model", call_model)
    graph.add_node("tools", run_tools)
    graph.add_node("check", check_answer)
    graph.add_conditional_edges(START, wants_intent, ["intent", "model"])
    graph.add_edge("intent", "model")
    graph.add_conditional_edges("model", next_step, ["tools", "check"])
    graph.add_edge("tools", "model")
    graph.add_edge("check", END)
    return graph.compile()


AGENT = build_graph()


# ---------- Dates: written out by the code, because small models get calendar arithmetic wrong ----------

def calendar(today: date) -> str:
    """Today's date and the next two weeks, written out.

    The model doesn't know today's date (it guesses one from its training), and small models get calendar
    arithmetic wrong (measured: "next Wednesday" became a Tuesday). Reading a date off a list is reliable.
    """
    days = "\n".join(f"  {today + timedelta(days=n):%A %d %B = %Y-%m-%d}" for n in range(1, CALENDAR_DAYS + 1))
    return f"\n\nToday is {today:%A %d %B %Y} ({today:%Y-%m-%d}). The coming days:\n{days}"


def date_hints(text: str, today: date) -> list[str]:
    """What day words in the message mean, worked out by the code; and which are AMBIGUOUS, so the model asks.

    "Next Friday", said on a Tuesday, may mean this week's Friday or next week's: people use it both ways.
    """
    hints = []
    for word in dict.fromkeys(re.findall(r"\bnext\s+(" + "|".join(WEEKDAYS) + r")\b", text.lower())):
        first = today + timedelta(days=(WEEKDAYS.index(word) - today.weekday()) % 7 or 7)
        later = first + timedelta(days=7)
        if first.isocalendar().week == today.isocalendar().week:  # this week still has one
            hints.append(f'"next {word.title()}" could mean {first:%A %d %B} ({first:%Y-%m-%d}) or {later:%A %d %B} '
                         f"({later:%Y-%m-%d}). Unless the user already said which, ask them which date they mean "
                         "before giving free times or preparing anything.")
        else:
            hints.append(f'"next {word.title()}" means {first:%A %d %B} ({first:%Y-%m-%d}).')
    return hints


def reminders(text: str, context: ToolContext | None, today: date) -> str:
    """What's added after the user's message, where a small model pays the most attention.

    Only for messages about times or appointments: on every message, the reminders distracted the model from
    other rules (measured: a garbled phone number, and no reply to a greeting, in 5/5 runs each).
    """
    if not ABOUT_APPOINTMENTS.search(text):
        return ""
    reminder = TOOL_REMINDER
    if context is not None and context.is_patient:
        reminder += SIGNED_IN_REMINDER
    hints = date_hints(text, today)
    if hints:
        reminder += "\n(Dates: " + " ".join(hints) + ")"
    return reminder


def run_agent(messages: list[dict], context: ToolContext | None = None, text: str = "") -> dict[str, Any]:
    """Answer the last message in `messages` (the conversation so far), using tools if the model wants them.

    context: who is asking (from the login) and in which conversation; None for a quick anonymous run.
    text: the user's own words (for the date hints); the last message also carries the documents and lookups.
    Returns the same fields as app.llm.chat(), plus "tool_calls" (the tools that ran) and "prepared" (changes
    proposed in this turn, waiting for the user's confirmation). Raises LLMError like chat().
    """
    start = time.perf_counter()
    extra = reminders(text, context, current_time().date())
    messages = messages[:-1] + [{**messages[-1], "content": messages[-1]["content"] + extra}]
    state = AGENT.invoke({"messages": messages, "text": text, "note": "", "tool_log": [], "rounds": 0, "reply": "",
                          "rewritten": False, "last": {}, "input_tokens": 0, "output_tokens": 0},
                         config={"configurable": {"context": context}})
    last = state["last"]
    return {"reply": state["reply"], "model": last["model"], "prompt_version": f"{last['prompt_version']}+agent2",
            "input_tokens": state["input_tokens"], "output_tokens": state["output_tokens"],
            "seconds": round(time.perf_counter() - start, 2), "tool_calls": state["tool_log"],
            "model_rounds": state["rounds"], "rewritten": state["rewritten"],
            "prepared": list(context.prepared) if context else []}
