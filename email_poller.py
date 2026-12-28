"""
Standalone email polling loop for the CQR Banking Assistant.

Run this as a separate long-lived process alongside the Flask app:

    python email_poller.py

It checks the configured mailbox every EMAIL_POLL_INTERVAL_SECONDS (see
env.example), and for each new email calls into email_channel.py, which
routes it through the exact same case engine (app.run_case_turn) as the
web chat UI, then emails the reply back.

If you'd rather not run a persistent process, you can instead call
email_channel.poll_once() once from a scheduled task / cron job (e.g.
every minute) — poll_once() is idempotent per email (each message is
marked \\Seen after being read, so a re-run won't reprocess it).

Ctrl+C to stop.
"""
import sys
import time
from datetime import datetime

from email_channel import poll_once, POLL_INTERVAL_SECONDS, IMAP_HOST, SMTP_HOST


def _log(msg):
    print(f"[{datetime.now().isoformat(timespec='seconds')}] {msg}", flush=True)


def main():
    if not IMAP_HOST or not SMTP_HOST:
        sys.exit(
            "EMAIL_IMAP_HOST and/or EMAIL_SMTP_HOST are not set — copy the "
            "email settings from env.example into your .env file first."
        )

    _log(f"Email poller started. Checking every {POLL_INTERVAL_SECONDS}s. Ctrl+C to stop.")
    while True:
        try:
            results = poll_once()
            if results:
                for line in results:
                    _log(line)
            else:
                _log("no new email")
        except Exception as exc:  # noqa: BLE001 — keep the loop alive across transient IMAP/SMTP errors
            _log(f"poll cycle failed: {exc}")

        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
