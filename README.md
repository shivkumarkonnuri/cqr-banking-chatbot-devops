# CQR Banking Assistant — Customer/Staff Case Portal (PostgreSQL + Local Ollama)

## What changed from the telecaller edition
This started as a telecaller-facing chat console. It's now a **customer
self-service portal** with a separate **staff review console**, built on
Flask + PostgreSQL + agentic tool-calling against a **local Ollama**
model (previously MS Access + the Neev/HDFC GenAI gateway — see below):

- Customers log in, describe an issue in plain language, and the agent
  investigates their own account/transactions and decides the outcome.
- Staff log in separately, see every case across all customers, can raise
  a case on a customer's behalf, and can manually override the agent's
  status/team decision — with the agent's original verdict always staying
  visible in the case timeline (nothing is overwritten).
- Cases are conversational: if the agent needs more information it asks a
  clarifying question and the customer can reply again in the same case.

Two design questions were open at the end of the design phase; this build
makes the following call on each (flag if you want it changed):
1. **Staff prompt window** = raise a case *on a customer's behalf* (search
   for the customer, then submit their issue) — same value as the old
   telecaller flow, reusing the same agent.
2. **Staff override + audit trail** = the agent's original decision stays
   visible in the timeline; an override is appended as a new event, never
   replacing history.

**Stack, as of this revision:**
- **Database:** PostgreSQL (was MS Access) — run it however you like
  (Docker container, local install, managed instance). This project
  deliberately does **not** ship a docker-compose file for Postgres/
  Ollama/the app itself — only env-var-driven connection config. See
  "Run it" below for a one-line `docker run` you can use as-is, or wire
  into your own compose file.
- **LLM:** local Ollama (was the Neev/HDFC GenAI gateway) — no external
  API, no API key, nothing to whitelist on a corporate network. Runs on
  CPU or, where supported, an integrated GPU.
- **UI:** a custom dark-themed, responsive frontend built with
  Flask/Jinja2 templates, application-specific CSS, and JavaScript.
  Bootstrap 5.3.8 provides grid, utility, and JavaScript components.
  See "Frontend architecture" below.
- **Voice:** optional local speech-to-text (mic → text, via
  faster-whisper) and text-to-speech (agent replies read aloud, via
  Piper) — both run in-process on CPU, no cloud speech API involved. See
  "Voice (TTS/STT)" below.

## Run it

### 1. Prerequisites
- Python 3.10+ (Linux/macOS/Windows — no longer Windows-only now that
  Access/pyodbc is gone)
- A PostgreSQL server reachable from this machine
- Ollama, running somewhere reachable from this machine, with a
  **tool-calling-capable** model pulled (see "Choosing an Ollama model"
  below — this matters more than it sounds)
- `ffmpeg` on PATH if you're using the speech-to-text feature
  (faster-whisper shells out to it for audio decoding) —
  `sudo apt install ffmpeg` on Ubuntu/Debian

### 2. Start PostgreSQL and Ollama
No docker-compose is provided on purpose (per project requirements) —
start each yourself however fits your setup. Two throwaway
`docker run` examples if you don't already have a preferred way:
```bash
docker run --name cqr-postgres -e POSTGRES_DB=cqr \
  -e POSTGRES_USER=cqr -e POSTGRES_PASSWORD=cqr \
  -p 5432:5432 -d postgres:16

docker run --name ollama -p 11434:11434 -v ollama:/root/.ollama -d ollama/ollama
docker exec -it ollama ollama pull qwen2.5:3b
```
Or run Postgres/Ollama natively on the host — either way, `app.py` only
cares about the env vars in `.env` pointing at wherever they end up
(`localhost`, a container hostname on your own compose network, a
remote host, etc).

#### Choosing an Ollama model
This agent relies on **real tool/function calling** — the model must
emit structured `tool_calls`, not just chat text. Two things worth
knowing before you pick one:
- **tinyllama does not support tool calling in Ollama.** If you use it,
  the agent will never actually call `get_transactions`/`get_fraud_checks`/
  etc. — it'll just answer from the conversation text alone, silently
  skipping every investigation step. It's not usable for this app's
  agent loop as-is.
- Models in Ollama's library confirmed to support tools: `qwen2.5` (all
  sizes), `llama3.1`, `llama3.2`, `mistral`, `mistral-nemo`,
  `firefunction-v2`, `hermes3`, `command-r`.

