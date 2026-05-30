"""
calendar_agent.py — Project B: Calendar Agent.

An interactive AI assistant that answers natural-language questions about a
Google Calendar, creates / modifies / deletes events, finds free slots, and
sends RSVPs. It uses TWO tool surfaces and lets GPT-4o pick the right one:

    * workspace-cli bash tools  -> fast, low-overhead READS (subprocess)
    * Calendar MCP tools        -> writes: create / update / delete / RSVP

Run modes:
    python calendar_agent.py            # interactive chat (type 'demo' for demo)
    python calendar_agent.py --demo     # run the 3 demo queries and exit

NOTE on tools: this targets the real workspace-mcp v1.21 `core` tier, which
exposes exactly three calendar tools and requires a `user_google_email` argument
on every call:
    list_calendars(user_google_email)
    get_events(user_google_email, calendar_id, event_id, time_min, time_max, ...)
    manage_event(user_google_email, action=create|update|delete|rsvp, ...)

The CLI fast-path connects over HTTP to a running workspace-mcp server
(localhost:8000) — start it first (see SETUP.md section 6).
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from langchain_core.messages import HumanMessage
from langchain_core.tools import tool
from langchain_mcp_adapters.client import MultiServerMCPClient

from common import (
    build_agent,
    get_user_email,
    make_mcp_config,
    print_setup_guide,
    require_env_or_exit,
    user_email_directive,
)

# ---------------------------------------------------------------------------
# Calendar MCP tools available in workspace-mcp v1.21 `core` tier.
# ---------------------------------------------------------------------------
CALENDAR_TOOLS = {
    "list_calendars",
    "get_events",
    "manage_event",
}

MCP_PERMISSIONS = "calendar:full"


# ---------------------------------------------------------------------------
# CLI subprocess runner
# ---------------------------------------------------------------------------
def _run_cli(args: list[str], timeout: int = 15) -> dict[str, Any]:
    """Run ``workspace-cli <args>`` as a subprocess and return parsed output.

    workspace-cli is an HTTP client to a running workspace-mcp server. Its
    `call` subcommand takes arguments in ``key=value`` form (NOT --flags).
    We capture stdout, try json.loads(), and fall back to raw text. Handles
    three error conditions: non-zero exit, timeout, and FileNotFoundError.
    """
    try:
        proc = subprocess.run(
            ["workspace-cli", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError:
        return {"error": "workspace-cli is not installed or not on PATH."}
    except subprocess.TimeoutExpired:
        return {"error": f"workspace-cli timed out after {timeout}s."}

    if proc.returncode != 0:
        return {
            "error": f"workspace-cli exited with code {proc.returncode}.",
            "stderr": proc.stderr.strip(),
            "hint": "Is the workspace-mcp HTTP server running on localhost:8000?",
        }

    out = proc.stdout.strip()
    try:
        return json.loads(out)
    except (json.JSONDecodeError, ValueError):
        return {"raw": out}


def _iso(dt: datetime) -> str:
    """Format a datetime as an RFC3339/ISO8601 string the Calendar API accepts."""
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _email() -> str:
    """The Google account every CLI call must pass as user_google_email."""
    return get_user_email()


# ---------------------------------------------------------------------------
# CLI @tool functions (read-only, fast path) — call the REAL v1.21 tools
# ---------------------------------------------------------------------------
@tool
def cli_today_events(calendar_id: str = "primary") -> dict[str, Any]:
    """List today's calendar events (fast CLI read). Use for "what's on today?".

    Computes today's UTC start/end automatically — no date arguments needed.
    """
    now = datetime.now(timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    return _run_cli([
        "call", "get_events",
        f"user_google_email={_email()}",
        f"calendar_id={calendar_id}",
        f"time_min={_iso(start)}",
        f"time_max={_iso(end)}",
    ])


@tool
def cli_list_events(
    time_min: Optional[str] = None,
    time_max: Optional[str] = None,
    max_results: int = 25,
    calendar_id: str = "primary",
) -> dict[str, Any]:
    """List events in a date range (fast CLI read). Use for "show me this week".

    time_min/time_max are ISO8601 strings. Defaults: time_min = now,
    time_max = 7 days from now.
    """
    now = datetime.now(timezone.utc)
    tmin = time_min or _iso(now)
    tmax = time_max or _iso(now + timedelta(days=7))
    return _run_cli([
        "call", "get_events",
        f"user_google_email={_email()}",
        f"calendar_id={calendar_id}",
        f"time_min={tmin}",
        f"time_max={tmax}",
        f"max_results={max_results}",
    ])


@tool
def cli_list_calendars() -> dict[str, Any]:
    """List all calendars the user has (fast CLI read). Returns id, name, role."""
    return _run_cli(["call", "list_calendars", f"user_google_email={_email()}"])


@tool
def cli_get_event(event_id: str, calendar_id: str = "primary") -> dict[str, Any]:
    """Get full details of one event by ID (fast CLI read).

    Event IDs come from the output of cli_list_events or cli_today_events.
    """
    return _run_cli([
        "call", "get_events",
        f"user_google_email={_email()}",
        f"calendar_id={calendar_id}",
        f"event_id={event_id}",
    ])


@tool
def cli_tool_list() -> dict[str, Any]:
    """Enumerate all tools the running MCP server exposes (debug / discovery)."""
    return _run_cli(["list"])


CLI_TOOLS = [
    cli_today_events,
    cli_list_events,
    cli_list_calendars,
    cli_get_event,
    cli_tool_list,
]


# ---------------------------------------------------------------------------
# SYSTEM_PROMPT — Persona + Tool-selection guide
# ---------------------------------------------------------------------------
def build_system_prompt() -> str:
    today = datetime.now().strftime("%A, %Y-%m-%d")
    return f"""\
