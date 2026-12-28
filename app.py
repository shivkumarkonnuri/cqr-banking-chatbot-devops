import os
import json
import functools
import psycopg2
from datetime import datetime

from flask import Flask, render_template, request, redirect, url_for, session, jsonify
from dotenv import load_dotenv
from werkzeug.security import check_password_hash
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from llm_service import run_agent, rephrase_for_customer, SYSTEM_PROMPT
from db import get_db as _get_access_db, ACCESS_DB_PATH, get_connection_string # ACCESS_DB_PATH now describes the Postgres target, not a file — see db.py
from redact import redact_text
import policy_engine
import prompt_guard
import agent_persona

load_dotenv()

APP_ENV = os.getenv("APP_ENV", "development").strip().lower()

if APP_ENV not in {"development", "production"}:
    raise RuntimeError("APP_ENV must be development or production")

app = Flask(__name__)
secret_key = os.getenv("FLASK_SECRET_KEY")

if not secret_key:
    raise RuntimeError("FLASK_SECRET_KEY environment variable is required")

app.secret_key = secret_key

# Rate limiting — protects login (OTP/password brute-forcing) and the
# case-creation/reply endpoints (each of which triggers one or more LLM
# API calls, so this also caps runaway cost/abuse). In-memory storage is
# fine for a single-process demo; a real deployment would point
# storage_uri at Redis so limits are shared across worker processes.
limiter = Limiter(
    key_func=get_remote_address,
    app=app,
    default_limits=[],
    storage_uri="memory://",
)

DB_PATH = ACCESS_DB_PATH

TEAMS = ["Fraud", "Cards", "Loans", "Disputes", "Others"]
# pending_review: an agent decision that policy_engine.needs_approval()
# flagged as high-stakes (Fraud escalation, or a Fraud/Disputes close) —
# held back from the customer until a staff member approves or
# overrides it. See run_case_turn() and /api/cases/<id>/approve.
STATUSES = ["open", "needs_customer_input", "pending_review", "escalated", "closed_no_issue", "resolved"]
TERMINAL_STATUSES = {"closed_no_issue", "resolved"}
DECISION_TOOLS = {"ask_customer", "escalate_case", "close_case"}
HOLDING_MESSAGE = (
    "Thanks for sharing those details. This case needs an additional review "
    "by our team before we can confirm the outcome — we'll update you here "
    "shortly."
)

# Prototype-only: OTP is a fixed value instead of a real SMS gateway.
# Swap this for a real SMS/OTP provider before this goes anywhere near
# production; see README for what that change involves.
# Development-only OTP. Production requires a real OTP provider.
DEMO_OTP = "123456" if APP_ENV == "development" else None

def mask_mobile(mobile):
    """9876543210 -> 98******10. Falls back to plain text if too short to mask sensibly."""
    if not mobile or len(mobile) < 6:
        return mobile
    return mobile[:2] + "*" * (len(mobile) - 4) + mobile[-2:]


def get_db():
    return _get_access_db()


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------

