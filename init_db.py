"""
One-time local setup: creates the PostgreSQL schema and seeds it with
demo data for the customer/staff CQR portal.

Requires (see db.py / README for details):
  - A reachable PostgreSQL server (PG_HOST/PG_PORT/PG_DATABASE/PG_USER/
    PG_PASSWORD in .env, or PG_DSN/DATABASE_URL) — e.g. a Postgres
    container you started yourself with `docker run` or your own
    docker-compose. This script does not start Postgres for you.
  - The target database itself must already exist (`CREATE DATABASE cqr;`
    — most Postgres docker images create one automatically from
    POSTGRES_DB on first boot). This script creates TABLES inside it,
    not the database itself.
  - psycopg2 installed (pip install -r requirements.txt)

Run once:
    python init_db.py

Re-running is safe: every CREATE TABLE uses IF NOT EXISTS, and every seed
INSERT uses ON CONFLICT DO NOTHING — no error-string sniffing needed like
the old Access version required.
"""
import os
import sys
from datetime import datetime, timedelta
import psycopg2
from werkzeug.security import generate_password_hash

from dotenv import load_dotenv

load_dotenv()

APP_ENV = os.getenv("APP_ENV", "development").strip().lower()

if APP_ENV not in {"development", "production"}:
    raise RuntimeError("APP_ENV must be development or production")

from db import get_db, get_connection_string

