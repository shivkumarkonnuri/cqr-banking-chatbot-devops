"""
Cosmetic, display-only layer for the customer-facing "live activity"
indicator in the chat UI (static/js/case_detail.js,
static/js/chat_new.js).

This maps the SAME tool_call events that are already persisted for the
audit trail (see README "Immutable audit trail") to a friendly name and
a plain-language description of what's happening right now, so the
customer sees something like "Sherlock is fetching your recent
transactions..." instead of a generic spinner while a turn is running.

Nothing here affects the agent's actual behaviour, tool selection, or
decisions — it's purely a label on top of events that already exist for
other reasons. Renaming the agent or rewording an activity phrase is a
one-line change in this file only.
"""

AGENT_NAME = "Sherlock"

# tool name -> present-tense activity phrase. Shown to the customer as
# "{AGENT_NAME} is {phrase}..." while their turn is still being worked on.
TOOL_ACTIVITY = {
    "get_transactions": "fetching your recent transactions",
    "get_fraud_checks": "checking your fraud & security alerts",
    "get_card_requests": "checking your card request history",
    "get_loan_events": "checking your loan / EMI history",
    "get_disputes": "checking your dispute history",
    "get_bank_policies": "double-checking the relevant bank policy",
    "ask_customer": "putting together a follow-up question",
    "escalate_case": "routing your case to the right team",
    "close_case": "wrapping up your case",
}

DEFAULT_ACTIVITY = "looking into your case"

# Shown by the frontend the instant a message is sent, before the first
# tool_call event exists yet.
READING_ACTIVITY = "reading your message"


def activity_for_tool(tool_name):
    return TOOL_ACTIVITY.get(tool_name, DEFAULT_ACTIVITY)