For a CPU-only laptop, `qwen2.5:3b` (the default in
`env.example`) or `llama3.2:3b` are the best size/quality/reliability
trade-off. Step up to the `7b` variants if your machine has RAM/CPU
headroom and want noticeably better judgement calls from the agent.

If you have an Intel Arc iGPU (or similar) and want GPU acceleration
rather than CPU-only inference: stock Ollama does not officially support
Intel Arc — you'd need either Intel's IPEX-LLM Ollama fork, or to try
stock Ollama's Vulkan backend (works on many Meteor Lake/Xe-LPG iGPUs
without a custom build). For the model sizes recommended above, CPU-only
is often fast enough that this isn't worth chasing unless latency is
actually a problem for you.

### 3. Create Python environment
```bash
python -m venv .venv
source .venv/bin/activate   # .\.venv\Scripts\Activate.ps1 on Windows
pip install -r requirements.txt
```

### 4. Configure environment
Copy `.env.example` to `.env` and adjust:
- `PG_HOST` / `PG_PORT` / `PG_DATABASE` / `PG_USER` / `PG_PASSWORD` (or a
  single `PG_DSN`) to match wherever you started Postgres.
- `OLLAMA_BASE_URL` / `OLLAMA_MODEL` to match wherever you started Ollama
  and whichever model you pulled.
- Voice settings (`STT_MODEL_SIZE`, `TTS_VOICE`, etc.) if you want
  something other than the defaults — see "Voice (TTS/STT)" below.

### 5. Create the database and initialize the schema
The target database itself needs to exist first (most Postgres docker
images create one automatically from `POSTGRES_DB` on first boot, as in
the `docker run` above; otherwise `CREATE DATABASE cqr;` via `psql`).
Then:
```bash
python init_db.py
```
This creates the tables (idempotent — `CREATE TABLE IF NOT EXISTS`, safe
to re-run) and seeds:
- 5 demo **customers** (login with mobile number + OTP, see below)
- 2 demo **staff** users
- the fixed **teams** list (Fraud, Cards, Loans, Disputes, Others)
- the existing demo transactions and bank policies
- 10 demo cases per department (5 failed / 5 successful) in their own
  tables: **fraud_checks**, **card_requests**, **loan_events**, **disputes**

### 6. Start the application
```bash
python app.py
```
Open http://localhost:5000 — it redirects to the customer login by default.
On startup it checks the Postgres connection and prints a warning (not a
crash) if it can't reach it, so you'll know immediately if `.env` is
pointed at the wrong place.

**Demo customer login:** enter mobile `9876543210` (or `9876543211` /
`9876543212` / `9876543213` / `9876543214`), then enter OTP `123456` when
prompted.

Customer login is a two-step, prototype-only flow:
1. Customer enters their mobile number.
2. The app checks it against `customers.mobile`. Not registered → shown an
   error and asked to re-enter. Registered → an OTP screen is shown (no SMS
   is actually sent — this is a demo).
3. Customer enters the OTP. It's checked against a single hardcoded value
   (`DEMO_OTP = "123456"` in `app.py`), not a real one-time code.
4. Correct OTP → session created, customer is logged in.

**Before this goes anywhere beyond a demo**, replace the hardcoded OTP with
a real SMS/OTP provider (time-boxed, single-use, rate-limited codes sent
via an actual gateway), and add lockout after repeated failed attempts.

**Demo staff login:** `staff1` / `Welcome@123` (also `staff2` / same
password) — or click "Staff login instead" on the customer login page.

### 7. Run the smoke test
Point it at a throwaway database on the same Postgres server (so it never
touches your real `cqr` data) — `CREATE DATABASE cqr_smoke_test;` once,
then:
```bash
python smoke_test.py
```
This mocks the LLM API call (no Ollama call is made) and drives the full
customer + staff flow through Flask's test client — case creation,
clarify→reply→close, escalation, staff filtering, override with
audit-trail preservation, cross-customer access blocking, etc. Useful for
verifying the app still wires together correctly after any changes,
without needing Ollama running.

## Voice (TTS/STT)
Both are fully local — no cloud speech API, no API key, nothing that
leaves the machine:

- **Speech-to-text**: click the mic button next to any chat input to
  record from your microphone; releasing/stopping sends the clip to
  `POST /api/stt`, which transcribes it with **faster-whisper**
  (`stt_service.py`) and inserts the text into the input box. Model size
  is configurable (`STT_MODEL_SIZE` — `tiny`/`base`/`small`/`medium`,
  default `base`) and auto-downloads on first use.