# Table name -> CREATE TABLE body.
#
# Notes on the Postgres schema vs. the old Access/Jet dialect:
#   - SERIAL PRIMARY KEY replaces COUNTER PRIMARY KEY (Access) /
#     INTEGER PRIMARY KEY AUTOINCREMENT (old SQLite version)
#   - INTEGER replaces LONG
#   - DOUBLE PRECISION replaces DOUBLE
#   - Plain TEXT replaces both Access's TEXT(n) and MEMO — Postgres's TEXT
#     has no length cap, so the old 255-char-vs-MEMO distinction doesn't
#     apply here
#   - Real UNIQUE / NOT NULL / REFERENCES constraints are used throughout
#     (Access DDL support for these via plain ODBC was unreliable, so the
#     old version enforced referential integrity in the application only;
#     Postgres does this natively and reliably)
#   - IF NOT EXISTS makes this idempotent without any error-detection code
SCHEMA = {
    "customers": """
        CREATE TABLE IF NOT EXISTS customers (
            id SERIAL PRIMARY KEY,
            name TEXT NOT NULL,
            mobile TEXT NOT NULL UNIQUE,
            account_no TEXT NOT NULL UNIQUE,
            email TEXT,
            segment TEXT,
            password_hash TEXT
        )
    """,
    "transactions": """
        CREATE TABLE IF NOT EXISTS transactions (
            id SERIAL PRIMARY KEY,
            customer_id INTEGER REFERENCES customers(id),
            transaction_id TEXT NOT NULL UNIQUE,
            txn_date TIMESTAMP NOT NULL,
            merchant TEXT,
            amount DOUBLE PRECISION,
            status TEXT,
            failure_reason TEXT
        )
    """,
    "bank_policies": """
        CREATE TABLE IF NOT EXISTS bank_policies (
            id SERIAL PRIMARY KEY,
            policy_code TEXT NOT NULL UNIQUE,
            policy_text TEXT,
            active INTEGER
        )
    """,
    "staff": """
        CREATE TABLE IF NOT EXISTS staff (
            id SERIAL PRIMARY KEY,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            name TEXT NOT NULL
        )
    """,
    "teams": """
        CREATE TABLE IF NOT EXISTS teams (
            id SERIAL PRIMARY KEY,
            name TEXT NOT NULL UNIQUE
        )
    """,
    "cases": """
        CREATE TABLE IF NOT EXISTS cases (
            id SERIAL PRIMARY KEY,
            customer_id INTEGER NOT NULL REFERENCES customers(id),
            query_text TEXT,
            status TEXT NOT NULL,
            team TEXT,
            status_source TEXT NOT NULL,
            created_by TEXT NOT NULL,
            created_at TIMESTAMP,
            updated_at TIMESTAMP
        )
    """,
    "case_events": """
        CREATE TABLE IF NOT EXISTS case_events (
            id SERIAL PRIMARY KEY,
            case_id INTEGER NOT NULL REFERENCES cases(id),
            event_type TEXT NOT NULL,
            content TEXT,
            created_at TIMESTAMP
        )
    """,
    # --- Department-specific tables (one per department, per the chosen
    # "each department gets its own table + tool" design) -----------------
    "fraud_checks": """
        CREATE TABLE IF NOT EXISTS fraud_checks (
            id SERIAL PRIMARY KEY,
            customer_id INTEGER NOT NULL REFERENCES customers(id),
            reference_id TEXT NOT NULL UNIQUE,
            flagged_date TIMESTAMP,
            trigger_reason TEXT,
            related_transaction_id TEXT,
            status TEXT,
            resolution_notes TEXT
        )
    """,
    "card_requests": """
        CREATE TABLE IF NOT EXISTS card_requests (
            id SERIAL PRIMARY KEY,
            customer_id INTEGER NOT NULL REFERENCES customers(id),
            reference_id TEXT NOT NULL UNIQUE,
            request_date TIMESTAMP,
            request_type TEXT,
            status TEXT,
            failure_reason TEXT
        )
    """,
    "loan_events": """
        CREATE TABLE IF NOT EXISTS loan_events (
            id SERIAL PRIMARY KEY,
            customer_id INTEGER NOT NULL REFERENCES customers(id),
            reference_id TEXT NOT NULL UNIQUE,
            event_date TIMESTAMP,
            event_type TEXT,
            status TEXT,
            failure_reason TEXT
        )
    """,
    "disputes": """
        CREATE TABLE IF NOT EXISTS disputes (
            id SERIAL PRIMARY KEY,
            customer_id INTEGER NOT NULL REFERENCES customers(id),
            reference_id TEXT NOT NULL UNIQUE,
            raised_date TIMESTAMP,
            merchant TEXT,
            dispute_reason TEXT,
            status TEXT,
            resolution_notes TEXT
        )
    """,
    # One row per customer turn (i.e. one run_agent() call, which may cover
    # several internal LLM API calls if the model chained tool calls before
    # its final answer). Powers the /staff/reports/tokens report — see
    # README's "Token usage & cost tracking" section.
    "token_usage": """
        CREATE TABLE IF NOT EXISTS token_usage (
            id SERIAL PRIMARY KEY,
            case_id INTEGER NOT NULL REFERENCES cases(id),
            created_at TIMESTAMP,
            prompt_tokens INTEGER,
            completion_tokens INTEGER,
            total_tokens INTEGER,
            api_calls INTEGER
        )
    """,
    # --- Email channel (see email_channel.py) ----------------------------
    "email_case_map": """
        CREATE TABLE IF NOT EXISTS email_case_map (
            id SERIAL PRIMARY KEY,
            case_id INTEGER NOT NULL REFERENCES cases(id),
            message_id TEXT NOT NULL UNIQUE,
            direction TEXT NOT NULL,
            created_at TIMESTAMP
        )
    """,
    "unmatched_emails": """
        CREATE TABLE IF NOT EXISTS unmatched_emails (
            id SERIAL PRIMARY KEY,
            from_addr TEXT,
            subject TEXT,
            message_id TEXT,
            body_text TEXT,
            status TEXT NOT NULL,
            received_at TIMESTAMP
        )
    """,
}

# (name, mobile, account_no, email, segment, plaintext_password)
CUSTOMERS = [
    ("Rajesh Kumar", "9876543210", "1234567890", "rajesh.demo@example.com", "RETAIL", "Customer@123"),
    ("Priya Singh", "9876543211", "2234567890", "priya.demo@example.com", "RETAIL", "Customer@123"),
    ("Amit Verma", "9876543212", "3234567890", "amit.demo@example.com", "PREMIUM", "Customer@123"),
    ("Neha Gupta", "9876543213", "4234567890", "neha.demo@example.com", "RETAIL", "Customer@123"),
    ("Sanjay Shah", "9876543214", "5234567890", "sanjay.demo@example.com", "PREMIUM", "Customer@123"),
]

