#!/usr/bin/env python3
"""
Autofill Watcher - Processes Airtable records for Sunbiz filing.
Supports LLC, C-Corp, and S-Corp entity types.
Routes to the correct filing script via filing_dispatcher.py.

DEFAULT MODE: Run once — process all pending records, then exit.
WATCH MODE:  Only with --watch flag — poll continuously every 30s.

Usage:
  python3 autofill_watcher.py            # Run once, process pending, exit
  python3 autofill_watcher.py --watch    # Continuous polling (use with caution)
  python3 autofill_watcher.py --dry-run  # Show what would be filed, don't open browser
"""
import os
import sys
import time
import subprocess
from datetime import datetime

# Set display for headless operation
os.environ["DISPLAY"] = ":1"

# Every invocation (the boot service, a manual run, an ad-hoc loop) must see the
# same configuration. The systemd unit loads this file via EnvironmentFile, but a
# hand-started process did not, and silently filed with placeholder RA values.
# Existing environment variables win; the file only fills what is missing.
ENV_FILE = os.environ.get("SUNBIZ_ENV_FILE", "/home/ubuntu/.airtable_env")


def _load_env_file(path):
    try:
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[len("export "):]
                key, _, val = line.partition("=")
                key, val = key.strip(), val.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = val
    except FileNotFoundError:
        pass


_load_env_file(ENV_FILE)

# A rehearsal (DRY_RUN fills the form and stops before payment; TEST_CARD uses a
# card that declines) is NOT a filing. It must never change a record's state —
# otherwise it "completes" a real paid client with fake data and disarms them,
# and the real filing never happens (incident 2026-09-30, PIRAGUA LLC).
REHEARSAL = os.environ.get("DRY_RUN") == "1" or os.environ.get("TEST_CARD") == "1"

from pyairtable import Api

from filing_utils import (
    start_screen_recording,
    stop_screen_recording,
    upload_filing_video,
    VIDEO_AIRTABLE_FIELD,
    RA_ENV_VARS,
    fetch_payment_data_from_ssm,
    payment_card_problem,
)

# Configuration - set these environment variables on EC2
AIRTABLE_API_KEY = os.environ.get("AIRTABLE_API_KEY")
AIRTABLE_BASE_ID = os.environ.get("AIRTABLE_BASE_ID")
AIRTABLE_TABLE_NAME = os.environ.get("AIRTABLE_TABLE_NAME", "Formations")

if not AIRTABLE_API_KEY or not AIRTABLE_BASE_ID:
    print("\u274c Missing AIRTABLE_API_KEY or AIRTABLE_BASE_ID environment variables")
    print("   Set them in /etc/environment or export them before running")
    exit(1)

# Poll interval in seconds (only used in --watch mode)
POLL_INTERVAL = 30

# After this many failed attempts a record is marked 'Needs Review' and disarmed
MAX_AUTOFILL_ATTEMPTS = 3


def get_pending_records():
    """Fetch records ready for autofill (LLC, C-Corp, S-Corp)."""
    api = Api(AIRTABLE_API_KEY)
    table = api.table(AIRTABLE_BASE_ID, AIRTABLE_TABLE_NAME)

    # Accept LLC, C-Corp, and S-Corp entity types
    formula = """AND(
        OR(
            {Formation Status} = 'Pending',
            {Formation Status} = 'In Progress'
        ),
        {Formation State} = 'Florida',
        {Stripe Payment ID} != '',
        OR(
            {Entity Type} = 'LLC',
            {Entity Type} = 'C-Corp',
            {Entity Type} = 'S-Corp'
        ),
        {Autofill} = 'Yes',
        {Formation Status} != 'Filed',
        {Formation Status} != 'Completed'
    )"""

    try:
        records = table.all(formula=formula, sort=["-Payment Date"])
        print(f"\U0001f50d Found {len(records)} record(s) matching autofill criteria")
        for r in records:
            company_name = r['fields'].get('Company Name', 'Unknown')
            status = r['fields'].get('Formation Status', 'NOT SET')
            entity_type = r['fields'].get('Entity Type', 'N/A')
            print(f"   \U0001f4cb {company_name} ({entity_type}) — Status: {status}")
        return records
    except Exception as e:
        print(f"\u274c Error querying Airtable: {e}")
        import traceback
        traceback.print_exc()
        return []


def mark_as_processing(record_id):
    """Mark record as being processed to avoid duplicate runs."""
    api = Api(AIRTABLE_API_KEY)
    table = api.table(AIRTABLE_BASE_ID, AIRTABLE_TABLE_NAME)
    table.update(record_id, {'Formation Status': 'In Progress'})


def clear_autofill_flag(record_id):
    """Set Autofill back to 'No' after a SUCCESSFUL filing so it doesn't re-run."""
    api = Api(AIRTABLE_API_KEY)
    table = api.table(AIRTABLE_BASE_ID, AIRTABLE_TABLE_NAME)
    table.update(record_id, {'Autofill': 'No'})
    print(f"   \U0001f6d1 Autofill flag cleared for {record_id}")


