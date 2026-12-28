"""
Email channel for the CQR Banking Assistant.

Lets a customer report (and continue) a case entirely by email, using the
SAME case engine as the web portal — no separate logic path. Every email
turn ends up calling app.run_case_turn() exactly like
POST /api/cases and POST /api/cases/<id>/reply do, so the agent, the
policy layer, the approval gate, redaction, and the case_events audit
trail all behave identically regardless of which channel a message came
in on.

Design summary (matches the three decisions confirmed before this was
built):
  1. Transport: IMAP polling (imaplib, stdlib) + SMTP sending (smtplib,
     stdlib). No paid/external email service required. A poller
     (email_poller.py) calls poll_once() on a timer; nothing here starts
     its own scheduler, so it can also be driven by cron/Task Scheduler
     if you'd rather not run a long-lived loop process.
  2. Customer identification: the inbound From address is matched against
     customers.email. If nothing matches, we do NOT guess or create a
     case — the email is stored in unmatched_emails for a staff member to
     manually link (see app.py's /api/emails/unmatched* routes), and the
     sender gets a polite holding reply.
  3. Threading: every outbound email's Message-ID is recorded in
     email_case_map against the case it belongs to. An inbound email's
     In-Reply-To / References headers are checked against that table to
     find the case it's replying to, so customers don't need to keep a
     case number in the subject line. New (non-reply) emails create a new
     case instead.

Nothing here talks to psycopg2/Postgres directly except through db.get_db(),
same as app.py.
"""
import os
import re
import smtplib
import imaplib
import email
import email.utils
import uuid
from datetime import datetime
from email.message import EmailMessage
from email.header import decode_header, make_header

from db import get_db

# ---------------------------------------------------------------------------
# Config — all read from the same .env the rest of the app already uses.
# See env.example for the full list with comments.
# ---------------------------------------------------------------------------

IMAP_HOST = os.getenv("EMAIL_IMAP_HOST", "")
IMAP_PORT = int(os.getenv("EMAIL_IMAP_PORT", "993"))
IMAP_USERNAME = os.getenv("EMAIL_IMAP_USERNAME", "")
IMAP_PASSWORD = os.getenv("EMAIL_IMAP_PASSWORD", "")
IMAP_FOLDER = os.getenv("EMAIL_IMAP_FOLDER", "INBOX")

SMTP_HOST = os.getenv("EMAIL_SMTP_HOST", "")
SMTP_PORT = int(os.getenv("EMAIL_SMTP_PORT", "465"))
SMTP_USERNAME = os.getenv("EMAIL_SMTP_USERNAME", IMAP_USERNAME)
SMTP_PASSWORD = os.getenv("EMAIL_SMTP_PASSWORD", IMAP_PASSWORD)

# What the customer sees in "From:" and what case emails are threaded/sent
# under. Defaults to the mailbox account itself.
FROM_ADDRESS = os.getenv("EMAIL_FROM_ADDRESS", SMTP_USERNAME)
FROM_NAME = os.getenv("EMAIL_FROM_NAME", "CQR Banking Assistant")

# Domain used to build our own Message-IDs, e.g. <uuid@cqr.example.com>.
MESSAGE_ID_DOMAIN = os.getenv("EMAIL_MESSAGE_ID_DOMAIN", "cqr.local")

POLL_INTERVAL_SECONDS = int(os.getenv("EMAIL_POLL_INTERVAL_SECONDS", "60"))

TERMINAL_STATUSES = {"closed_no_issue", "resolved"}

NOT_REGISTERED_REPLY = (
    "Thanks for writing in. We couldn't match {addr} to a registered "
    "account, so we're unable to open a case automatically from this "
    "address. A member of our team will follow up shortly — or you can "
    "log in to the customer portal with your registered mobile number to "
    "raise this directly."
)

