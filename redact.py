"""
Redaction utilities — the last line of defense between raw case data and
anything sent to the LLM vendor.

Two separate concerns, both handled here:

1. redact_text(): scrubs PII-shaped patterns (long digit runs, formatted
   card numbers, emails) out of FREE TEXT — this is for the customer's own
   typed message, which is the one place raw PII can enter the system
   unfiltered (a customer might paste their card/account/mobile number
   straight into the chat box).

2. redact_tool_result(): recursively scrubs a tool result (dict/list) two
   ways — (a) any key that's a known PII field name is blanked regardless
   of its value, as a safety net against a future tool accidentally
   SELECTing a sensitive column, and (b) every string value is also run
   through redact_text(), catching PII-shaped values in free-text fields
   like `failure_reason`/`resolution_notes`.

Neither function touches what's stored in the database or shown to staff —
only the copy that's serialized into the LLM request. Raw values are
always persisted as-is in case_events for staff/audit visibility; this
module only governs what crosses the wire to the LLM vendor.
"""
import re

# Formatted card numbers: four groups of 4 digits separated by a dash or
# space, e.g. "1234-5678-9012-3456" or "1234 5678 9012 3456".
_CARD_GROUPED_RE = re.compile(r"\b(?:\d{4}[-\s]){3}\d{4}\b")

# Any other bare 9-19 digit run (account numbers, unformatted card numbers,
# mobile numbers, long reference numbers). \b boundaries mean this only
# matches a digit run that isn't glued to letters on either side (so
# alphanumeric reference IDs like "TXN10001" are left alone), and it never
# matches across non-digit separators like "-" ":" "." " " (so dates/times
# such as "2026-08-15 10:30:00" are never touched — each digit group there
# is well under 9 digits on its own).
_LONG_DIGIT_RE = re.compile(r"\b\d{9,19}\b")

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")

# Dict keys that are always blanked outright if a tool result ever contains
# them, regardless of what the value looks like. This is a safety net, not
# the primary control — today's tool queries already don't select any of
# these (see the field allowlists in app.py's build_tool_dispatch).
PII_KEYS = {
    "account_no", "account_number", "mobile", "mobile_no", "phone",
    "email", "card_no", "card_number", "password", "password_hash",
    "ssn", "aadhaar", "pan", "dob", "date_of_birth", "address",
}


def redact_text(text):
    """Scrub PII-shaped patterns out of a free-text string. Safe to call
    on None/empty (returns it unchanged)."""
    if not text:
        return text
    text = _EMAIL_RE.sub("[EMAIL REDACTED]", text)
    text = _CARD_GROUPED_RE.sub("[CARD REDACTED]", text)
    text = _LONG_DIGIT_RE.sub("[NUMBER REDACTED]", text)
    return text


def redact_tool_result(obj):
    """Recursively redact a tool result (dict/list/str/scalar) before it's
    serialized into an LLM request. Returns a new object; never mutates
    the input, so callers can still log/display the original raw result."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(k, str) and k.lower() in PII_KEYS:
                out[k] = "[REDACTED]"
            else:
                out[k] = redact_tool_result(v)
        return out
    if isinstance(obj, list):
        return [redact_tool_result(v) for v in obj]
    if isinstance(obj, str):
        return redact_text(obj)
    return obj