def record_autofill_failure(record_id, record_fields, error_note):
    """Record a failed attempt: increment 'Autofill Attempts', append an error
    note, and leave the record ARMED (Autofill stays 'Yes') so the next poll
    retries. After MAX_AUTOFILL_ATTEMPTS failures, set Formation Status to
    'Needs Review' and disarm."""
    api = Api(AIRTABLE_API_KEY)
    table = api.table(AIRTABLE_BASE_ID, AIRTABLE_TABLE_NAME)
    attempts = int(record_fields.get('Autofill Attempts') or 0) + 1
    note_line = f"Autofill attempt {attempts} failed: {error_note}"
    existing_notes = record_fields.get('Notes', '') or ''
    notes = (existing_notes + "\n" + note_line).strip() if existing_notes else note_line

    if attempts >= MAX_AUTOFILL_ATTEMPTS:
        # typecast=True lets Airtable auto-create the 'Needs Review' select
        # option if it doesn't exist yet (plain update would 422).
        table.update(record_id, {
            'Autofill': 'No',
            'Autofill Attempts': attempts,
            'Formation Status': 'Needs Review',
            'Notes': notes,
        }, typecast=True)
        print(f"   \U0001f6ab {attempts} failed attempts — set 'Needs Review' and disarmed {record_id}")
    else:
        table.update(record_id, {'Autofill Attempts': attempts, 'Notes': notes})
        print(f"   \U0001f501 Attempt {attempts}/{MAX_AUTOFILL_ATTEMPTS} failed — left armed for retry ({record_id})")


def run_autofill(record_id):
    """Run the filing dispatcher for a specific record."""
    script_path = os.path.join(os.path.dirname(__file__), 'filing_dispatcher.py')

    print(f"\n{'=' * 60}")
    print(f"\U0001f680 Starting autofill for record: {record_id}")
    print(f"{'=' * 60}\n")

    result = subprocess.run(
        ['python3', script_path, record_id],
        capture_output=False,
        text=True,
    )

    return result.returncode == 0


def attach_filing_video(record_id, company_name, rec):
    """Stop the screen recording, upload it, and link it on the Airtable
    record. Evidence is valuable on failure too, so this runs either way.
    Never lets a video problem affect the filing outcome."""
    try:
        path = stop_screen_recording(rec)
        url = upload_filing_video(path, company_name.replace(' ', '_'),
                                  dry_run=os.environ.get("DRY_RUN") == "1")
        if url and not REHEARSAL:
            api = Api(AIRTABLE_API_KEY)
            table = api.table(AIRTABLE_BASE_ID, AIRTABLE_TABLE_NAME)
            table.update(record_id, {VIDEO_AIRTABLE_FIELD: url})
            print(f"   \U0001f3ac Filing video linked on record ({VIDEO_AIRTABLE_FIELD})")
    except Exception as e:
        print(f"   \u26a0\ufe0f Filing video attach failed (non-fatal): {e}")


def process_records(records, dry_run=False):
    """Process a list of records. Returns (success_count, fail_count)."""
    success = 0
    failed = 0
    timestamp = datetime.now().strftime("%H:%M:%S")

    for record in records:
        record_id = record['id']
        company_name = record['fields'].get('Company Name', 'Unknown')
        entity_type = record['fields'].get('Entity Type', 'N/A')

        print(f"\n[{timestamp}] \U0001f3e2 Processing: {company_name} ({entity_type})")

        if dry_run:
            print(f"   \U0001f4dd DRY RUN — would file {company_name} ({entity_type})")
            print(f"   Record ID: {record_id}")
            print(f"   Status: {record['fields'].get('Formation Status', 'N/A')}")
            print(f"   Email: {record['fields'].get('Customer Email', 'N/A')}")
            success += 1
            continue

        if REHEARSAL:
            # Run the real browser flow, but leave the record exactly as found:
            # still Pending, still armed, no attempt counted, no video link.
            print(f"   🎭 REHEARSAL — record state will NOT be changed")
            rec = start_screen_recording(company_name)
            try:
                ok = run_autofill(record_id)
            finally:
                attach_filing_video(record_id, company_name, rec)
            outcome = "✅ Rehearsal finished" if ok else "⚠️ Rehearsal failed"
            print(f"[{timestamp}] {outcome}: {company_name} (record untouched)")
            if ok:
                success += 1
            else:
                failed += 1
            continue

        try:
            mark_as_processing(record_id)
            rec = start_screen_recording(company_name)
            try:
                ok = run_autofill(record_id)
            finally:
                attach_filing_video(record_id, company_name, rec)

            if ok:
                # Disarm ONLY on success — a failed attempt stays armed so the
                # next poll retries it (up to MAX_AUTOFILL_ATTEMPTS).
                clear_autofill_flag(record_id)
                print(f"[{timestamp}] \u2705 Completed: {company_name} ({entity_type})")
                success += 1
            else:
                print(f"[{timestamp}] \u26a0\ufe0f Autofill returned non-zero for: {company_name}")
                record_autofill_failure(record_id, record['fields'], "filing dispatcher exited non-zero")
                failed += 1

        except Exception as e:
            print(f"[{timestamp}] \u274c Error processing {company_name}: {e}")
            # Same retry semantics: count the attempt, leave armed for retry
            try:
                record_autofill_failure(record_id, record['fields'], str(e)[:200])
            except Exception:
                pass
            failed += 1

    return success, failed