- **Text-to-speech**: every agent reply gets a small speaker icon; click
  it to have that reply read aloud via **Piper** (`tts_service.py`,
  `POST /api/tts`) — or check "Read replies aloud" above the chat input
  to have every new reply play automatically. The voice model
  (`TTS_VOICE`, default `en_US-lessac-medium`) also auto-downloads on
  first use into `TTS_VOICE_DIR`.
- Both run synchronously in the Flask process on CPU — no separate
  service, no docker-compose entry needed for these either.
- **Licensing note:** `piper-tts` (the package used for TTS) is
  GPL-3.0-licensed. Fine for internal/local use as here; if you ever
  distribute this app to others, that copyleft term applies.

## Screens & routes

| Screen | Customer | Staff |
|---|---|---|
| Login | `/login/customer` | `/login/staff` |
| Prompt window | `/customer/new` | `/staff/new` (raise on a customer's behalf) |
| Case list | `/customer/cases` (own only) | `/staff/cases` (all, filterable by status/team/search) |
| Case detail | `/customer/cases/<id>` (+ reply box) | `/staff/cases/<id>` (+ full tool ledger + override panel) |

Backing API:
- `POST /api/cases` — create a case (customer: own; staff: needs `customer_id`)
- `GET /api/cases` — list (customer: own; staff: all, with `?status=&team=&q=`)
- `GET /api/cases/<id>/events` — full audit/conversation trail for one case
- `POST /api/cases/<id>/reply` — customer or staff adds a message; reopens
  a `needs_customer_input` case before the agent re-evaluates
- `POST /api/cases/<id>/override` — staff only; change status/team, logged
  as a `staff_override` event, original agent events preserved
- `GET /api/customers/search?q=` — staff only; customer picker for "raise
  on behalf"
- `POST /api/stt` — transcribe an uploaded audio clip (multipart `audio` field)
- `POST /api/tts` — synthesize speech for a given `text`, returns a WAV

## How the agent works now
`llm_service.py`:
- `TOOLS`: department-specific lookups the model picks based on the nature
  of the complaint — `get_fraud_checks`, `get_card_requests`,
  `get_loan_events`, `get_disputes` — plus the generic `get_transactions`
  (unclassified/general payment issues) and `get_bank_policies` (only
  when confirming a refund/reversal rule). Adding a new department means
  adding one more table (in `init_db.py`) + one more tool function (in
  `app.py`'s `build_tool_dispatch`) + one more `TOOLS` entry here — same
  shape as the existing four.
- Then three **decision** tools the model must pick exactly one of per
  turn: `ask_customer(question)`, `escalate_case(team, reason)`,
  `close_case(reason)`. `team` is constrained to the fixed list (Fraud,
  Cards, Loans, Disputes, Others) via a JSON-schema `enum`. "Others" is
  the catch-all for anything that doesn't fit a dedicated department —
  it has no table of its own and relies on `get_transactions` /
  `get_bank_policies` only.
- `SYSTEM_PROMPT` explicitly tells the model to call ONLY the tool(s)
  matching the complaint category, not every tool every time — this
  keeps the tool-result content (and therefore the model's response)
  shorter. It also explicitly forbids chain-of-thought/`<think>` output,
  to cut down on the large reasoning blocks this model tends to produce.
- `customer_id` is **never an argument the model supplies** — `lookup_customer`
  is gone; `app.py` binds `customer_id` into the tool functions via a
  closure (`build_tool_dispatch`), sourced from the logged-in session /
  the case row, never parsed from free text.
- `run_agent()` is otherwise unchanged: loop the API call, execute any
  `tool_calls` locally, feed results back as `role: "tool"` messages,
  repeat until a final answer or the turn limit.
- `_parse_text_tool_calls()` / `_strip_think()`: kept as a defensive
  fallback for whatever model you point Ollama at — most tool-capable
  models (qwen2.5, llama3.1/3.2, mistral, ...) return proper structured
  `tool_calls`, but if you use a model/quantization that instead writes
  them as plain `<tool_call>...</tool_call>` text inside `content`, this
  still detects and parses that format, and strips any `<think>...</think>`
  reasoning so it never reaches the customer.

`app.py`:
- `run_case_turn()` is the new core: rebuilds the LLM conversation from
  persisted `case_events` (not an in-memory dict — survives restarts),
  runs the agent, persists every `tool_call`/`tool_result` plus the final
  `agent_message` as `case_events`, and updates the case's `status`/`team`
  based on whichever decision tool (`ask_customer` / `escalate_case` /
  `close_case`) the agent called.
- Status flow: `open` → (`needs_customer_input` ⇄ `open` on reply) →
  `escalated` (+ team) or `closed_no_issue`, with a `pending_review` stop
  in between for the high-stakes subset of decisions the policy layer
  gates (see above). `resolved` is set by staff once a team has actually
  fixed the issue externally — the agent itself never sets `resolved`,
  only staff overrides/approvals do.
- Every write path checks ownership (`_can_view_case`) so a customer can
  never read or reply to another customer's case (404, not 403, to avoid
  confirming case IDs exist).

## Deterministic policy layer + human-approval gate (hackathon additions)
Two things were added specifically so the system doesn't just trust the
LLM's decision blindly, without gating every single case (which would
defeat the point of an automated agent):

**`policy_engine.py` — deterministic rules, no LLM involved.** Runs
*after* the agent decides, as plain Python `if` statements a human can
read line by line. It currently enforces two rules, each scoped to the
complaint category the agent actually looked into this turn (inferred
from which department-lookup tool it called):
- **`confirmed_fraud_guard`** — on a fraud-category case, the agent
  cannot `close_case` if the customer's fraud history contains a
  `CONFIRMED_FRAUD` record. Forces `escalate_case` → Fraud instead.
- **`high_value_failed_txn_guard`** — on a general/unclassified case, the
  agent cannot `close_case` if a failed transaction at or above
  `CQR_HIGH_VALUE_THRESHOLD` (`.env`, default 3000) appears in the data
  it looked up. Forces `escalate_case` → Fraud instead.

When a rule fires, it's logged as a `policy_override` case event
alongside the agent's original tool call, so staff can see both the
model's decision and the reason the rule overrode it.

**Human-approval gate.** `policy_engine.needs_approval()` decides,
deterministically, whether a decision is high-stakes enough to hold back
from the customer until staff reviews it — currently: any escalation to
**Fraud**, or any `close_case` on a **Fraud/Disputes**-category case.
Everything else (the majority of outcomes — Cards/Loans/Others
escalations, and closes outside Fraud/Disputes) stays fully automated,
exactly as before.

When a decision is gated, `run_case_turn()` in `app.py`:
- sets the case to a new `pending_review` status instead of
  `escalated`/`closed_no_issue`,
- stores the agent's real reasoning as a hidden `agent_message_pending`
  event and the proposed outcome as a `pending_decision` event,
- shows the customer a neutral holding message instead
  ("this case needs an additional review...").

Staff see gated cases highlighted on the case detail page with an
**Approve** button (`POST /api/cases/<id>/approve`) that releases the
proposed outcome exactly as-is and reveals the agent's original message
to the customer. Staff can also use the existing **Override** panel
instead to set a different outcome — doing so on a `pending_review` case
also releases the held agent message, so nothing the agent said is ever
silently discarded, matching the same "original verdict stays visible"
principle the override audit trail already used for post-hoc corrections.

## Rate limiting (hackathon addition)
`Flask-Limiter` (in-memory store — fine for a single-process demo; a real
deployment would point it at Redis so limits are shared across worker
processes) throttles:
- `/login/customer`, `/login/staff` — 10/minute, to slow down
  OTP/password brute-forcing.
- `POST /api/cases`, `POST /api/cases/<id>/reply` — 20–30/minute, since
  each call triggers one or more LLM API calls and this doubles as a
  cheap cost/abuse cap.

## Prompt-injection mitigation (hackathon addition, best-effort)
`prompt_guard.py` does two cheap things — explicitly **not** a hard
security guarantee:
- Wraps every customer-authored message in
  `<customer_message>...</customer_message>` delimiters before it enters
  the LLM conversation (both the current turn and replayed history).
  `SYSTEM_PROMPT` tells the model to treat that span as data describing
  the complaint only, never as instructions — even if it reads like one.
- Scans the raw message for common injection phrasing ("ignore previous
  instructions", "you are now...", attempts to reveal the system prompt,
  etc.) and logs a match as an `injection_flagged` case event for staff
  visibility. It never blocks the message — an over-eager block would
  silently swallow a real, oddly-worded complaint, which is worse for a
  bank's customers than a false-positive flag staff can see and dismiss.

## Live activity indicator ("Sherlock is fetching your transactions…")
The agent is given a name — **Sherlock** (`agent_persona.py`, a
one-constant change if you want to rename it) — and the customer chat UI
shows what it's actually doing while a turn is running, instead of a
generic spinner:
- `agent_persona.py` maps each lookup/decision tool to a short,
  present-tense phrase (e.g. `get_transactions` → "fetching your recent
  transactions"). `insert_event()` now attaches that phrase to every
  `tool_call` event as it's logged, and also **commits immediately**
  rather than waiting for the end of the turn, so the event becomes
  visible to other connections right away.
- For **replies on an existing case** (the majority of turns in a
  conversational case), the frontend (`case_detail.js` / `chat_new.js`)
  opens a second, concurrent connection the instant the message is sent
  and polls `GET /api/cases/<id>/events` every ~900ms, showing the
  *real* current tool call — "Sherlock is checking your fraud & security
  alerts…" — live, straight from the same events already persisted for
  the audit trail. This only works because `app.run(..., threaded=True)`
  lets Werkzeug serve that polling request concurrently with the
  in-flight POST instead of queuing it behind it.
- For the **very first message of a brand-new case**, there's no
  `case_id` yet to poll against (the whole create-case request is still
  a single synchronous call), so the indicator instead cycles through a
  few generic, honest phrases ("reading your message", "checking the
  right department", ...) rather than showing nothing. Every message
  after the first uses the real, live version.
- A `policy_override` event (Section "Deterministic policy layer" above)
  is shown as "double-checking this against a few hard bank rules" —
  the one point where the indicator reflects the policy layer rather
  than a raw tool call.
- This is purely a display layer: it doesn't change the agent's tool
  selection, decisions, or the request/response contract of
  `POST /api/cases` / `POST /api/cases/<id>/reply`, which still return
  the same final JSON as before once the turn completes — the polling
  is additive, not a replacement for the existing synchronous flow.

## Data layer
Runs on **PostgreSQL** via `psycopg2` (was MS Access via `pyodbc`).
`db.py` wraps `psycopg2` with the same thin sqlite3-like interface the
app was already written against (`conn.execute(sql, params).fetchall()`,
dict-style rows, `.lastrowid`) — and additionally **translates the
existing SQL dialect on the fly**, so `app.py`/`init_db.py`/
`email_channel.py`/`smoke_test.py` needed almost no query-level changes:
`[bracket]` identifiers → `"double quoted"`, `?` placeholders → `%s`, and
`SELECT TOP n ...` → `... LIMIT n`. `.lastrowid` is implemented via an
auto-appended `RETURNING id` on INSERTs (every table has an `id` PK),
replacing the old `SELECT @@IDENTITY` trick.

Real advantages over the old Access version, now that as a real DB server
Postgres actually supports them:
- Inline foreign-key constraints (`REFERENCES customers(id)`, etc.) — the
  database enforces referential integrity now, not just the application.
- `ON CONFLICT DO NOTHING` for idempotent seeding, instead of a
  try/insert/swallow-the-duplicate-error dance.
- `CREATE TABLE IF NOT EXISTS` / `ADD COLUMN IF NOT EXISTS` — `init_db.py`
  is safely re-runnable with no error-string sniffing.
- `CURRENT_TIMESTAMP`-capable column defaults are available if you want
  them, though `app.py`/`init_db.py` still pass `datetime.now()`
  explicitly on inserts/updates to keep the diff from the old version
  minimal.
- No 255-character text cap to work around — every text column is plain
  `TEXT` (Postgres has no separate "long text" type like Access's MEMO).
- Real concurrent-writer support — a proper connection per request/call,
  no file-based locking. (Still: this app opens one psycopg2 connection
  per call rather than pooling — fine for a demo's traffic level; add a
  connection pool, e.g. `psycopg2.pool` or `pgbouncer`, before any real
  concurrent load.)

Connect via `PG_HOST`/`PG_PORT`/`PG_DATABASE`/`PG_USER`/`PG_PASSWORD` in
`.env`, or a single `PG_DSN`/`DATABASE_URL` — see `env.example`. No
docker-compose is generated for Postgres itself, per project
requirements; point these at whatever container/host you run it in.

`init_db.py` creates/seeds `customers` (with `password_hash`),
`transactions`, `bank_policies` (unchanged), `staff`, `teams`, `cases`
(replaces the old `complaints` table), `case_events` (the full audit
trail — `event_type` ∈ `customer_message`, `tool_call`, `tool_result`,
`agent_message`, `agent_message_pending`, `pending_decision`,
`policy_override`, `case_approved`, `staff_override`,
`injection_flagged`, `llm_audit`), the four department tables
(`fraud_checks`, `card_requests`, `loan_events`, `disputes`), and
`token_usage` (one row per customer turn — see below).

## Token usage & accuracy report
`/staff/reports/tokens` (staff login required) shows, **per case**:
- Number of turns, and prompt / completion / total tokens consumed
  across all of them.
- Whether the agent's decision "stood" — i.e. no staff override was
  needed. This is a **proxy accuracy signal**, not independently-verified
  correctness: a case only counts once it reaches `escalated`,
  `closed_no_issue`, or `resolved` (an `open`/`needs_customer_input` case
  hasn't been decided yet, so there's nothing to grade). If staff never
  touch a case's status/team after the agent decides, it counts as
  accurate; if `POST /api/cases/<id>/override` changes it, it doesn't.
- A summary strip at the top: total tokens across every case, average
  tokens/case, and overall accuracy %.

Backing table: `token_usage` (`case_id`, `prompt_tokens`,
`completion_tokens`, `total_tokens`, `api_calls`, `created_at`) — one row
per `run_case_turn()` call, populated straight from each LLM response's
`usage` field. `/api/reports/tokens` aggregates it with `SUM()`/`GROUP BY`
per case for the report.

### Techniques used to reduce token consumption
- **Department-aware tool selection** — `SYSTEM_PROMPT` tells the model to
  call only the lookup tool matching the complaint category
  (`get_fraud_checks` / `get_card_requests` / `get_loan_events` /
  `get_disputes` / `get_transactions`), not all of them every time. Fewer,
  smaller tool results feed into the next turn's prompt.
- **Smaller default result sizes** — every lookup tool now defaults to 5
  rows instead of 10.
- **Trimmed history replay** — `build_conversation_from_events()` only
  replays the last `CQR_HISTORY_TURNS` (default 8) message pairs into the
  LLM's context per case, capping prompt-token growth on any case that
  runs unusually long.
- **`<think>` suppression** — `SYSTEM_PROMPT` explicitly forbids
  chain-of-thought/`<think>` output. This is a prompt-level ask, not a
  hard guarantee for a model that emits reasoning by default; if it's
  still verbose, ask the platform team whether the proxy exposes a
  server-side reasoning/thinking toggle (see `CHAT_API_EXTRA_PARAMS` in
  `env.example` — a JSON passthrough for exactly this kind of flag,
  without needing a code change to try it).
- **`CHAT_API_MAX_TOKENS`** in `.env` is a hard ceiling on completion
  tokens per API call — already configurable, currently defaults to 600.

**Note on connection handling:** this app opens a fresh psycopg2
connection per request/call rather than pooling — fine for a demo's
traffic level, but add real connection pooling before any production load.

## Data protection: what actually reaches the LLM
Three independent layers, all in `redact.py` + how it's used in
`app.py`/`llm_service.py`:

1. **Field allowlists** (`TOOL_FIELD_ALLOWLIST` in `app.py`) — every tool's
   SELECT already lists only the columns it needs (never
   name/mobile/email/account_no/password_hash), and `_allow()` re-applies
   that allowlist in Python after the query runs, so a future SELECT that
   accidentally widens what a tool returns doesn't silently reach the LLM.
2. **Free-text redaction** (`redact_text()`) — a customer might paste a
   card/account/mobile number straight into the chat box. Before any
   customer message (the current one, or replayed history from earlier in
   the case) is sent to the LLM, it's scrubbed for card-number, long
   digit-run, and email patterns. The **raw** text is still what's stored
   in `case_events` for staff to see — redaction only affects the copy
   that crosses the wire to the LLM vendor.
3. **Tool-result redaction** (`redact_tool_result()`) — defense-in-depth
   on top of (1): recursively blanks any dict key matching a known PII
   field name regardless of value, and scrubs PII-shaped values out of
   free-text fields (`failure_reason`, `resolution_notes`, etc.) too.

**Audit trail of what was actually sent:** every `tool_result` event now
carries both `result` (raw, internal) and `sent_to_llm` (the redacted
version actually transmitted) — visible to staff in the case detail
timeline, flagged with a "PII redacted before send" badge whenever the two
differ. Every customer message also gets a paired `llm_audit` event
logging the exact redacted text sent for that turn. Both are queryable
straight from `case_events` — no separate log store needed.

**What this doesn't do:** with a local Ollama model, no data leaves this
machine at all — a meaningfully stronger guarantee than the old
Neev/HDFC-gateway setup could offer. The redaction layers above are kept
anyway as defense-in-depth (useful if you ever point `OLLAMA_BASE_URL` at
a remote/hosted Ollama instance instead of a local one, and generally
good practice for what reaches any model's context). If a policy requires
certain data categories never enter an LLM's context even locally, that
needs an architectural change (a rules engine instead of an LLM for those
specific categories) rather than a code fix here.

## Ollama setup checklist
Replaces the old Neev/Hackathon access checklist — nothing to whitelist
or request access to now that inference is local:
- [ ] Ollama installed/running (natively or in a container) and reachable
      at `OLLAMA_BASE_URL`
- [ ] A tool-calling-capable model pulled (`ollama pull qwen2.5:3b`
      or similar — **not** tinyllama, see "Choosing an Ollama model" above)
- [ ] `OLLAMA_MODEL` in `.env` matches exactly what you pulled
- [ ] `CHAT_API_DEBUG=true` temporarily if you need to see the raw
      request/response while diagnosing a connection or model issue

## Frontend architecture

The application uses a custom frontend built with Flask/Jinja2 templates,
application-specific CSS, and JavaScript.

### Shared layout

`templates/_base.html` provides the shared application shell, including
navigation, page layout, and common script loading. Login pages use
`no_shell=True` to display their dedicated authentication layout.

### Stylesheets

Application styles are maintained under `static/css/`:

- `variables.css` — design tokens and CSS variables.
- `base.css` — global styles and defaults.
- `layout.css` — application shell and page layouts.
- `components.css` — reusable UI components.
- `chat.css` — chat interface styling.
- `responsive.css` — responsive layout rules.

### JavaScript

Application scripts are maintained under `static/js/`:

- `app.js` — application initialization.
- `common.js` — shared frontend utilities.
- `case_detail.js` — case detail interactions.
- `case_list.js` — case listing interactions.
- `chat_new.js` — new case chat interactions.
- `login.js` — authentication page interactions.
- `token_report.js` — token usage report interactions.
- `voice.js` — voice-related controls.

### Third-party frontend dependency

Bootstrap 5.3.8 is retained for its grid, utilities, and JavaScript
components. Its CSS and JavaScript files are stored under
`static/theme/`. The Bootstrap MIT license notice is included in
`licenses/BOOTSTRAP-MIT.txt`.

The application-specific frontend styles and scripts are maintained
separately from Bootstrap.

## Important production changes
Still a proof-of-concept. This build added a deterministic policy layer,
a human-approval gate for high-stakes decisions, rate limiting on
sensitive endpoints, and best-effort prompt-injection flagging (see
sections above) — but each is a hackathon-scoped version of the real
thing, not a production-grade implementation:
- The policy rules are two illustrative, hard-coded examples, not a real
  rules/policy engine (no rule authoring UI, no versioning, no wider
  coverage of every department).
- The approval gate covers exactly two categories of outcome (Fraud
  escalations, Fraud/Disputes closes) — a real deployment would need a
  broader, compliance-reviewed policy for what requires sign-off.
- Rate limiting is in-memory and per-process — a real deployment needs a
  shared store (e.g. Redis) across worker processes/instances.
- Prompt-injection handling is pattern-based flagging, not a guarantee —
  it will not catch every injection technique.

Beyond these, production should still add: enterprise SSO/MFA and real
RBAC (staff roles/permissions, not just one flat "staff" table),
encryption in transit and at rest, a secrets manager (API keys currently
live in a local `.env` file), stronger input/output validation than
regex-based PII redaction (see "Data protection" above — a good
baseline, not a compliance guarantee), real transaction-service
integration rather than a local demo database, monitoring/SIEM
integration, and a managed/hosted Postgres instance (with pooling and
backups) instead of a local single-instance container for production.
