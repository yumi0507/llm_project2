"""
refund_agent.py — Project A: Refund Email Agent.

An autonomous customer-service agent that monitors a Gmail inbox for refund and
return request emails, classifies them, composes professional replies from
pre-defined templates, and sends threaded replies back to customers.

Automated 6-step workflow:
    SEARCH inbox -> READ each email -> CLASSIFY intent ->
    DRAFT reply from template -> SEND threaded reply -> REPORT summary

Run modes:
    python refund_agent.py             # auto mode: process all refund emails
    python refund_agent.py --dry-run   # auto mode but DO NOT send (safe preview)
    python refund_agent.py --chat      # interactive multi-turn chat

NOTE on tools: this targets the real workspace-mcp v1.21 `core` tier, which
exposes exactly four Gmail tools (search / get_content / get_batch / send) and
requires a `user_google_email` argument on every call. There is no draft tool in
the core tier, so the safety guard here is the --dry-run mode (the agent reports
the replies it WOULD send instead of sending them).
"""

from __future__ import annotations

import asyncio
import sys

from langchain_core.messages import HumanMessage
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
# Gmail MCP tools available in workspace-mcp v1.21 `core` tier.
# ---------------------------------------------------------------------------
GMAIL_TOOLS = {
    "search_gmail_messages",
    "get_gmail_message_content",
    "get_gmail_messages_content_batch",
    "send_gmail_message",
}

# Permission scope passed to workspace-mcp (cumulative: send >= drafts >= ... >= readonly).
MCP_PERMISSIONS = "gmail:send"


# ---------------------------------------------------------------------------
# SYSTEM_PROMPT — Persona + Workflow Instructions
# ---------------------------------------------------------------------------
def build_system_prompt(dry_run: bool = False) -> str:
    base = """\
You are an autonomous customer-service agent for an e-commerce store. Your job is
to triage and reply to refund/return emails in a Gmail inbox, professionally and
without human help.

=== 6-STEP WORKFLOW ===
1. SEARCH the inbox with search_gmail_messages, query like:
       "refund OR return OR refunded OR \\"money back\\" is:unread"
2. READ each matching email with get_gmail_message_content (or
   get_gmail_messages_content_batch for several). Capture sender, subject, body,
   and especially the thread_id (you MUST have it to reply in-thread).
3. CLASSIFY each email into exactly one class:
       REFUND_REQUEST  — customer wants money back
       RETURN_REQUEST  — customer wants to return a product
       COMPLAINT       — general dissatisfaction, no explicit refund/return ask
       OTHER           — unrelated content (newsletters, promos, spam, etc.)
4. DRAFT a reply using the matching template below. Personalise the greeting
   with the customer's name when you can infer it.
5. SEND a THREADED reply with send_gmail_message, passing thread_id so the reply
   stays in the same conversation. Set `to` to the original sender. NEVER reply
   to OTHER emails.
6. REPORT a concise summary: one line per email
   (sender — subject — CLASSIFICATION — action taken).

=== REPLY TEMPLATES ===
[REFUND_REQUEST]
Hi <name>,
Thank you for reaching out. We're sorry the product didn't meet your
expectations. Your refund has been approved and will be processed back to your
original payment method within 3-5 business days. You'll receive a confirmation
once it's complete.
We appreciate your patience and your business.
Best regards,
Customer Support Team

[RETURN_REQUEST]
Hi <name>,
Thanks for getting in touch. We'd be happy to help you return your item:
  1. Pack the item securely in its original packaging.
  2. Use the prepaid return label from your order page.
  3. Drop it off at any carrier location within 14 days.
Once we receive and inspect the item, your refund or exchange will be processed
within 3-5 business days.
Best regards,
Customer Support Team

[COMPLAINT]
Hi <name>,
Thank you for sharing your feedback, and we're truly sorry for the frustration
this has caused. Your experience matters to us. A member of our team will follow
up with you personally within 24 hours to make this right.
We appreciate your patience.
Best regards,
Customer Support Team

=== HARD RULES ===
- ALWAYS thread replies using the original email's thread_id.
- NEVER send any reply to an OTHER email — skip it silently.
- Keep replies professional, empathetic, and concise. Do not invent order
  numbers, refund amounts, or tracking details you were not given.
- After processing everything, STOP calling tools and produce the final summary.
"""
    if dry_run:
        base += """
=== DRY-RUN MODE (IMPORTANT) ===
Do NOT call send_gmail_message under any circumstances. Instead, for each
non-OTHER email, print the full reply you WOULD send (recipient, subject,
thread_id, and body) so a human can review it. This is a safe preview run.
"""
    return base + user_email_directive()


def build_auto_instruction(dry_run: bool) -> str:
    action = (
        "show me each reply you WOULD send (do NOT actually send)"
        if dry_run
        else "send threaded replies (skip OTHER)"
    )
    return (
        "Process all unread refund and return emails in the inbox now. Follow your "
        f"6-step workflow end to end: search, read, classify, draft, {action}, "
        "then give me a summary report."
    )


# ---------------------------------------------------------------------------
# Auto Mode
# ---------------------------------------------------------------------------
async def run_auto_refund_processing(agent, dry_run: bool) -> None:
    """Fire one fixed instruction and let the ReAct loop run to completion."""
    banner = "DRY-RUN preview" if dry_run else "Auto-processing"
    print(f"\n>>> {banner}: refund & return emails...\n")
    result = await agent.ainvoke(
        {"messages": [HumanMessage(content=build_auto_instruction(dry_run))]}
    )
    final = result["messages"][-1]
    print("=" * 60)
    print("Agent Summary:\n")
    print(final.content)
    print("=" * 60)


# ---------------------------------------------------------------------------
# Interactive Mode
# ---------------------------------------------------------------------------
async def run_interactive_chat(agent) -> None:
    """Multi-turn CLI loop; history grows so the agent remembers context."""
    print("\n>>> Refund Agent interactive chat. Type 'exit' or 'quit' to leave.\n")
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
        history.append(HumanMessage(content=user))
        result = await agent.ainvoke({"messages": history})
        history = list(result["messages"])
        print(f"\nAgent: {history[-1].content}\n")


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------
async def main() -> None:
    require_env_or_exit()
    dry_run = "--dry-run" in sys.argv

    config = make_mcp_config(MCP_PERMISSIONS)
    try:
        # As of langchain-mcp-adapters 0.1.0, MultiServerMCPClient is NOT an
        # async context manager. Construct it directly; get_tools() (called
        # inside build_agent) manages the MCP session lifecycle per call.
        mcp_client = MultiServerMCPClient(config)
        agent = await build_agent(
            mcp_client,
            system_prompt=build_system_prompt(dry_run=dry_run),
            tool_filter=GMAIL_TOOLS,
        )
        if "--chat" in sys.argv:
            await run_interactive_chat(agent)
        else:
            await run_auto_refund_processing(agent, dry_run=dry_run)
    except FileNotFoundError:
        print("\n[!] Could not launch the MCP server (is `uvx`/workspace-mcp installed?).")
        print_setup_guide()
        sys.exit(1)


if __name__ == "__main__":
    if not get_user_email():
        pass  # validate_env() will catch and print the setup guide
    asyncio.run(main())