def run_once(dry_run=False):
    """Run once: fetch pending records, process them, exit."""
    mode = "DRY RUN" if dry_run else "SINGLE RUN"
    print(f"\n\U0001f916 Sunbiz Autofill — {mode}")
    print(f"   Entity types: LLC, C-Corp, S-Corp")
    print(f"   Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 50)

    records = get_pending_records()

    if not records:
        print("\n\u2705 No pending records. Nothing to do.")
        return

    print(f"\n\U0001f4cb {len(records)} record(s) to process")

    success, failed = process_records(records, dry_run=dry_run)

    print(f"\n{'=' * 50}")
    print(f"\U0001f4ca Results: {success} succeeded, {failed} failed")
    print(f"\u2705 Done. Exiting.")


def watch_loop():
    """Continuous polling mode. Only use with --watch flag."""
    print(f"""
\u2554\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2557
\u2551   \u26a0\ufe0f  CONTINUOUS WATCH MODE                              \u2551
\u2551   Entity types: LLC, C-Corp, S-Corp                        \u2551
\u2551   Poll interval: {POLL_INTERVAL} seconds                              \u2551
\u2551   Press Ctrl+C to stop                                       \u2551
\u255a\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u255d
    """)

    while True:
        try:
            records = get_pending_records()

            if records:
                process_records(records)
            else:
                ts = datetime.now().strftime("%H:%M:%S")
                print(f"[{ts}] \U0001f440 Watching... (no new records)", end='\r')

            time.sleep(POLL_INTERVAL)

        except KeyboardInterrupt:
            print("\n\n\U0001f44b Watcher stopped by user")
            break
        except Exception as e:
            print(f"\n[ERROR] {e}")
            print("Retrying in 60 seconds...")
            time.sleep(60)


def acquire_single_instance_lock():
    """Only one watcher may run at a time. A forgotten loop (2026-06-30 ->
    2026-09-30) raced the boot service and grabbed every paid record first."""
    try:
        import fcntl
    except ImportError:  # not Linux (local dev) — nothing to guard against
        return None
    lock_path = os.environ.get("SUNBIZ_LOCK_FILE", "/tmp/sunbiz-autofill.lock")
    # Read-only + world-readable: flock works on a read fd, and a lock file
    # created by root stays usable by ubuntu (sticky /tmp blocks write-opens).
    try:
        fd = os.open(lock_path, os.O_RDONLY)
    except FileNotFoundError:
        fd = os.open(lock_path, os.O_RDONLY | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f"❌ Another autofill watcher is already running (lock {lock_path}). Exiting.")
        sys.exit(3)
    return fd  # keep it open for the life of the process


def require_real_registered_agent():
    """A live filing must never name the placeholder RA (JOHN DOE). Refuse to
    start — before any record is touched, so everything stays armed."""
    missing = [v for v in RA_ENV_VARS if not os.environ.get(v)]
    if missing and not REHEARSAL:
        print(f"❌ LIVE filing refused: Registered Agent not configured ({', '.join(missing)}). "
              f"Set them in {ENV_FILE}. No records were touched.")
        sys.exit(2)


def require_live_payment_card():
    """A live filing paid with a test or expired card fills the whole SunBiz
    form and then declines. Refuse to start instead, before any record is
    touched, so paid clients stay armed until the card is fixed. The health
    check (lambda-monitoring.yml) greps for this line."""
    if REHEARSAL:
        return
    try:
        problem = payment_card_problem(fetch_payment_data_from_ssm("watcher-startup"))
    except Exception as e:  # SSM unreachable is also a reason not to file
        problem = f"could not read /llc/payment ({type(e).__name__})"
    if problem:
        print(f"❌ LIVE filing refused: {problem}. Put a real card in SSM /llc/payment. "
              f"No records were touched.")
        sys.exit(2)


if __name__ == "__main__":
    args = sys.argv[1:]
    _lock = acquire_single_instance_lock()
    require_real_registered_agent()
    require_live_payment_card()
    if REHEARSAL:
        print("🎭 REHEARSAL MODE (DRY_RUN/TEST_CARD) — Airtable records will not be modified")

    if "--dry-run" in args:
        run_once(dry_run=True)
    elif "--watch" in args:
        watch_loop()
    else:
        # Default: run once and exit
        run_once()
