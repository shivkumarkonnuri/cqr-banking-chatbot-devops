"""
Deterministic policy layer — plain Python rules that run AFTER the LLM
agent has made its decision for a turn, and can (a) force a different
outcome for cases that meet hard, non-negotiable criteria, and (b) decide
whether a decision must be held for staff approval before the customer
sees it.

Neither responsibility involves another model call. Both are ordinary,
auditable functions: a regulator or an engineer can read exactly why a
given case was overridden or gated, without having to interpret model
behaviour. This is the app's answer to "don't just trust the LLM
blindly" — a safety net the model itself cannot talk its way around,
because it never sees or influences this code path.

Both rule sets are deliberately scoped to the complaint category that's
actually relevant (inferred from which department-lookup tool the agent
called this turn), so they don't fire on unrelated cases just because a
customer has old history in another department.
"""
import os

# Which lookup tool implies which department/category. Mirrors the
# TEAMS list and the department tables in init_db.py.
LOOKUP_TO_CATEGORY = {
    "get_fraud_checks": "Fraud",
    "get_card_requests": "Cards",
    "get_loan_events": "Loans",
    "get_disputes": "Disputes",
    "get_transactions": "Others",
}

# A failed transaction at or above this amount can't be silently closed
# as "no issue" by the agent alone — see evaluate_rules(). Configurable
# via .env so a demo can dial it up/down without a code change.
HIGH_VALUE_THRESHOLD = float(os.getenv("CQR_HIGH_VALUE_THRESHOLD", "3000"))

# Escalations to these teams always require staff approval before the
# customer sees the outcome.
APPROVAL_REQUIRED_ESCALATE_TEAMS = {"Fraud"}

# A close_case (no issue found) on one of these categories always
# requires staff approval before the customer sees the outcome —
# dismissing a real fraud or dispute case has direct customer impact.
APPROVAL_REQUIRED_CLOSE_CATEGORIES = {"Fraud", "Disputes"}


def infer_category(steps):
    """The first department-lookup tool the agent called this turn tells
    us the complaint category. Defaults to 'Others' if none of the
    department tools were called (e.g. the agent only checked policies)."""
    for step in steps:
        if step.get("type") == "tool_call" and step.get("tool") in LOOKUP_TO_CATEGORY:
            return LOOKUP_TO_CATEGORY[step["tool"]]
    return "Others"


def _tool_result_rows(steps, tool_name):
    """Most recent result for a given tool this turn, as a list (empty if
    the tool wasn't called or didn't return a list)."""
    for step in reversed(steps):
        if step.get("type") == "tool_result" and step.get("tool") == tool_name:
            result = step.get("result")
            return result if isinstance(result, list) else []
    return []


def evaluate_rules(steps, category, decision_tool, decision_result):
    """Hard overrides. Only ever intervenes on an attempted close_case —
    the rules exist to stop the case from being dismissed, never to stop
    it from being escalated or to invent a decision the agent didn't
    reach at all.

    Returns None (no override) or a dict:
      {"team": <TEAMS entry>, "reason": <str>, "rule": <short id>}
    meaning: escalate to this team instead of closing, regardless of
    what the LLM decided.
    """
    if decision_tool != "close_case":
        return None

    if category == "Fraud":
        fraud_rows = _tool_result_rows(steps, "get_fraud_checks")
        if any((row or {}).get("status") == "CONFIRMED_FRAUD" for row in fraud_rows):
            return {
                "team": "Fraud",
                "reason": (
                    "Policy override: this customer has a CONFIRMED_FRAUD record on "
                    "file. A fraud-category case cannot be closed as no-issue without "
                    "review, regardless of the agent's own conclusion."
                ),
                "rule": "confirmed_fraud_guard",
            }

    if category == "Others":
        for row in _tool_result_rows(steps, "get_transactions"):
            row = row or {}
            try:
                amount = float(row.get("amount") or 0)
            except (TypeError, ValueError):
                amount = 0
            if row.get("status") == "FAILED" and amount >= HIGH_VALUE_THRESHOLD:
                return {
                    "team": "Fraud",
                    "reason": (
                        f"Policy override: a failed transaction of {amount:,.2f} "
                        f"(at or above the {HIGH_VALUE_THRESHOLD:,.2f} high-value "
                        "threshold) cannot be closed as no-issue without review."
                    ),
                    "rule": "high_value_failed_txn_guard",
                }

    return None


def needs_approval(decision_tool, team, category):
    """True only for the high-stakes subset of outcomes: escalations to
    Fraud, and closures of Fraud/Disputes-category cases. Everything
    else — the majority of cases — stays fully automated, which is the
    point of gating selectively rather than gating everything."""
    if decision_tool == "escalate_case" and team in APPROVAL_REQUIRED_ESCALATE_TEAMS:
        return True
    if decision_tool == "close_case" and category in APPROVAL_REQUIRED_CLOSE_CATEGORIES:
        return True
    return False