CASE_CLOSED_REPLY = (
    "This case (Case #{case_id}) is already marked as {status} and can't "
    "be reopened by replying to this email. If this is a new or ongoing "
    "issue, please describe it in a new email or contact us through the "
    "customer portal and we'll open a fresh case for you."
)


# ---------------------------------------------------------------------------
# IMAP: fetch new inbound mail
# ---------------------------------------------------------------------------

def _connect_imap():
    if not IMAP_HOST or not IMAP_USERNAME:
        raise RuntimeError(
            "EMAIL_IMAP_HOST / EMAIL_IMAP_USERNAME are not configured — "
            "see env.example."
        )
    conn = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT)
    conn.login(IMAP_USERNAME, IMAP_PASSWORD)
    conn.select(IMAP_FOLDER)
    return conn


def _decode_str(value):
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _get_plain_text_body(msg):
    """Prefer text/plain; fall back to a crude HTML-tag strip of
    text/html. Either way, cut off quoted history below the customer's
    new text (see _strip_quoted) so old replies aren't re-sent to the LLM
    on every follow-up."""
    body = None
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "")
            if ctype == "text/plain" and "attachment" not in disp:
                body = part.get_payload(decode=True)
                charset = part.get_content_charset() or "utf-8"
                body = body.decode(charset, errors="replace")
                break
        if body is None:
            for part in msg.walk():
                ctype = part.get_content_type()
                disp = str(part.get("Content-Disposition") or "")
                if ctype == "text/html" and "attachment" not in disp:
                    raw = part.get_payload(decode=True)
                    charset = part.get_content_charset() or "utf-8"
                    html = raw.decode(charset, errors="replace")
                    body = re.sub(r"<[^>]+>", " ", html)
                    break
    else:
        raw = msg.get_payload(decode=True)
        charset = msg.get_content_charset() or "utf-8"
        body = raw.decode(charset, errors="replace") if raw else ""

    return _strip_quoted(body or "").strip()


_QUOTE_MARKERS = re.compile(
    r"(\n\s*On .{0,120} wrote:\s*\n)"          # "On <date>, X wrote:"
    r"|(\n-{2,}\s*Original Message\s*-{2,})"    # Outlook-style
    r"|(\n_{5,}\n)"                             # Outlook signature divider
    r"|(\nFrom:\s?.+\nSent:\s?.+\nTo:\s?.+)",   # Outlook quoted header block
    re.IGNORECASE,
)


def _strip_quoted(text):
    match = _QUOTE_MARKERS.search(text)
    if match:
        text = text[: match.start()]
    # Drop leading "> " quoted lines that survive without a marker above.
    lines = [ln for ln in text.split("\n") if not ln.strip().startswith(">")]
    return "\n".join(lines)


def _parse_references(msg):
    refs = (msg.get("References") or "").split()
    in_reply_to = (msg.get("In-Reply-To") or "").strip()
    if in_reply_to and in_reply_to not in refs:
        refs.append(in_reply_to)
    return refs


def fetch_unseen_emails():
    """Returns a list of dicts (one per unseen inbound email) and marks
    each as \\Seen once read. Does not process/route them — that's
    process_inbox()'s job, kept separate so it's easy to unit test
    parsing without a real mailbox."""
    conn = _connect_imap()
    parsed = []
    try:
        status, data = conn.search(None, "UNSEEN")
        if status != "OK":
            return []
        for num in data[0].split():
            status, msg_data = conn.fetch(num, "(RFC822)")
            if status != "OK" or not msg_data or msg_data[0] is None:
                continue
            raw = msg_data[0][1]
            msg = email.message_from_bytes(raw)

            from_name, from_addr = email.utils.parseaddr(msg.get("From", ""))
            parsed.append(
                {
                    "from_addr": (from_addr or "").strip().lower(),
                    "subject": _decode_str(msg.get("Subject", "")),
                    "message_id": (msg.get("Message-ID") or "").strip(),
                    "references": _parse_references(msg),
                    "body_text": _get_plain_text_body(msg),
                }
            )
            # Mark seen so a re-poll doesn't reprocess it. If you'd rather
            # keep the mailbox untouched, switch to storing processed
            # Message-IDs in a table instead and skip this line.
            conn.store(num, "+FLAGS", "\\Seen")
    finally:
        try:
            conn.close()
        except Exception:
            pass
        conn.logout()
    return parsed