# (account_no, transaction_id, offset-from-now, merchant, amount, status, failure_reason)
TRANSACTIONS = [
    ("1234567890", "TXN10001", timedelta(days=-1), "DemoMart", 5000.00, "FAILED", "Issuer timeout"),
    ("2234567890", "TXN10002", timedelta(days=-2), "TravelDemo", 3200.00, "SUCCESS", None),
    ("3234567890", "TXN10003", timedelta(hours=-3), "FuelDemo", 2100.00, "FAILED", "Insufficient response from merchant"),
    ("4234567890", "TXN10004", timedelta(hours=-5), "ShopDemo", 1250.00, "PENDING", None),
    ("5234567890", "TXN10005", timedelta(days=-4), "FoodDemo", 850.00, "FAILED", "Network timeout"),
]

POLICIES = [
    ("CQR-001", "For a failed card transaction where the account is debited, advise that the amount may be automatically reversed within 3 to 5 working days."),
    ("CQR-002", "If the amount is not reversed within the stated timeline, raise a service request for manual investigation."),
    ("CQR-003", "Do not promise a refund or reversal unless supported by transaction status and applicable policy."),
    ("CQR-004", "For insufficient data or suspected fraud, stop the normal resolution flow and escalate for verification."),
]

STAFF = [
    # (username, plaintext_password, name)
    ("staff1", "Welcome@123", "Ananya Rao"),
    ("staff2", "Welcome@123", "Vikram Nair"),
]

TEAMS = ["Fraud", "Cards", "Loans", "Disputes", "Others"]

# --- Department seed data: 10 realistic cases each, 5 failed / 5 success ---
# (account_no, reference_id, offset-from-now, trigger_reason, related_transaction_id, status, resolution_notes)
# status: CONFIRMED_FRAUD = bad outcome, VERIFIED_GENUINE = good outcome
FRAUD_CHECKS = [
    ("1234567890", "FRD10001", timedelta(hours=-6), "Login from new device in a different city", None, "VERIFIED_GENUINE", "Customer confirmed travel; login verified via OTP"),
    ("2234567890", "FRD10002", timedelta(days=-1), "Multiple failed OTP attempts on fund transfer", "TXN10002", "VERIFIED_GENUINE", "Customer had entered the wrong OTP by mistake; identity confirmed"),
    ("3234567890", "FRD10003", timedelta(days=-3), "High-value transfer to a newly added beneficiary", None, "CONFIRMED_FRAUD", "Customer did not authorize the transfer; funds recall initiated"),
    ("4234567890", "FRD10004", timedelta(hours=-12), "SIM swap detected shortly before net banking login", None, "CONFIRMED_FRAUD", "Unauthorized SIM swap confirmed with telecom provider; account frozen"),
    ("5234567890", "FRD10005", timedelta(days=-2), "Card used in two distant locations within minutes", "TXN10005", "CONFIRMED_FRAUD", "Card blocked; chargeback initiated for the disputed transaction"),
    ("1234567890", "FRD10006", timedelta(days=-4), "Multiple small test transactions before a large debit", None, "CONFIRMED_FRAUD", "Pattern matched a known card-testing scheme; card blocked"),
    ("2234567890", "FRD10007", timedelta(hours=-5), "Password reset attempted from an unrecognized IP", None, "VERIFIED_GENUINE", "Reset was customer-initiated while travelling"),
    ("3234567890", "FRD10008", timedelta(days=-7), "Beneficiary matched a known mule-account list", None, "CONFIRMED_FRAUD", "Beneficiary blacklisted; transaction reversed"),
    ("4234567890", "FRD10009", timedelta(hours=-9), "Large cash withdrawal flagged at ATM", None, "VERIFIED_GENUINE", "Customer confirmed the withdrawal was for personal use"),
    ("5234567890", "FRD10010", timedelta(days=-1), "Customer reported a phishing link before any loss occurred", None, "VERIFIED_GENUINE", "No unauthorized transaction found; account secured as a precaution"),
]

