"""Arm and deliver reminders for opted-in Labtech coordinators."""

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import NamedTemporaryFile
import time

MESSAGE = ("Labtech v2 reminder: If reminders are still armed in this session, "
           "review your recorded attempts and decide what needs attention.")
SESSION_ID = re.compile(r"[a-z0-9][a-z0-9_.-]*", re.IGNORECASE | re.ASCII)
ARM_SUFFIX = ".expires"
PROTECTED_REASONS = {"user-hold", "wait-hold", "quarantine", "context-churn", "rate_limit"}
IDLE_REASONS = {"idle", "idle-timeout", "no-wake-reason"}


def gc(city, group, command, *args):
    argv = [os.environ.get("GC_BIN") or "gc", "--city", str(city), group, command, *args, "--json"]
    timeout = 40 if (group, command) == ("session", "nudge") else 15
    try:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, check=True, timeout=timeout)
        return json.loads(result.stdout)
    except subprocess.CalledProcessError as error:
        detail = error.stderr.strip() or f"exit {error.returncode}"
        raise RuntimeError(f"gc {group} {command}: {detail}") from error
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        raise RuntimeError(f"gc {group} {command}: {error}") from error


def now_ms():
    return time.time_ns() // 1_000_000


def is_armed(file):
    try:
        return int(file.read_text(encoding="utf-8")) > now_ms()
    except (FileNotFoundError, ValueError):
        return False


def is_current_protection(value, now):
    if not value:
        return False
    try:
        # GC can emit RFC 3339 timestamps with nanosecond precision.
        value = re.sub(r"(\.\d{6})\d+", r"\1", value).replace("Z", "+00:00")
        expiration = datetime.fromisoformat(value)
        return expiration.tzinfo is None or expiration > now
    except (TypeError, ValueError):
        return True


def eligible_state(session, session_id):
    if (session.get("id") != session_id or session.get("issue_type") != "session"
            or session.get("status") == "closed"):
        return None

    meta = session.get("metadata") or {}
    now = datetime.now(timezone.utc)
    if (any(is_current_protection(meta.get(key), now) for key in ("held_until", "quarantined_until"))
            or meta.get("sleep_intent") in PROTECTED_REASONS
            or meta.get("sleep_reason") in PROTECTED_REASONS
            or meta.get("wait_hold") or meta.get("session_circuit_state") == "open"):
        return None

    state = meta.get("state")
    if state in {"active", "awake"}:
        return "awake"
    if state == "asleep" and meta.get("sleep_reason") in IDLE_REASONS:
        return "asleep"
    return None


def remind(city, session_id, file):
    queue = gc(city, "nudge", "status", session_id)
    if queue["session_id"] != session_id:
        raise RuntimeError("GC resolved a different session")
    pending = any(item["message"] == MESSAGE for item in queue["pending"] + queue["in_flight"])

    # Cold wait-idle delivery and explicit wake can clear holds and cancel
    # waits in GC 1.5.1. Check the exact session just before either call.
    sessions = gc(city, "bd", "show", session_id, "--city", str(city))
    state = eligible_state(sessions[0], session_id) if sessions else None
    if state is None or not is_armed(file):
        return

    if pending:
        if state == "asleep" and not sessions[0]["metadata"].get("wake_request"):
            wake = gc(city, "session", "wake", session_id)
            if wake.get("session_id") != session_id or wake.get("state") != "wake_requested":
                raise RuntimeError("GC did not confirm the wake request")
            print(f"Requested wake for Labtech reminder already queued for {session_id}")
        return

    receipt = gc(city, "session", "nudge", session_id, MESSAGE, "--delivery=wait-idle")
    if receipt.get("session_id") != session_id or receipt.get("outcome") not in {"delivered", "queued"}:
        raise RuntimeError("GC did not confirm the nudge")
    disposition = "Queued" if receipt.get("queued") else "Delivered"
    print(f"{disposition} Labtech reminder for {session_id}")


def tick(city, directory):
    try:
        entries = list(directory.iterdir())
    except FileNotFoundError:
        return 0

    result = 0
    for file in entries:
        session_id = file.name.removesuffix(ARM_SUFFIX)
        if (session_id == file.name or not SESSION_ID.fullmatch(session_id)
                or file.is_symlink() or not file.is_file() or not is_armed(file)):
            continue
        try:
            remind(city, session_id, file)
        except (RuntimeError, OSError, KeyError, TypeError, ValueError) as error:
            print(f"Labtech reminder for {session_id}: {error}", file=sys.stderr)
            result = 1
    return result


def arm(file, hours):
    try:
        duration = math.floor(float(hours) * 3_600_000)
        if duration <= 0:
            raise ValueError
        expires = now_ms() + duration
        expiration = datetime.fromtimestamp(expires / 1000, timezone.utc)
    except (ValueError, OverflowError, OSError) as error:
        raise ValueError("Arm duration must be a positive number of hours within date range") from error

    file.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=file.parent, delete=False) as temp:
        path = Path(temp.name)
        try:
            temp.write(str(expires))
            temp.close()
            path.replace(file)
        finally:
            path.unlink(missing_ok=True)
    timestamp = expiration.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    print(f"Armed {file.stem} until {timestamp}")


def main(args):
    usage = "Usage: python3 reminder.py arm [hours] | disarm | status | tick"
    if not args:
        raise ValueError(usage)
    action, *options = args
    if action not in {"arm", "disarm", "status", "tick"}:
        raise ValueError(usage)
    if options and (action != "arm" or len(options) > 1):
        raise ValueError(usage)
    city = Path(os.environ.get("GC_CITY_PATH") or os.environ.get("GC_CITY") or ".")
    if not city.is_absolute() or not (city / "city.toml").is_file():
        raise ValueError("Run inside a local Gas City session or exec order")
    directory = city / ".gc" / "labtech" / "armed"
    if action == "tick":
        return tick(city, directory)

    session_id = os.environ.get("GC_SESSION_ID", "")
    if not SESSION_ID.fullmatch(session_id):
        raise ValueError("GC_SESSION_ID must identify the coordinating session")
    file = directory / (session_id + ARM_SUFFIX)
    if action == "arm":
        arm(file, options[0] if options else 24)
    elif action == "disarm":
        file.unlink(missing_ok=True)
    else:
        print("armed" if is_armed(file) else "disarmed")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (ValueError, OSError) as error:
        print(f"Labtech: {error}", file=sys.stderr)
        sys.exit(1)