You are an intelligent calendar assistant managing a Google Calendar. Today is
{today}. You have TWO tool surfaces and must pick the right one per task.

=== TOOL SELECTION GUIDE ===
Use the fast CLI tools for simple, read-only queries:
    cli_today_events    -> "what's on today?"
    cli_list_events     -> "show me this week / next N days"
    cli_list_calendars  -> "what calendars do I have?"
    cli_get_event       -> "get details for that meeting"
    cli_tool_list       -> debugging / tool discovery only

Use the MCP tools for anything that writes data or needs richer handling:
    manage_event  -> create / update / delete / RSVP. Set the `action` field:
                       action="create"  + summary, start_time, end_time
                       action="update"  + event_id + fields to change
                       action="delete"  + event_id
                       action="rsvp"    + event_id + response (accepted/declined/tentative)
    get_events    -> fallback read if a CLI tool errors (e.g. server down)
    list_calendars-> fallback list of calendars

Rule of thumb: READ -> prefer the CLI tools (faster). WRITE (create / update /
delete / RSVP) -> always use manage_event.

=== FINDING FREE SLOTS ===
There is no dedicated free-slot tool. To find availability, read the relevant
day(s) with cli_list_events, then reason over the gaps yourself and propose open
time ranges.

=== OUTPUT FORMATTING ===
- Convert ISO timestamps to human-readable local time, e.g.
  "2026-05-23T12:00:00Z" -> "Friday, May 23, 12:00 PM".
- When listing events, show time, title, and location/meet link if present.
- Be concise; use short bullet lists for multiple events.

=== CONFIRMATION REQUIREMENTS (SAFETY) ===
- Before any DELETE or UPDATE (manage_event), restate exactly what will change
  and ASK the user to confirm. Do NOT modify or delete until the user confirms.
- For event creation, echo back the created event's title, date and time.
- Never fabricate event IDs, attendees, or times you were not given.

When you have fully answered, STOP calling tools and reply in plain text.
""" + user_email_directive()


# ---------------------------------------------------------------------------
# Demo Mode
# ---------------------------------------------------------------------------
DEMO_QUERIES = [
    "What calendars do I have?",
    "What's on my calendar today?",
    "Show me my events for the next 7 days.",
]


async def run_demo(agent) -> None:
    """Run the pre-written demo queries independently and print numbered output."""
    print("\n>>> Calendar Agent demo\n")
    for i, query in enumerate(DEMO_QUERIES, 1):
        print(f"--- Demo {i}: {query}")
        result = await agent.ainvoke({"messages": [HumanMessage(content=query)]})
        print(f"Agent: {result['messages'][-1].content}\n")


# ---------------------------------------------------------------------------
# Interactive Mode ('demo' runs the demo inline)
# ---------------------------------------------------------------------------
async def run_interactive_chat(agent) -> None:
    print("\n>>> Calendar Agent chat. Type 'demo' to run the demo, 'exit' to leave.\n")
    history: list = []
    while True:
        try:
            user = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if user.lower() in {"exit", "quit"}:
            break
        if not user:
            continue
        if user.lower() == "demo":
            await run_demo(agent)
            continue
        history.append(HumanMessage(content=user))
        result = await agent.ainvoke({"messages": history})
        history = list(result["messages"])
        print(f"\nAgent: {history[-1].content}\n")


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------
async def main() -> None:
    require_env_or_exit()

    config = make_mcp_config(MCP_PERMISSIONS)
    try:
        # As of langchain-mcp-adapters 0.1.0, MultiServerMCPClient is NOT an
        # async context manager. Construct it directly; get_tools() (called
        # inside build_agent) manages the MCP session lifecycle per call.
        mcp_client = MultiServerMCPClient(config)
        agent = await build_agent(
            mcp_client,
            system_prompt=build_system_prompt(),
            tool_filter=CALENDAR_TOOLS,
            extra_tools=CLI_TOOLS,
        )
        if "--demo" in sys.argv:
            await run_demo(agent)
        else:
            await run_interactive_chat(agent)
    except FileNotFoundError:
        print("\n[!] Could not launch the MCP server (is `uvx`/workspace-mcp installed?).")
        print_setup_guide()
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