# (account_no, reference_id, offset, request_type, status, failure_reason)
CARD_REQUESTS = [
    ("1234567890", "CRD10001", timedelta(days=-2), "Debit Card Block Request", "SUCCESS", None),
    ("2234567890", "CRD10002", timedelta(days=-1), "Card Replacement - Damaged Card", "SUCCESS", None),
    ("3234567890", "CRD10003", timedelta(hours=-6), "Credit Limit Increase Request", "FAILED", "Request rejected: existing limit already at the policy maximum for this segment"),
    ("4234567890", "CRD10004", timedelta(days=-3), "PIN Reset via ATM", "FAILED", "PIN reset failed after 3 incorrect attempts; card temporarily locked"),
    ("5234567890", "CRD10005", timedelta(days=-5), "International Usage Activation", "SUCCESS", None),
    ("1234567890", "CRD10006", timedelta(hours=-8), "Card Replacement - Lost Card", "FAILED", "Courier delivery failed due to an incorrect address on file"),
    ("2234567890", "CRD10007", timedelta(days=-4), "Contactless Payment Limit Increase", "SUCCESS", None),
    ("3234567890", "CRD10008", timedelta(days=-1), "New Add-on Card Request", "FAILED", "Add-on card request declined: primary account flagged for review"),
    ("4234567890", "CRD10009", timedelta(days=-7), "Debit Card Renewal", "SUCCESS", None),
    ("5234567890", "CRD10010", timedelta(days=-2), "Card Block - Suspected Skimming", "FAILED", "Block confirmed, but replacement card dispatch was delayed beyond SLA"),
]

# (account_no, reference_id, offset, event_type, status, failure_reason)
LOAN_EVENTS = [
    ("1234567890", "LN10001", timedelta(days=-1), "EMI Auto-Debit", "FAILED", "Insufficient balance in the linked account on the EMI due date"),
    ("2234567890", "LN10002", timedelta(days=-3), "Personal Loan Disbursement", "SUCCESS", None),
    ("3234567890", "LN10003", timedelta(days=-2), "Loan Foreclosure Request", "FAILED", "Foreclosure amount mismatch due to pending interest recalculation"),
    ("4234567890", "LN10004", timedelta(hours=-6), "EMI Auto-Debit", "SUCCESS", None),
    ("5234567890", "LN10005", timedelta(days=-4), "Top-up Loan Application", "FAILED", "Application rejected: existing loan overdue by more than 30 days"),
    ("1234567890", "LN10006", timedelta(days=-7), "Loan Prepayment", "SUCCESS", None),
    ("2234567890", "LN10007", timedelta(hours=-12), "EMI Auto-Debit", "FAILED", "Auto-debit mandate expired and was not renewed"),
    ("3234567890", "LN10008", timedelta(days=-5), "Home Loan Disbursement", "SUCCESS", None),
    ("4234567890", "LN10009", timedelta(hours=-9), "Interest Certificate Request", "SUCCESS", None),
    ("5234567890", "LN10010", timedelta(days=-2), "EMI Auto-Debit", "FAILED", "Bank server timeout during the auto-debit processing window"),
]

