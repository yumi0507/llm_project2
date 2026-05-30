"""
common.py — Shared core for the AI Workspace Agent Suite.

Both the Refund Email Agent and the Calendar Agent are built on the same
LangGraph ReAct graph. This module holds everything they have in common:

    * AgentState         — the shared "working memory" TypedDict
    * make_mcp_config()  — builds WORKSPACE_MCP_CONFIG for a given permission
    * build_agent()      — the agent factory (assembles the LangGraph graph)
    * validate_env()     — checks required environment variables
    * print_setup_guide()— prints a terminal setup guide when env is missing

The two agent scripts (refund_agent.py / calendar_agent.py) import from here
and only supply what is genuinely different: the MCP permission scope, the
tool filter, an optional set of extra CLI tools, and the SYSTEM_PROMPT.
"""

from __future__ import annotations

import os
import sys
from typing import Annotated, Any, Callable, Iterable, Sequence

from langchain_core.messages import BaseMessage, SystemMessage
from langchain_core.tools import BaseTool
from langchain_openai import ChatOpenAI
from langgraph.graph import END, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

try:  # TypedDict lives in typing on 3.11+, fall back for 3.10
    from typing import TypedDict
except ImportError:  # pragma: no cover
    from typing_extensions import TypedDict


# ---------------------------------------------------------------------------
# 6.1  AgentState — Shared Memory (Both Agents)
# ---------------------------------------------------------------------------
class AgentState(TypedDict):
    """Full conversation history for the running agent session.

    The ``add_messages`` reducer APPENDS new messages rather than replacing
    the list, so every tool result, AI response and user message accumulates
    across the entire ReAct loop. This is the working memory that makes
    multi-step reasoning possible.
    """

    messages: Annotated[Sequence[BaseMessage], add_messages]


# ---------------------------------------------------------------------------
# 6.2  WORKSPACE_MCP_CONFIG — MCP Server Config (Both Agents)
# ---------------------------------------------------------------------------
def make_mcp_config(permissions: str) -> dict[str, Any]:
    """Build the MultiServerMCPClient config for the workspace-mcp subprocess.

    ``permissions`` is "gmail:send" for the refund agent or "calendar" for the
    calendar agent — each agent loads only the scope it needs.

    Key design decisions encoded here:
        --single-user          OAuth 2.0 for one Google account
        --tool-tier core       load ~20 essential tools, not the full 100+
        --permissions <scope>  restrict scope to only what the agent needs
        transport: stdio       local pipe, no network, data stays on-machine
        env credentials        injected from the shell environment variables
    """
    return {
        "workspace": {
            "command": "uvx",
            "args": [
                "workspace-mcp",
                "--single-user",
                "--tool-tier", "core",
                "--permissions", permissions,
            ],
            "transport": "stdio",
            "env": {
                "GOOGLE_OAUTH_CLIENT_ID": os.environ.get("GOOGLE_OAUTH_CLIENT_ID", ""),
                "GOOGLE_OAUTH_CLIENT_SECRET": os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", ""),
                "OAUTHLIB_INSECURE_TRANSPORT": os.environ.get("OAUTHLIB_INSECURE_TRANSPORT", "1"),
            },
        }
    }