def require_customer(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if session.get("role") != "customer":
            return redirect(url_for("login_customer"))
        return view(*args, **kwargs)
    return wrapped


def require_staff(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if session.get("role") != "staff":
            return redirect(url_for("login_staff"))
        return view(*args, **kwargs)
    return wrapped


def require_customer_api(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if session.get("role") != "customer":
            return jsonify({"error": "Unauthorized"}), 401
        return view(*args, **kwargs)
    return wrapped


def require_staff_api(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if session.get("role") != "staff":
            return jsonify({"error": "Unauthorized"}), 401
        return view(*args, **kwargs)
    return wrapped


def require_any_api(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if session.get("role") not in ("customer", "staff"):
            return jsonify({"error": "Unauthorized"}), 401
        return view(*args, **kwargs)
    return wrapped


# ---------------------------------------------------------------------------
# Tool implementations — bound to a specific customer/case, not parsed from
# free text. The model never supplies customer_id; it's a closure.
#
# Security: every tool's SELECT already lists only the columns it needs
# (no `SELECT *`, and never name/mobile/email/account_no/password_hash —
# see TOOL_FIELD_ALLOWLIST below for the single source of truth on exactly
# what each tool is allowed to return). _allow() re-applies that allowlist
# in Python after the query runs, purely as a safety net: if a future edit
# ever widens one of these SELECTs by mistake, _allow() silently drops the
# extra column instead of it silently reaching the LLM. redact_tool_result()
# in llm_service.py is the second, independent layer on top of this one —
# it also masks any PII-*shaped* value it finds regardless of column name.
# ---------------------------------------------------------------------------

TOOL_FIELD_ALLOWLIST = {
    "get_transactions": {"transaction_id", "txn_date", "merchant", "amount", "status", "failure_reason"},
    "get_bank_policies": {"policy_code", "policy_text"},
    "get_fraud_checks": {"reference_id", "flagged_date", "trigger_reason", "related_transaction_id", "status", "resolution_notes"},
    "get_card_requests": {"reference_id", "request_date", "request_type", "status", "failure_reason"},
    "get_loan_events": {"reference_id", "event_date", "event_type", "status", "failure_reason"},
    "get_disputes": {"reference_id", "raised_date", "merchant", "dispute_reason", "status", "resolution_notes"},
}


def _allow(rows, tool_name):
    allowed = TOOL_FIELD_ALLOWLIST[tool_name]
    return [{k: v for k, v in dict(r).items() if k in allowed} for r in rows]


def build_tool_dispatch(customer_id):
    def tool_get_transactions(limit=5):
        conn = get_db()
        try:
            limit = int(limit)
            rows = conn.execute(
                f"""
                SELECT TOP {limit} [transaction_id], [txn_date], [merchant], [amount], [status], [failure_reason]
                FROM [transactions]
                WHERE [customer_id] = ?
                ORDER BY [txn_date] DESC
                """,
                (customer_id,),
            ).fetchall()
            return _allow(rows, "get_transactions")
        finally:
            conn.close()

    def tool_get_bank_policies():
        conn = get_db()
        try:
            rows = conn.execute(
                """
                SELECT [policy_code], [policy_text]
                FROM [bank_policies] WHERE [active] = 1 ORDER BY [policy_code]
                """
            ).fetchall()
            return _allow(rows, "get_bank_policies")
        finally:
            conn.close()

    # --- Department-specific lookups -----------------------------------
    # Each mirrors tool_get_transactions: scoped to this customer via the
    # closure, never accepts a customer_id from the model. Uses "TOP n"
    # (Access-dialect SQL, kept as-is here) rather than LIMIT — db.py's
    # _translate_sql() rewrites it to real Postgres LIMIT n at execute
    # time, so this SQL text didn't need to change. One dedicated table + tool per
    # department, per the "each department owns its own data" design —
    # adding a new department later means adding one more table + one
    # more function here, following this same shape (and one more entry
    # in TOOL_FIELD_ALLOWLIST above).
    def tool_get_fraud_checks(limit=5):
        conn = get_db()
        try:
            limit = int(limit)
            rows = conn.execute(
                f"""
                SELECT TOP {limit} [reference_id], [flagged_date], [trigger_reason],
                       [related_transaction_id], [status], [resolution_notes]
                FROM [fraud_checks]
                WHERE [customer_id] = ?
                ORDER BY [flagged_date] DESC
                """,
                (customer_id,),
            ).fetchall()
            return _allow(rows, "get_fraud_checks")
        finally:
            conn.close()

    def tool_get_card_requests(limit=5):
        conn = get_db()
        try:
            limit = int(limit)
            rows = conn.execute(
                f"""
                SELECT TOP {limit} [reference_id], [request_date], [request_type],
                       [status], [failure_reason]
                FROM [card_requests]
                WHERE [customer_id] = ?
                ORDER BY [request_date] DESC
                """,
                (customer_id,),
            ).fetchall()
            return _allow(rows, "get_card_requests")
        finally:
            conn.close()

    def tool_get_loan_events(limit=5):
        conn = get_db()
        try:
            limit = int(limit)
            rows = conn.execute(
                f"""
                SELECT TOP {limit} [reference_id], [event_date], [event_type],
                       [status], [failure_reason]
                FROM [loan_events]
                WHERE [customer_id] = ?
                ORDER BY [event_date] DESC
                """,
                (customer_id,),
            ).fetchall()
            return _allow(rows, "get_loan_events")
        finally:
            conn.close()

    def tool_get_disputes(limit=5):
        conn = get_db()
        try:
            limit = int(limit)
            rows = conn.execute(
                f"""
                SELECT TOP {limit} [reference_id], [raised_date], [merchant],
                       [dispute_reason], [status], [resolution_notes]
                FROM [disputes]
                WHERE [customer_id] = ?
                ORDER BY [raised_date] DESC
                """,
                (customer_id,),
            ).fetchall()
            return _allow(rows, "get_disputes")
        finally:
            conn.close()

    def tool_ask_customer(question):
        return {"asked": True, "question": question}

    def tool_escalate_case(team, reason):
        if team not in TEAMS:
            return {"error": f"Unknown team '{team}'. Must be one of {TEAMS}."}
        return {"escalated": True, "team": team, "reason": reason}

    def tool_close_case(reason):
        return {"closed": True, "reason": reason}

    return {
        "get_transactions": tool_get_transactions,
        "get_bank_policies": tool_get_bank_policies,
        "get_fraud_checks": tool_get_fraud_checks,
        "get_card_requests": tool_get_card_requests,
        "get_loan_events": tool_get_loan_events,
        "get_disputes": tool_get_disputes,
        "ask_customer": tool_ask_customer,
        "escalate_case": tool_escalate_case,
        "close_case": tool_close_case,
    }


# ---------------------------------------------------------------------------
# Case persistence helpers
# ---------------------------------------------------------------------------

def _row_to_case(row):
    d = dict(row)
    return d


def get_case_or_none(conn, case_id):
    row = conn.execute("SELECT * FROM [cases] WHERE [id] = ?", (case_id,)).fetchone()
    return _row_to_case(row) if row else None


def insert_event(conn, case_id, event_type, content_dict):
    """Persists one case_events row and commits immediately (rather than
    waiting for the caller's own end-of-turn commit).

    This matters for the live activity indicator: while a turn is still
    running (potentially several seconds across multiple LLM/tool
    calls), the frontend polls GET /api/cases/<id>/events on a second,
    concurrent connection to show the customer what the agent is doing
    right now (see agent_persona.py). That only works if each event
    becomes visible to other connections as soon as it happens, not
    only once the whole turn finishes and the original request's single
    commit lands. Also returns the new row's id so callers that need a
    high-water mark (e.g. "has a new agent_message appeared since I sent
    my message?") can use it.
    """
    result = conn.execute(
        "INSERT INTO [case_events] ([case_id], [event_type], [content], [created_at]) VALUES (?, ?, ?, ?)",
        (case_id, event_type, json.dumps(content_dict, default=str), datetime.now()),
    )
    conn.commit()
    return result.lastrowid


def build_conversation_from_events(conn, case_id):
    """Rebuild OpenAI-style message history from persisted customer_message /
    agent_message events only. tool_call/tool_result/staff_override are
    audit-only and are NOT replayed into the LLM history — each run_agent()
    call builds its own transient tool-calling turn from scratch.

    Token-reduction: only the most recent CQR_HISTORY_TURNS message pairs
    are replayed. A "case" here is usually a short back-and-forth (ask a
    clarifying question, get an answer, decide) rather than a long support
    thread, so this rarely trims anything real — but it caps prompt-token
    growth on the rare case that runs long, instead of re-sending the
    entire history on every single turn.

    Security: the raw stored text is what's replayed here, then redacted
    just before it's added to the returned conversation — see
    redact_text() in redact.py. Raw text stays untouched in case_events
    for staff visibility; only the copy going into the LLM-bound
    conversation list is scrubbed. This matters because history gets
    replayed into every subsequent turn, so anything the customer typed
    earlier in the case would otherwise be re-sent to the LLM on every
    later message too.

    Every replayed customer message is also wrapped in
    prompt_guard.wrap_customer_text() delimiters, matching how the
    current turn's message is sent in run_case_turn() — see
    SYSTEM_PROMPT's "Security" section for how the model is told to
    treat that span as data, never instructions.
    """
    conversation = [{"role": "system", "content": SYSTEM_PROMPT}]
    rows = conn.execute(
        "SELECT [event_type], [content] FROM [case_events] WHERE [case_id] = ? ORDER BY [id] ASC",
        (case_id,),
    ).fetchall()
    history = []
    for row in rows:
        content = json.loads(row["content"])
        if row["event_type"] == "customer_message":
            wrapped = prompt_guard.wrap_customer_text(redact_text(content.get("text", "")))
            history.append({"role": "user", "content": wrapped})
        elif row["event_type"] == "agent_message":
            history.append({"role": "assistant", "content": content.get("text", "")})

    max_messages = int(os.getenv("CQR_HISTORY_TURNS", "8")) * 2
    conversation.extend(history[-max_messages:])
    return conversation


def run_case_turn(conn, case_id, customer_id, message_text):
    """Persists the customer's message, runs the agent, persists every tool
    step + the final reply, and updates case status/team based on which
    decision tool (ask_customer / escalate_case / close_case) the agent
    called. Returns (reply_text, new_status, new_team).

    Security: message_text (raw, as typed) is what's persisted to
    case_events for staff — but a redacted copy is what's actually sent to
    the LLM, and that redacted copy is logged separately as an
    "llm_audit" event so there's a clear record of exactly what left the
    system for this turn, distinct from what's stored internally. The
    redacted copy is also wrapped in prompt_guard delimiters before it's
    added to the conversation, and the raw text is scanned for common
    prompt-injection phrasing — a match is logged as an
    "injection_flagged" event for staff visibility, but the message is
    still processed normally (see prompt_guard.py for why).
    """

    conversation = build_conversation_from_events(conn, case_id)
    redacted_message = redact_text(message_text)
    wrapped_message = prompt_guard.wrap_customer_text(redacted_message)
    conversation.append({"role": "user", "content": wrapped_message})
    insert_event(conn, case_id, "customer_message", {"text": message_text})
    insert_event(conn, case_id, "llm_audit", {"channel": "customer_message", "sent_to_llm": wrapped_message})

    injection_hits = prompt_guard.detect_injection(message_text)
    if injection_hits:
        insert_event(conn, case_id, "injection_flagged", {"patterns": injection_hits})

    tool_dispatch = build_tool_dispatch(customer_id)
    reply, _conversation, steps, usage = run_agent(conversation, tool_dispatch)

    conn.execute(
        "INSERT INTO [token_usage] ([case_id], [created_at], [prompt_tokens], [completion_tokens], [total_tokens], [api_calls]) VALUES (?, ?, ?, ?, ?, ?)",
        (case_id, datetime.now(), usage["prompt_tokens"], usage["completion_tokens"], usage["total_tokens"], usage["api_calls"]),
    )

    new_status = None
    new_team = None
    decision_tool_name = None
    decision_result = None

    for step in steps:
        if step["type"] == "tool_call":
            insert_event(
                conn, case_id, "tool_call",
                {
                    "tool": step["tool"],
                    "args": step["args"],
                    # Display-only label for the live activity indicator —
                    # see agent_persona.py. Doesn't affect agent behaviour.
                    "activity": agent_persona.activity_for_tool(step["tool"]),
                },
            )
        elif step["type"] == "tool_result":
            insert_event(
                conn, case_id, "tool_result",
                {"tool": step["tool"], "result": step["result"], "sent_to_llm": step.get("sent_to_llm")},
            )
            if step["tool"] in DECISION_TOOLS and not (
                isinstance(step["result"], dict) and step["result"].get("error")
            ):
                decision_tool_name = step["tool"]
                decision_result = step["result"]
                if step["tool"] == "ask_customer":
                    new_status = "needs_customer_input"
                elif step["tool"] == "escalate_case":
                    new_status = "escalated"
                    new_team = step["result"].get("team")
                elif step["tool"] == "close_case":
                    new_status = "closed_no_issue"

    # --- Deterministic policy layer + human-approval gate ---------------
    # Only relevant once the agent has actually reached escalate/close
    # this turn — ask_customer is never gated (see policy_engine.py) and
    # neither is a turn where the model gave no decision tool at all.
    if decision_tool_name and new_status != "needs_customer_input":
        category = policy_engine.infer_category(steps)
        override = policy_engine.evaluate_rules(steps, category, decision_tool_name, decision_result)

        if override:
            insert_event(conn, case_id, "policy_override", {
                "rule": override["rule"],
                "original_decision": decision_tool_name,
                "original_result": decision_result,
                "forced_team": override["team"],
                "reason": override["reason"],
            })
            new_status = "escalated"
            new_team = override["team"]
            effective_decision_tool = "escalate_case"
            proposed_reason = override["reason"]
        else:
            effective_decision_tool = decision_tool_name
            proposed_reason = (decision_result or {}).get("reason", "")

        if policy_engine.needs_approval(effective_decision_tool, new_team, category):
            insert_event(conn, case_id, "pending_decision", {
                "proposed_status": new_status,
                "proposed_team": new_team,
                "reason": proposed_reason,
                "category": category,
            })
            insert_event(conn, case_id, "agent_message_pending", {"text": reply})
            new_status = "pending_review"
            reply = HOLDING_MESSAGE

    insert_event(conn, case_id, "agent_message", {"text": reply})

    now = datetime.now()
    if new_status:
        if new_team:
            conn.execute(
                "UPDATE [cases] SET [status] = ?, [team] = ?, [status_source] = 'agent', [updated_at] = ? WHERE [id] = ?",
                (new_status, new_team, now, case_id),
            )
        else:
            conn.execute(
                "UPDATE [cases] SET [status] = ?, [status_source] = 'agent', [updated_at] = ? WHERE [id] = ?",
                (new_status, now, case_id),
            )
    else:
        conn.execute(
            "UPDATE [cases] SET [updated_at] = ? WHERE [id] = ?",
            (now, case_id),
        )

    conn.commit()

    row = conn.execute("SELECT [status], [team] FROM [cases] WHERE [id] = ?", (case_id,)).fetchone()
    return reply, row["status"], row["team"]

# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------

@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"}), 200

@app.route("/health/ready", methods=["GET"])
def readiness():
    try:
        conn = psycopg2.connect(
            get_connection_string(),
            connect_timeout=2
        )
        conn.close()
        return jsonify({"status": "ready"}), 200

    except psycopg2.Error:
        app.logger.warning("Readiness check failed: PostgreSQL unavailable")
        return jsonify({"status": "not ready"}), 503

# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    if session.get("role") == "customer":
        return redirect(url_for("customer_cases"))
    if session.get("role") == "staff":
        return redirect(url_for("staff_cases"))
    return redirect(url_for("login_customer"))


@app.route("/login/customer", methods=["GET", "POST"])
@limiter.limit("10 per minute")  # throttles mobile/OTP brute-forcing
def login_customer():
    error = None

    # Resuming an in-progress OTP verification (e.g. after a refresh)?
    pending_id = session.get("otp_pending_customer_id")
    pending_mobile = session.get("otp_pending_mobile")
    otp_step = bool(pending_id and pending_mobile)

    if request.method == "POST":
        step = request.form.get("step", "request_otp")

        if step == "change_number":
            session.pop("otp_pending_customer_id", None)
            session.pop("otp_pending_mobile", None)
            return redirect(url_for("login_customer"))

        if step == "request_otp":
            mobile = request.form.get("mobile", "").strip()
            conn = get_db()
            try:
                row = conn.execute(
                    "SELECT [id], [name], [mobile] FROM [customers] WHERE [mobile] = ?",
                    (mobile,),
                ).fetchone()
            finally:
                conn.close()

            if not row:
                error = "Enter a valid registered mobile number."
                otp_step = False
                session.pop("otp_pending_customer_id", None)
                session.pop("otp_pending_mobile", None)
                session.pop("otp_pending_customer_name", None)
            else:
                # Prototype only: no real SMS is sent. The OTP is fixed at
                # DEMO_OTP for every customer. See README before using this
                # anywhere beyond a demo.
                session["otp_pending_customer_id"] = row["id"]
                session["otp_pending_mobile"] = row["mobile"]
                session["otp_pending_customer_name"] = row["name"]
                pending_mobile = row["mobile"]
                otp_step = True

        elif step == "verify_otp":
            if not otp_step:
                return redirect(url_for("login_customer"))

            otp = request.form.get("otp", "").strip()

            if APP_ENV != "development":
                error = "Customer OTP authentication is not configured."
            elif otp == DEMO_OTP:
                verified_customer_name = session.get("otp_pending_customer_name")
                session.clear()
                session["role"] = "customer"
                session["customer_id"] = pending_id
                session["customer_name"] = verified_customer_name
                return redirect(url_for("customer_cases"))

            error = "Invalid OTP. Please try again."

    return render_template(
        "login.html",
        portal="customer",
        no_shell=True,
        error=error,
        otp_step=otp_step,
        masked_mobile=mask_mobile(pending_mobile) if pending_mobile else None
    )


@app.route("/login/staff", methods=["GET", "POST"])
@limiter.limit("10 per minute")  # throttles password brute-forcing
def login_staff():
    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        conn = get_db()
        try:
            row = conn.execute("SELECT * FROM [staff] WHERE [username] = ?", (username,)).fetchone()
        finally:
            conn.close()
        if row and check_password_hash(row["password_hash"], password):
            session.clear()
            session["role"] = "staff"
            session["staff_id"] = row["id"]
            session["staff_name"] = row["name"]
            session["staff_username"] = row["username"]
            return redirect(url_for("staff_cases"))
        error = "Invalid username or password."
    return render_template("login.html", portal="staff", no_shell=True, error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login_customer"))


# ---------------------------------------------------------------------------
# Customer screens
# ---------------------------------------------------------------------------

@app.route("/customer/new")
@require_customer
def customer_new():
    return render_template(
        "customer_new.html", portal="customer", active="new", display_name=session["customer_name"]
    )


@app.route("/customer/cases")
@require_customer
def customer_cases():
    return render_template(
        "customer_cases.html", portal="customer", active="cases", display_name=session["customer_name"]
    )


@app.route("/customer/cases/<int:case_id>")
@require_customer
def customer_case_detail(case_id):
    conn = get_db()
    try:
        case = get_case_or_none(conn, case_id)
    finally:
        conn.close()
    if not case or case["customer_id"] != session["customer_id"]:
        return render_template(
            "customer_cases.html", portal="customer", active="cases",
            display_name=session["customer_name"], not_found=True,
        ), 404
    return render_template(
        "customer_case_detail.html", portal="customer", active="cases",
        display_name=session["customer_name"], case_id=case_id,
    )


# ---------------------------------------------------------------------------
# Staff screens
# ---------------------------------------------------------------------------

@app.route("/staff/new")
@require_staff
def staff_new():
    return render_template(
        "staff_new.html", portal="staff", active="new", display_name=session["staff_name"]
    )


@app.route("/staff/cases")
@require_staff
def staff_cases():
    return render_template(
        "staff_cases.html", portal="staff", active="cases",
        display_name=session["staff_name"], teams=TEAMS, statuses=STATUSES,
    )


@app.route("/staff/cases/<int:case_id>")
@require_staff
def staff_case_detail(case_id):
    conn = get_db()
    try:
        case = get_case_or_none(conn, case_id)
    finally:
        conn.close()
    if not case:
        return render_template(
            "staff_cases.html", portal="staff", active="cases",
            display_name=session["staff_name"], teams=TEAMS, statuses=STATUSES, not_found=True,
        ), 404
    return render_template(
        "staff_case_detail.html",
        portal="staff", active="cases",
        display_name=session["staff_name"],
        case_id=case_id,
        teams=TEAMS,
        statuses=STATUSES,
    )


@app.route("/staff/reports/tokens")
@require_staff
def staff_token_report():
    return render_template(
        "staff_token_report.html", portal="staff", active="reports",
        display_name=session["staff_name"], teams=TEAMS,
    )


# ---------------------------------------------------------------------------
# API: cases
# ---------------------------------------------------------------------------

@app.route("/api/cases", methods=["POST"])
@limiter.limit("20 per minute")  # each call triggers one or more LLM API calls
@require_any_api
def api_create_case():
    body = request.get_json(silent=True) or {}
    query_text = (body.get("query_text") or "").strip()
    if not query_text:
        return jsonify({"error": "query_text is required"}), 400

    if session.get("role") == "customer":
        customer_id = session["customer_id"]
        created_by = "customer"
    else:
        customer_id = body.get("customer_id")
        if not customer_id:
            return jsonify({"error": "customer_id is required when staff raises a case on a customer's behalf"}), 400
        created_by = "staff"

    conn = get_db()
    try:
        customer = conn.execute("SELECT [id], [name] FROM [customers] WHERE [id] = ?", (customer_id,)).fetchone()
        if not customer:
            return jsonify({"error": "Customer not found"}), 404

        now = datetime.now()
        cur = conn.execute(
            """INSERT INTO [cases]
               ([customer_id], [query_text], [status], [status_source], [created_by], [created_at], [updated_at])
               VALUES (?, ?, 'open', 'agent', ?, ?, ?)""",
            (customer_id, query_text, created_by, now, now),
        )
        case_id = cur.lastrowid
        conn.commit()

        reply, status, team = run_case_turn(conn, case_id, customer_id, query_text)

        return jsonify(
            {
                "case_id": case_id,
                "reply": reply,
                "status": status,
                "team": team,
                "customer": {"id": customer["id"], "name": customer["name"]},
            }
        )
    finally:
        conn.close()


@app.route("/api/cases", methods=["GET"])
@require_any_api
def api_list_cases():
    conn = get_db()
    try:
        params = []
        where = []

        if session.get("role") == "customer":
            where.append("[cases].[customer_id] = ?")
            params.append(session["customer_id"])
        else:
            status_filter = request.args.get("status")
            team_filter = request.args.get("team")
            q = request.args.get("q", "").strip()
            if status_filter:
                where.append("[cases].[status] = ?")
                params.append(status_filter)
            if team_filter:
                where.append("[cases].[team] = ?")
                params.append(team_filter)
            if q:
                where.append(
                    "([customers].[name] LIKE ? OR [customers].[mobile] LIKE ? OR [customers].[account_no] LIKE ? OR [cases].[query_text] LIKE ?)"
                )
                like = f"%{q}%"
                params.extend([like, like, like, like])

        sql = """
            SELECT [cases].*, [customers].[name] AS customer_name, [customers].[mobile] AS customer_mobile
            FROM [cases]
            INNER JOIN [customers] ON [customers].[id] = [cases].[customer_id]
        """
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY [cases].[updated_at] DESC"

        rows = conn.execute(sql, params).fetchall()
        return jsonify({"cases": [dict(r) for r in rows]})
    finally:
        conn.close()


def _can_view_case(conn, case_id):
    case = get_case_or_none(conn, case_id)
    if not case:
        return None
    if session.get("role") == "customer" and case["customer_id"] != session["customer_id"]:
        return None
    return case


@app.route("/api/cases/<int:case_id>/events", methods=["GET"])
@require_any_api
def api_case_events(case_id):
    conn = get_db()
    try:
        case = _can_view_case(conn, case_id)
        if not case:
            return jsonify({"error": "Not found"}), 404

        customer = conn.execute(
            "SELECT [id], [name], [mobile], [account_no], [email], [segment] FROM [customers] WHERE [id] = ?",
            (case["customer_id"],),
        ).fetchone()

        rows = conn.execute(
            "SELECT [id], [event_type], [content], [created_at] FROM [case_events] WHERE [case_id] = ? ORDER BY [id] ASC",
            (case_id,),
        ).fetchall()
        events = []
        for r in rows:
            events.append(
                {
                    "id": r["id"],
                    "event_type": r["event_type"],
                    "content": json.loads(r["content"]),
                    "created_at": r["created_at"],
                }
            )

        return jsonify({"case": case, "customer": dict(customer) if customer else None, "events": events})
    finally:
        conn.close()


@app.route("/api/cases/<int:case_id>/reply", methods=["POST"])
@limiter.limit("30 per minute")  # each call triggers one or more LLM API calls
@require_any_api
def api_case_reply(case_id):
    body = request.get_json(silent=True) or {}
    message_text = (body.get("message") or "").strip()
    if not message_text:
        return jsonify({"error": "message is required"}), 400

    conn = get_db()
    try:
        case = _can_view_case(conn, case_id)
        if not case:
            return jsonify({"error": "Not found"}), 404

        if case["status"] in TERMINAL_STATUSES:
            return jsonify({"error": "This case is closed and can no longer be replied to."}), 409

        # needs_customer_input -> back to open on reply, per the finalized
        # status flow, before the agent re-evaluates.
        if case["status"] == "needs_customer_input":
            conn.execute(
                "UPDATE [cases] SET [status] = 'open', [updated_at] = ? WHERE [id] = ?",
                (datetime.now(), case_id),
            )
            conn.commit()

        reply, status, team = run_case_turn(conn, case_id, case["customer_id"], message_text)
        return jsonify({"reply": reply, "status": status, "team": team})
    finally:
        conn.close()


@app.route("/api/cases/<int:case_id>/override", methods=["POST"])
@require_staff_api
def api_case_override(case_id):
    body = request.get_json(silent=True) or {}
    new_status = body.get("status")
    new_team = body.get("team") or None
    note = (body.get("note") or "").strip()

    if new_status and new_status not in STATUSES:
        return jsonify({"error": f"status must be one of {STATUSES}"}), 400
    if new_team and new_team not in TEAMS:
        return jsonify({"error": f"team must be one of {TEAMS}"}), 400

    conn = get_db()
    try:
        case = get_case_or_none(conn, case_id)
        if not case:
            return jsonify({"error": "Not found"}), 404

        old_status, old_team = case["status"], case["team"]
        final_status = new_status or old_status
        final_team = new_team if new_team is not None else old_team

        # If staff are overriding a case that was held for approval, the
        # agent's original (held-back) message has never been shown to
        # the customer yet. Release it now, alongside the override note —
        # same "original verdict always stays visible" principle as any
        # other override, just applied before first customer visibility
        # instead of after.
        if old_status == "pending_review":
            pending_rows = conn.execute(
                "SELECT [content] FROM [case_events] WHERE [case_id] = ? AND [event_type] = 'agent_message_pending' ORDER BY [id] DESC",
                (case_id,),
            ).fetchall()
            if pending_rows:
                pending_text = json.loads(pending_rows[0]["content"]).get("text")
                if pending_text:
                    insert_event(conn, case_id, "agent_message", {"text": pending_text})

        # Rephrase the internal note into a short customer-safe explanation
        # instead of asking staff to write a second, separate customer-
        # facing field — only bother when there's actually a note and the
        # override is landing on a closed/resolved status (an in-progress
        # reassignment has nothing worth explaining to the customer yet).
        # Best-effort: rephrase_for_customer() returns None on any failure
        # (Ollama down, bad response, etc), and the customer UI already
        # falls back to its existing generic "reviewed and updated" message
        # when customer_note is absent - a slow/broken model call here must
        # never block a staff override from completing.
        customer_note = None
        if note and final_status in TERMINAL_STATUSES:
            customer_note = rephrase_for_customer(note)
            if customer_note:
                # Defense in depth: the model is instructed not to include
                # account/transaction numbers etc, but instruction-
                # following isn't a guarantee - run it through the same
                # redaction pass used on customer-typed free text before
                # this ever reaches the customer's screen.
                customer_note = redact_text(customer_note)

        insert_event(
            conn,
            case_id,
            "staff_override",
            {
                "old_status": old_status,
                "new_status": final_status,
                "old_team": old_team,
                "new_team": final_team,
                "staff": session["staff_username"],
                "note": note,
                "customer_note": customer_note,
            },
        )
        conn.execute(
            "UPDATE [cases] SET [status] = ?, [team] = ?, [status_source] = 'staff', [updated_at] = ? WHERE [id] = ?",
            (final_status, final_team, datetime.now(), case_id),
        )
        conn.commit()
        return jsonify({"status": final_status, "team": final_team})
    finally:
        conn.close()


@app.route("/api/cases/<int:case_id>/approve", methods=["POST"])
@require_staff_api
def api_case_approve(case_id):
    """Releases a case held in pending_review exactly as the agent
    proposed it: applies the proposed status/team, and reveals the
    agent's original (previously hidden) message to the customer.
    status_source stays 'agent' — approving isn't a correction, just a
    release, so it still counts as an accurate agent decision in the
    token/accuracy report. To change the outcome instead of approving
    it, use /api/cases/<id>/override, which works on a pending_review
    case too and releases the held message alongside the override note.
    """
    body = request.get_json(silent=True) or {}
    note = (body.get("note") or "").strip()

    conn = get_db()
    try:
        case = get_case_or_none(conn, case_id)
        if not case:
            return jsonify({"error": "Not found"}), 404
        if case["status"] != "pending_review":
            return jsonify({"error": "This case is not awaiting review."}), 409

        rows = conn.execute(
            "SELECT [event_type], [content] FROM [case_events] WHERE [case_id] = ? ORDER BY [id] DESC",
            (case_id,),
        ).fetchall()
        pending_decision = None
        pending_message = None
        for r in rows:
            content = json.loads(r["content"])
            if pending_message is None and r["event_type"] == "agent_message_pending":
                pending_message = content.get("text")
            if pending_decision is None and r["event_type"] == "pending_decision":
                pending_decision = content
            if pending_decision and pending_message is not None:
                break

        if not pending_decision:
            return jsonify({"error": "No pending decision found for this case."}), 409

        final_status = pending_decision["proposed_status"]
        final_team = pending_decision.get("proposed_team")

        insert_event(conn, case_id, "case_approved", {
            "staff": session["staff_username"],
            "approved_status": final_status,
            "approved_team": final_team,
            "note": note,
        })
        if pending_message:
            insert_event(conn, case_id, "agent_message", {"text": pending_message})

        conn.execute(
            "UPDATE [cases] SET [status] = ?, [team] = ?, [status_source] = 'agent', [updated_at] = ? WHERE [id] = ?",
            (final_status, final_team, datetime.now(), case_id),
        )
        conn.commit()
        return jsonify({"status": final_status, "team": final_team})
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# API: staff customer picker (for raising a case on a customer's behalf)
# ---------------------------------------------------------------------------

@app.route("/api/customers/search", methods=["GET"])
@require_staff_api
def api_customer_search():
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify({"customers": []})
    conn = get_db()
    try:
        like = f"%{q}%"
        rows = conn.execute(
            """
            SELECT TOP 8 [id], [name], [mobile], [account_no], [segment]
            FROM [customers]
            WHERE [name] LIKE ? OR [mobile] LIKE ? OR [account_no] LIKE ?
            ORDER BY [name]
            """,
            (like, like, like),
        ).fetchall()
        return jsonify({"customers": [dict(r) for r in rows]})
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# API: voice (STT/TTS) — both run locally (faster-whisper / Piper), no
# external speech API or docker-compose entry needed for these; see
# stt_service.py / tts_service.py for the CPU-only model config.
# ---------------------------------------------------------------------------

@app.route("/api/stt", methods=["POST"])
@limiter.limit("20 per minute")
@require_any_api
def api_speech_to_text():
    audio_file = request.files.get("audio")
    if not audio_file:
        return jsonify({"error": "No audio file uploaded (expected multipart field 'audio')"}), 400

    import tempfile
    import stt_service

    suffix = os.path.splitext(audio_file.filename or "")[1] or ".webm"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        audio_file.save(tmp.name)
        tmp_path = tmp.name

    try:
        text = stt_service.transcribe(tmp_path)
        return jsonify({"text": text})
    except Exception as exc:  # noqa: BLE001 - surface a usable error to the UI
        return jsonify({"error": f"Speech-to-text failed: {exc}"}), 500
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


@app.route("/api/tts", methods=["POST"])
@limiter.limit("30 per minute")
@require_any_api
def api_text_to_speech():
    body = request.get_json(silent=True) or {}
    text = (body.get("text") or "").strip()
    if not text:
        return jsonify({"error": "text is required"}), 400
    # A chat reply is at most a few sentences, but cap it defensively —
    # this endpoint synthesizes audio synchronously and shouldn't be
    # usable to tie up the process with an arbitrarily long request.
    text = text[:2000]

    import tts_service
    from flask import Response

    try:
        wav_bytes = tts_service.synthesize_wav_bytes(text)
        return Response(wav_bytes, mimetype="audio/wav")
    except Exception as exc:  # noqa: BLE001 - surface a usable error to the UI
        import traceback
        traceback.print_exc()  # full traceback goes to the server console/terminal running `python app.py`
        return jsonify({"error": f"Text-to-speech failed: {exc}"}), 500


# ---------------------------------------------------------------------------
# API: unmatched inbound emails (from email_channel.py) — an email whose
# From address didn't match any customers.email, so it couldn't be
# auto-linked to a case. Staff can review and manually link one to a
# customer, which opens a case and runs it through the normal agent turn
# exactly like any other case.
# ---------------------------------------------------------------------------

@app.route("/api/emails/unmatched", methods=["GET"])
@require_staff_api
def api_unmatched_emails():
    conn = get_db()
    try:
        rows = conn.execute(
            """
            SELECT [id], [from_addr], [subject], [message_id], [body_text], [status], [received_at]
            FROM [unmatched_emails]
            WHERE [status] = 'unresolved'
            ORDER BY [received_at] DESC
            """
        ).fetchall()
        return jsonify({"emails": [dict(r) for r in rows]})
    finally:
        conn.close()


@app.route("/api/emails/unmatched/<int:email_id>/link", methods=["POST"])
@require_staff_api
def api_link_unmatched_email(email_id):
    body = request.get_json(silent=True) or {}
    customer_id = body.get("customer_id")
    if not customer_id:
        return jsonify({"error": "customer_id is required"}), 400

    # Local import — same reasoning as email_channel.process_one_email:
    # keeps the one-directional import (email_channel depends on app, not
    # the other way round) from becoming circular at module load time.
    from email_channel import send_email, record_email_case_map, _reply_subject

    conn = get_db()
    try:
        row = conn.execute(
            "SELECT * FROM [unmatched_emails] WHERE [id] = ? AND [status] = 'unresolved'",
            (email_id,),
        ).fetchone()
        if not row:
            return jsonify({"error": "Not found, or already resolved"}), 404

        customer = conn.execute("SELECT [id], [name] FROM [customers] WHERE [id] = ?", (customer_id,)).fetchone()
        if not customer:
            return jsonify({"error": "Customer not found"}), 404

        now = datetime.now()
        cur = conn.execute(
            """INSERT INTO [cases]
               ([customer_id], [query_text], [status], [status_source], [created_by], [created_at], [updated_at])
               VALUES (?, ?, 'open', 'agent', 'email', ?, ?)""",
            (customer_id, row["body_text"], now, now),
        )
        case_id = cur.lastrowid
        conn.commit()

        reply, status, team = run_case_turn(conn, case_id, customer_id, row["body_text"])

        record_email_case_map(conn, case_id, row["message_id"], "inbound")
        new_msg_id = send_email(
            row["from_addr"],
            _reply_subject(row["subject"]),
            reply,
            in_reply_to=row["message_id"],
            references=[row["message_id"]],
        )
        record_email_case_map(conn, case_id, new_msg_id, "outbound")

        conn.execute("UPDATE [unmatched_emails] SET [status] = 'linked' WHERE [id] = ?", (email_id,))
        conn.commit()

        return jsonify({"case_id": case_id, "reply": reply, "status": status, "team": team})
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# API: token usage / accuracy report
# ---------------------------------------------------------------------------

# Only these statuses represent a completed agent decision; "open" and
# "needs_customer_input" haven't reached a resolution yet, so there's
# nothing to grade accuracy on.
DECIDED_STATUSES = ("escalated", "closed_no_issue", "resolved")


@app.route("/api/reports/tokens", methods=["GET"])
@require_staff_api
def api_token_report():
    conn = get_db()
    try:
        rows = conn.execute(
            """
            SELECT
                [cases].[id] AS case_id,
                [cases].[status] AS status,
                [cases].[team] AS team,
                [cases].[status_source] AS status_source,
                [cases].[created_at] AS created_at,
                [customers].[name] AS customer_name,
                [customers].[mobile] AS customer_mobile,
                [t].[turns] AS turns,
                [t].[prompt_tokens] AS prompt_tokens,
                [t].[completion_tokens] AS completion_tokens,
                [t].[total_tokens] AS total_tokens
            FROM [cases]
            INNER JOIN [customers] ON [customers].[id] = [cases].[customer_id]
            INNER JOIN (
                SELECT [case_id],
                       COUNT(*) AS turns,
                       SUM([prompt_tokens]) AS prompt_tokens,
                       SUM([completion_tokens]) AS completion_tokens,
                       SUM([total_tokens]) AS total_tokens
                FROM [token_usage]
                GROUP BY [case_id]
            ) AS [t] ON [t].[case_id] = [cases].[id]
            ORDER BY [total_tokens] DESC
            """
        ).fetchall()

        cases = []
        decided_count = 0
        accurate_count = 0
        total_prompt = total_completion = total_tokens = 0

        for r in rows:
            d = dict(r)
            is_decided = d["status"] in DECIDED_STATUSES
            accurate = None
            if is_decided:
                decided_count += 1
                accurate = d["status_source"] == "agent"
                if accurate:
                    accurate_count += 1
            d["accurate"] = accurate  # True / False / None (not yet decided)
            total_prompt += d["prompt_tokens"] or 0
            total_completion += d["completion_tokens"] or 0
            total_tokens += d["total_tokens"] or 0
            cases.append(d)

        summary = {
            "case_count": len(cases),
            "total_prompt_tokens": total_prompt,
            "total_completion_tokens": total_completion,
            "total_tokens": total_tokens,
            "avg_tokens_per_case": round(total_tokens / len(cases), 0) if cases else 0,
            "decided_count": decided_count,
            "accurate_count": accurate_count,
            # Accuracy here means "the agent's own decision stood without a
            # staff correction" — it's a proxy signal, not independently
            # verified ground truth. See README for the exact definition.
            "accuracy_pct": round((accurate_count / decided_count) * 100, 1) if decided_count else None,
        }

        return jsonify({"cases": cases, "summary": summary})
    finally:
        conn.close()


if __name__ == "__main__":
    try:
        _startup_conn = get_db()
        _startup_conn.close()
        print(f"Connected to PostgreSQL ({DB_PATH})")
    except Exception as exc:  # noqa: BLE001 - this is a startup diagnostic, not a request path
        print(f"WARNING: could not connect to PostgreSQL ({DB_PATH}): {exc}")
        print("Check PG_HOST/PG_PORT/PG_DATABASE/PG_USER/PG_PASSWORD (or PG_DSN) in .env, "
              "then run `python init_db.py` once the server is reachable.")
    # threaded=True: each request runs in its own thread. This isn't just
    # a nice-to-have — the live activity indicator (agent_persona.py)
    # depends on it. While a reply is being processed (potentially
    # several seconds across multiple LLM/tool calls), the browser opens
    # a second, concurrent connection to poll GET /api/cases/<id>/events
    # so it can show what the agent is doing in near-real time. Without
    # threaded=True, Werkzeug's dev server would queue that polling
    # request behind the in-flight POST and the indicator would never
    # update until the whole turn was already done.
    app.run(host="0.0.0.0", port=5000, debug=True, threaded=True)