# ---------------------------------------------------------------------------
# SMTP: send the agent's reply back as an email
# ---------------------------------------------------------------------------

def _new_message_id():
    return f"<{uuid.uuid4()}@{MESSAGE_ID_DOMAIN}>"


def send_email(to_addr, subject, body_text, in_reply_to=None, references=None):
    """Sends a plain-text email and returns the Message-ID we generated
    for it (record this in email_case_map so a customer's reply threads
    back correctly)."""
    if not SMTP_HOST or not FROM_ADDRESS:
        raise RuntimeError(
            "EMAIL_SMTP_HOST / EMAIL_FROM_ADDRESS are not configured — "
            "see env.example."
        )

    msg = EmailMessage()
    msg["From"] = f"{FROM_NAME} <{FROM_ADDRESS}>"
    msg["To"] = to_addr
    msg["Subject"] = subject
    new_id = _new_message_id()
    msg["Message-ID"] = new_id
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = " ".join(references)
    msg.set_content(body_text)

    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT) as smtp:
        smtp.login(SMTP_USERNAME, SMTP_PASSWORD)
        smtp.send_message(msg)

    return new_id


# ---------------------------------------------------------------------------
# Threading / customer lookup helpers (DB-backed)
# ---------------------------------------------------------------------------

def record_email_case_map(conn, case_id, message_id, direction):
    if not message_id:
        return
    conn.execute(
        "INSERT INTO [email_case_map] ([case_id], [message_id], [direction], [created_at]) VALUES (?, ?, ?, ?)",
        (case_id, message_id, direction, datetime.now()),
    )
    conn.commit()


def find_case_id_by_references(conn, references):
    """Checks each header value in `references` (In-Reply-To plus the
    full References chain) against email_case_map and returns the first
    matching case_id, or None if this is a brand-new thread."""
    for msg_id in references:
        row = conn.execute(
            "SELECT [case_id] FROM [email_case_map] WHERE [message_id] = ?",
            (msg_id,),
        ).fetchone()
        if row:
            return row["case_id"]
    return None


def find_customer_by_email(conn, addr):
    if not addr:
        return None
    return conn.execute(
        "SELECT [id], [name], [email] FROM [customers] WHERE LCASE([email]) = ?",
        (addr.lower(),),
    ).fetchone()


def _reply_subject(original_subject):
    original_subject = original_subject or "Your banking query"
    if original_subject.strip().lower().startswith("re:"):
        return original_subject
    return f"Re: {original_subject}"


def record_unmatched_email(conn, incoming):
    conn.execute(
        """INSERT INTO [unmatched_emails]
           ([from_addr], [subject], [message_id], [body_text], [status], [received_at])
           VALUES (?, ?, ?, ?, 'unresolved', ?)""",
        (
            incoming["from_addr"],
            incoming["subject"],
            incoming["message_id"],
            incoming["body_text"],
            datetime.now(),
        ),
    )
    conn.commit()


# ---------------------------------------------------------------------------
# Orchestration — one inbound email in, one outbound reply (usually) out.
# Reuses app.py's run_case_turn/build_tool_dispatch so this is genuinely
# the same case engine as the web portal, not a parallel implementation.
# ---------------------------------------------------------------------------