# ---------------------------------------------------------------------------
# 6.6  build_agent(mcp_client) — Agent Factory (Both Agents)
# ---------------------------------------------------------------------------
async def build_agent(
    mcp_client,
    *,
    system_prompt: str,
    tool_filter: Callable[[str], bool] | Iterable[str],
    extra_tools: Sequence[BaseTool] | None = None,
    model: str = "gpt-4o",
):
    """Assemble the complete LangGraph ReAct agent.

    Steps (per the project spec):
        1. Fetch the live tool list from the running MCP server subprocess.
        2. Filter MCP tools by name to the relevant set (Gmail or Calendar).
        3. Merge MCP tools with any extra @tool CLI functions (calendar only).
        4. Create ChatOpenAI(model) and bind all tools (native function calling).
        5. Define nodes/edges/routing and .compile() the runnable graph.

    Returns a compiled LangGraph graph ready to accept {"messages": [...]}.

    Parameters
    ----------
    tool_filter : either a predicate ``name -> bool`` or an iterable of exact
        tool names to keep.
    extra_tools : extra LangChain tools (e.g. the calendar CLI @tool functions)
        to merge in alongside the filtered MCP tools.
    """
    # 1. live tools from the MCP server
    mcp_tools = await mcp_client.get_tools()

    # 2. filter MCP tools by name
    if callable(tool_filter):
        keep = tool_filter
    else:
        wanted = set(tool_filter)
        keep = lambda name: name in wanted  # noqa: E731
    selected = [t for t in mcp_tools if keep(t.name)]

    # 3. merge with extra CLI tools
    all_tools = list(selected) + list(extra_tools or [])

    if not all_tools:
        raise RuntimeError(
            "No tools matched the filter. The MCP server exposed: "
            + ", ".join(sorted(t.name for t in mcp_tools))
        )

    # 4. LLM + tool binding (native function calling)
    llm = ChatOpenAI(model=model, temperature=0).bind_tools(all_tools)

    system_message = SystemMessage(content=system_prompt)

    # 6.7  agent_node — LLM Reasoning Node (closure over the bound llm)
    def agent_node(state: AgentState) -> dict[str, list[BaseMessage]]:
        messages = [system_message] + list(state["messages"])
        response = llm.invoke(messages)
        return {"messages": [response]}

    # 6.8  should_continue — Routing Function
    def should_continue(state: AgentState) -> str:
        last = state["messages"][-1]
        if getattr(last, "tool_calls", None):
            return "tools"
        return END

    # 6.9  tool_node — MCP + CLI Executor
    tool_node = ToolNode(all_tools)

    # 5. wire up the graph
    graph = StateGraph(AgentState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", tool_node)
    graph.set_entry_point("agent")
    graph.add_conditional_edges("agent", should_continue, {"tools": "tools", END: END})
    graph.add_edge("tools", "agent")

    return graph.compile()


# ---------------------------------------------------------------------------
# 6.13 / 6.14  Environment validation + setup guide (Both Agents)
# ---------------------------------------------------------------------------
REQUIRED_ENV_VARS = (
    "OPENAI_API_KEY",
    "GOOGLE_OAUTH_CLIENT_ID",
    "GOOGLE_OAUTH_CLIENT_SECRET",
    # The Google account the agent acts on. workspace-mcp v1.21+ requires a
    # `user_google_email` argument on EVERY tool call, so we must know it.
    "GOOGLE_USER_EMAIL",
)


def get_user_email() -> str:
    """Return the Google account the agent operates on (from GOOGLE_USER_EMAIL)."""
    return os.environ.get("GOOGLE_USER_EMAIL", "")


def user_email_directive() -> str:
    """A SYSTEM_PROMPT snippet telling GPT-4o to pass user_google_email everywhere.

    Every workspace-mcp tool in v1.21+ has a REQUIRED `user_google_email`
    parameter. The model must supply it on every single tool call.
    """
    email = get_user_email()
    return (
        "\n=== ACCOUNT (CRITICAL) ===\n"
        f"You operate on the Google account: {email}\n"
        f"EVERY tool you call has a REQUIRED parameter `user_google_email`. You "
        f"MUST set user_google_email=\"{email}\" on EVERY tool call, without "
        "exception. Never omit it.\n"
    )


def validate_env() -> list[str]:
    """Return the list of required env vars that are missing/empty."""
    return [name for name in REQUIRED_ENV_VARS if not os.environ.get(name)]


def print_setup_guide(missing: Sequence[str] | None = None) -> None:
    """Print a complete terminal setup guide. Called when env validation fails."""
    if missing:
        print("\n[!] Missing required environment variables: " + ", ".join(missing))
    print(
        """
============================================================
  AI Workspace Agent Suite — Setup Guide
============================================================

0) Install uv, then upgrade Python + create a venv
   curl -LsSf https://astral.sh/uv/install.sh | sh
   uv python install 3.11
   uv venv --python 3.11          # then run Python via `uv run python ...`

1) Install workspace-mcp + CLI
   git clone https://github.com/taylorwilsdon/google_workspace_mcp
   cd google_workspace_mcp
   uv tool install .            # installs `workspace-cli` globally
   cd .. && uv pip install workspace-mcp

2) Install Python dependencies
   uv pip install -r requirements.txt

3) Google Cloud OAuth (console.cloud.google.com)
   a) New project
   b) Enable: Gmail API + Google Calendar API
   c) OAuth consent screen -> External -> add your email as a test user
   d) Scopes: gmail.modify, gmail.send, calendar, calendar.events
   e) Create OAuth 2.0 credentials -> Desktop app
   f) Copy the Client ID and Client Secret

4) Export environment variables
   export OPENAI_API_KEY=sk-...
   export GOOGLE_OAUTH_CLIENT_ID=<your-client-id>
   export GOOGLE_OAUTH_CLIENT_SECRET=<your-client-secret>
   export GOOGLE_USER_EMAIL=<your-test-account>@gmail.com
   export OAUTHLIB_INSECURE_TRANSPORT=1     # local dev only

5) Start the MCP server (terminal A) and verify + authorize (terminal B)
   uvx workspace-mcp --single-user --transport streamable-http --tool-tier core --permissions gmail:send calendar:full
   workspace-cli list
   workspace-cli call list_calendars user_google_email=$GOOGLE_USER_EMAIL
   # first call prints an auth URL -> open it in your browser, then re-run

6) Run an agent
   uv run python refund_agent.py --dry-run
   uv run python calendar_agent.py --demo

See SETUP.md for the full walkthrough.
============================================================
"""
    )


def require_env_or_exit() -> None:
    """Validate env vars; print the setup guide and exit(1) if any are missing."""
    missing = validate_env()
    if missing:
        print_setup_guide(missing)
        sys.exit(1)