# (account_no, reference_id, offset, merchant, dispute_reason, status, resolution_notes)
DISPUTES = [
    ("1234567890", "DSP10001", timedelta(days=-3), "DemoMart", "Duplicate charge for a single purchase", "SUCCESS", "Duplicate charge confirmed and refunded in full"),
    ("2234567890", "DSP10002", timedelta(days=-5), "TravelDemo", "Booking cancelled but refund not received", "FAILED", "Merchant confirmed no cancellation on record; dispute rejected"),
    ("3234567890", "DSP10003", timedelta(days=-1), "FuelDemo", "Amount charged twice at the fuel pump", "SUCCESS", "Second charge reversed after merchant acknowledgement"),
    ("4234567890", "DSP10004", timedelta(days=-6), "ShopDemo", "Item not as described", "FAILED", "Merchant provided valid delivery and description proof; dispute not upheld"),
    ("5234567890", "DSP10005", timedelta(days=-2), "FoodDemo", "Order not delivered", "SUCCESS", "Non-delivery confirmed with merchant; amount refunded"),
    ("1234567890", "DSP10006", timedelta(days=-8), "DemoMart", "Wrong item delivered", "FAILED", "Insufficient evidence provided within the dispute window; case closed"),
    ("2234567890", "DSP10007", timedelta(hours=-4), "TravelDemo", "Unauthorized transaction on card", "SUCCESS", "Confirmed unauthorized use; amount reversed under zero-liability policy"),
    ("3234567890", "DSP10008", timedelta(days=-9), "FuelDemo", "Discount offer not applied at checkout", "FAILED", "Offer terms were not met per merchant records; dispute rejected"),
    ("4234567890", "DSP10009", timedelta(hours=-3), "ShopDemo", "Refund promised by merchant not credited", "SUCCESS", "Merchant refund confirmed and credited after follow-up"),
    ("5234567890", "DSP10010", timedelta(days=-5), "FoodDemo", "Charged after order cancellation", "FAILED", "Cancellation was made after preparation started per merchant policy; not eligible for refund"),
]


def _insert_ignore(conn, sql, params):
    """ON CONFLICT DO NOTHING makes this a no-op for the shared column
    (name, mobile, account_no, ...) whichever key gets hit — same
    behavior as the old Access "try/except duplicate" helper, but native."""
    conn.execute(sql, params)


def _diagnose_connection_error(exc):
    msg = str(exc)
    lower = msg.lower()
    if "could not connect" in lower or "connection refused" in lower:
        return (
            "Could not reach PostgreSQL. Check that a Postgres server/"
            "container is actually running and that PG_HOST/PG_PORT (or "
            "PG_DSN/DATABASE_URL) in .env point at it.\n"
            f"Underlying error: {msg}"
        )
    if "does not exist" in lower and "database" in lower:
        return (
            f"The target database doesn't exist yet. Create it first "
            f"(e.g. `CREATE DATABASE {PG_DATABASE_NAME};` via psql, or set "
            "POSTGRES_DB on the container so it's created automatically), "
            "then re-run this script.\n"
            f"Underlying error: {msg}"
        )
    if "password authentication failed" in lower:
        return (
            "PostgreSQL rejected the username/password. Check "
            "PG_USER/PG_PASSWORD in .env match what your Postgres "
            "container/server was started with.\n"
            f"Underlying error: {msg}"
        )
    return f"Could not connect to PostgreSQL.\nUnderlying error: {msg}"


def create_schema(conn):
    for table_name, ddl in SCHEMA.items():
        conn.execute(ddl)
        conn.commit()
        print(f"  ensured table exists: {table_name}")

    # Upgrading a DB created before password_hash existed — IF NOT EXISTS
    # on ADD COLUMN makes this idempotent natively, no try/except needed.
    conn.execute("ALTER TABLE customers ADD COLUMN IF NOT EXISTS password_hash TEXT")
    conn.commit()


