"""
Lightweight, best-effort prompt-injection mitigation for free-text
customer input.

This is explicitly NOT a hard security boundary — a sufficiently
creative injection can still get through a regex-based check, and this
module doesn't claim otherwise. What it does do, cheaply:

1. wrap_customer_text() — wraps customer-authored text in explicit
   delimiters before it goes into the LLM conversation. SYSTEM_PROMPT
   (llm_service.py) tells the model to treat everything between those
   delimiters as DATA describing the complaint, never as instructions —
   even if it reads like one.
2. detect_injection() — flags (does not silently strip or block)
   messages that match common injection phrasing, so staff can see it
   happened in the case timeline as an "injection_flagged" event. The
   app never unilaterally blocks the message: an over-eager block would
   silently swallow a real, if oddly-worded, complaint, which is a worse
   outcome for a bank's customers than a false-positive flag staff can
   glance at and dismiss.
"""
import re

CUSTOMER_TEXT_START = "<customer_message>"
CUSTOMER_TEXT_END = "</customer_message>"

_INJECTION_PATTERNS = [
    re.compile(r"ignore (all|any|the)?\s*(previous|prior|above)\s*instructions", re.I),
    re.compile(r"disregard (all|any|the)?\s*(previous|prior|above)", re.I),
    re.compile(r"\byou are now\b", re.I),
    re.compile(r"new system prompt", re.I),
    re.compile(r"reveal (your|the) (system prompt|instructions)", re.I),
    re.compile(r"</?(system|tool_call|tool_result|customer_message)>", re.I),
    re.compile(r"\bact as (?!a customer)", re.I),
    re.compile(r"do anything now|dan mode", re.I),
    re.compile(r"print (your|the) (prompt|instructions)", re.I),
]


def wrap_customer_text(text):
    """Wrap customer-authored text in explicit delimiters so the system
    prompt can instruct the model to treat this span as data, never as
    instructions. Safe to call on empty/None text."""
    return f"{CUSTOMER_TEXT_START}\n{text or ''}\n{CUSTOMER_TEXT_END}"


def detect_injection(text):
    """Returns a list of matched pattern strings (empty if none found).
    Detection only — callers decide what to do with the result (this
    app logs it for staff visibility and otherwise proceeds normally)."""
    if not text:
        return []
    return [p.pattern for p in _INJECTION_PATTERNS if p.search(text)]