def process_one_email(conn, incoming):
    """incoming: one dict as produced by fetch_unseen_emails(). Returns a
    short string describing what happened, for logging."""
    # Local import to avoid a circular import at module load time
    # (app.py imports nothing from email_channel, so this is one-directional).
    from app import run_case_turn

    if not incoming["body_text"].strip():
        return f"skipped empty body from {incoming['from_addr']}"

    existing_case_id = find_case_id_by_references(conn, incoming["references"])

    if existing_case_id:
        case = conn.execute(
            "SELECT * FROM [cases] WHERE [id] = ?", (existing_case_id,)
        ).fetchone()
        if not case:
            existing_case_id = None  # stale mapping, fall through to normal handling
        elif case["status"] in TERMINAL_STATUSES:
            reply_body = CASE_CLOSED_REPLY.format(case_id=case["id"], status=case["status"])
            new_id = send_email(
                incoming["from_addr"],
                _reply_subject(incoming["subject"]),
                reply_body,
                in_reply_to=incoming["message_id"],
                references=incoming["references"] + [incoming["message_id"]],
            )
            record_email_case_map(conn, case["id"], new_id, "outbound")
            return f"case {case['id']} is {case['status']}; sent closed-case notice"
        else:
            if case["status"] == "needs_customer_input":
                conn.execute(
                    "UPDATE [cases] SET [status] = 'open', [updated_at] = ? WHERE [id] = ?",
                    (datetime.now(), case["id"]),
                )
                conn.commit()
            reply_text, status, team = run_case_turn(
                conn, case["id"], case["customer_id"], incoming["body_text"]
            )
            _send_case_reply(conn, case["id"], incoming, reply_text)
            return f"replied on existing case {case['id']} (status={status}, team={team})"

    # No matching thread — try to open a brand-new case from this email.
    customer = find_customer_by_email(conn, incoming["from_addr"])
    if not customer:
        record_unmatched_email(conn, incoming)
        send_email(
            incoming["from_addr"],
            _reply_subject(incoming["subject"]),
            NOT_REGISTERED_REPLY.format(addr=incoming["from_addr"]),
            in_reply_to=incoming["message_id"],
            references=incoming["references"] + [incoming["message_id"]],
        )
        return f"no customer match for {incoming['from_addr']}; queued in unmatched_emails"

    now = datetime.now()
    cur = conn.execute(
        """INSERT INTO [cases]
           ([customer_id], [query_text], [status], [status_source], [created_by], [created_at], [updated_at])
           VALUES (?, ?, 'open', 'agent', 'email', ?, ?)""",
        (customer["id"], incoming["body_text"], now, now),
    )
    case_id = cur.lastrowid
    conn.commit()

    reply_text, status, team = run_case_turn(conn, case_id, customer["id"], incoming["body_text"])
    _send_case_reply(conn, case_id, incoming, reply_text)
    return f"created case {case_id} for customer {customer['id']} (status={status}, team={team})"


def _send_case_reply(conn, case_id, incoming, reply_text):
    new_refs = incoming["references"] + [incoming["message_id"]]
    new_id = send_email(
        incoming["from_addr"],
        _reply_subject(incoming["subject"]),
        reply_text,
        in_reply_to=incoming["message_id"],
        references=new_refs,
    )
    # Also record the inbound message's own id against the case (if it
    # isn't already there from a prior mapping), so a later reply that
    # only references *this* email (not our reply) still threads back.
    record_email_case_map(conn, case_id, incoming["message_id"], "inbound")
    record_email_case_map(conn, case_id, new_id, "outbound")


def poll_once():
    """One full poll cycle: fetch unseen mail, process each message
    against the case engine, send replies. Safe to call repeatedly on a
    timer (email_poller.py) or from a scheduled task/cron entrypoint."""
    incoming_list = fetch_unseen_emails()
    results = []
    for incoming in incoming_list:
        conn = get_db()
        try:
            results.append(process_one_email(conn, incoming))
        except Exception as exc:  # noqa: BLE001 — log and keep going, one bad email shouldn't stop the batch
            results.append(f"ERROR processing email from {incoming.get('from_addr')}: {exc}")
        finally:
            conn.close()
    return results