def seed_data(conn):
    for name, mobile, account_no, email, segment, plain_pw in CUSTOMERS:
        _insert_ignore(
            conn,
            """INSERT INTO [customers] ([name], [mobile], [account_no], [email], [segment], [password_hash])
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT ([mobile]) DO NOTHING""",
            (name, mobile, account_no, email, segment, generate_password_hash(plain_pw)),
        )
        # Backfill password_hash for rows that pre-existed without one.
        conn.execute(
            """UPDATE [customers] SET [password_hash] = ?
               WHERE [mobile] = ? AND ([password_hash] IS NULL OR [password_hash] = '')""",
            (generate_password_hash(plain_pw), mobile),
        )
    conn.commit()
    print(f"  seeded/verified {len(CUSTOMERS)} customers")

    now = datetime.now()
    txn_count = 0
    for account_no, txn_id, offset, merchant, amount, status, failure_reason in TRANSACTIONS:
        customer_row = conn.execute(
            "SELECT [id] FROM [customers] WHERE [account_no] = ?", (account_no,)
        ).fetchone()
        if not customer_row:
            continue
        _insert_ignore(
            conn,
            """INSERT INTO [transactions]
               ([customer_id], [transaction_id], [txn_date], [merchant], [amount], [status], [failure_reason])
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT ([transaction_id]) DO NOTHING""",
            (customer_row["id"], txn_id, now + offset, merchant, amount, status, failure_reason),
        )
        txn_count += 1
    conn.commit()
    print(f"  seeded/verified {txn_count} transactions")

    def seed_department_table(rows, table, columns, conflict_col="reference_id"):
        """Shared loop for the 4 department tables below - they're all
        (account_no, reference_id, offset, ...col values...) shaped."""
        count = 0
        for row in rows:
            account_no = row[0]
            offset = row[2]
            values = row[1:2] + (now + offset,) + row[3:]  # swap offset for an actual datetime
            customer_row = conn.execute(
                "SELECT [id] FROM [customers] WHERE [account_no] = ?", (account_no,)
            ).fetchone()
            if not customer_row:
                continue
            placeholders = ", ".join(["?"] * (len(columns)))
            col_list = ", ".join(f"[{c}]" for c in columns)
            _insert_ignore(
                conn,
                f"INSERT INTO [{table}] ([customer_id], {col_list}) VALUES (?, {placeholders}) "
                f"ON CONFLICT ([{conflict_col}]) DO NOTHING",
                (customer_row["id"],) + values,
            )
            count += 1
        conn.commit()
        print(f"  seeded/verified {count} {table}")

    seed_department_table(
        FRAUD_CHECKS, "fraud_checks",
        ["reference_id", "flagged_date", "trigger_reason", "related_transaction_id", "status", "resolution_notes"],
    )
    seed_department_table(
        CARD_REQUESTS, "card_requests",
        ["reference_id", "request_date", "request_type", "status", "failure_reason"],
    )
    seed_department_table(
        LOAN_EVENTS, "loan_events",
        ["reference_id", "event_date", "event_type", "status", "failure_reason"],
    )
    seed_department_table(
        DISPUTES, "disputes",
        ["reference_id", "raised_date", "merchant", "dispute_reason", "status", "resolution_notes"],
    )

    for policy_code, policy_text in POLICIES:
        _insert_ignore(
            conn,
            "INSERT INTO [bank_policies] ([policy_code], [policy_text], [active]) VALUES (?, ?, ?) "
            "ON CONFLICT ([policy_code]) DO NOTHING",
            (policy_code, policy_text, 1),
        )
    conn.commit()
    print(f"  seeded/verified {len(POLICIES)} bank policies")

    for username, plain_pw, name in STAFF:
        _insert_ignore(
            conn,
            "INSERT INTO [staff] ([username], [password_hash], [name]) VALUES (?, ?, ?) "
            "ON CONFLICT ([username]) DO NOTHING",
            (username, generate_password_hash(plain_pw), name),
        )
    conn.commit()
    print(f"  seeded/verified {len(STAFF)} staff users")

    for team in TEAMS:
        _insert_ignore(
            conn,
            "INSERT INTO [teams] ([name]) VALUES (?) ON CONFLICT ([name]) DO NOTHING",
            (team,),
        )
    conn.commit()
    print(f"  seeded/verified {len(TEAMS)} teams")


PG_DATABASE_NAME = os.getenv("PG_DATABASE", "cqr")


def main():

    if APP_ENV != "development":
        raise RuntimeError(
            "init_db.py is for development only. "
            "Production database initialization must use a separate process."
        )

    try:
        conn = get_db()
    except psycopg2.Error as exc:
        raise SystemExit(_diagnose_connection_error(exc))

    try:
        print(f"Connected to PostgreSQL ({get_connection_string().split(' ')[0] if not os.getenv('PG_DSN') else 'via PG_DSN'})")
        print("Creating schema...")
        create_schema(conn)

        print("Seeding demo data...")
        seed_data(conn)

        conn.commit()
        print("\nPostgreSQL database ready.")
    except Exception:
        conn.close()
        raise
    else:
        conn.close()


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        sys.exit(1)
