#!/usr/bin/env python3
"""RotorTally - drone battery cycle log, prop-hour accrual, preflight gate.

A single-file, standard-library-only record keeper for drone operators:

  * every flight is one battery cycle (minutes flown, optional discharge %)
  * prop-set hours accrue separately so you know when to service a set
  * a preflight checklist run must be newer than ``max_preflight_age_hours``
    before any new battery or prop entry is accepted (the gate)

Nothing leaves the machine: there is no server, no socket and no outbound
call anywhere in the runtime path.  The log itself is plain JSON; only the
passphrase *hash* (PBKDF2-HMAC-SHA256) is stored.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import json
import os
import secrets
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

VERSION = "1.0.0"

# ---------------------------------------------------------------------------
# Committed design direction (calm-precise, monospace, terminal dark)
# ---------------------------------------------------------------------------
# One accent: oklch(0.58 0.12 166) == #02906a.  Everything else is a neutral
# ramp.  Every status carries a TEXT token as well, so colour is never the
# only signal.  ANSI truecolor keeps the same accent in the terminal context.
THEME: dict[str, Any] = {
    "accent_oklch": "oklch(0.58 0.12 166)",
    "accent_hex": "#02906a",
    "accent_rgb": (2, 144, 106),
    "surface": "#0b0f0e",  # terminal dark base
    "surface_raised": "#131a18",
    "ink": "#e5ece9",  # primary text, contrast 13.4:1 on surface
    "ink_muted": "#8c9d97",  # secondary text, contrast 5.1:1 on surface
    "rule": "#2b3733",  # box-drawing separators
    "type_family": "mono",
    "density": "compact",
    "shape": "no chrome, monospace columns, box-drawing separators",
}

# ---------------------------------------------------------------------------
# Contract constants
# ---------------------------------------------------------------------------
EXIT_OK = 0
EXIT_USAGE = 2
EXIT_AUTH = 3
EXIT_GATE_CLOSED = 4
EXIT_CONFLICT = 5

SCHEMA_VERSION = 1
PBKDF2_ITERATIONS = 260_000
PASSPHRASE_ATTEMPTS = 3

DEFAULT_MAX_PREFLIGHT_AGE_HOURS = 24.0
DEFAULT_PROP_INTERVAL_HOURS = 25.0
DEFAULT_STORE_PATH = Path.home() / ".rotortally" / "store.json"
DEFAULT_LOG_LIMIT = 20

MAX_BATTERY_MINUTES = 600.0
MAX_PROP_HOURS = 24.0

BATTERY_ENTRY_TYPE = "battery_cycle"
PROP_ENTRY_TYPE = "prop_hours"

DEFAULT_CHECKLIST: tuple[str, ...] = (
    "Airframe and props inspected for cracks, nicks and loose hardware",
    "Battery seated, latched and above 30% charge",
    "Prop guards or cage fitted and secure",
    "Controller linked, firmware versions match",
    "GPS lock acquired and home point recorded",
    "Airspace and weather checked for this site",
)

APP = "rotortally"

# ---------------------------------------------------------------------------
# Errors -> documented exit codes
# ---------------------------------------------------------------------------


class RotorTallyError(Exception):
    """Base class for every handled failure; carries a documented exit code."""

    exit_code = EXIT_USAGE

    def __init__(self, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint


class UsageError(RotorTallyError):
    """Bad flags, bad field values, unreadable or missing store."""

    exit_code = EXIT_USAGE


class AuthError(RotorTallyError):
    """Passphrase could not be verified."""

    exit_code = EXIT_AUTH


class GateClosedError(RotorTallyError):
    """Preflight evidence is missing or stale; the write is refused."""

    exit_code = EXIT_GATE_CLOSED


class ConflictError(RotorTallyError):
    """A state conflict, e.g. the store already exists."""

    exit_code = EXIT_CONFLICT


class StoreMissing(UsageError):
    """No store file at the selected path."""


class StoreCorrupt(UsageError):
    """The store file is not readable RotorTally JSON."""


class StoreWriteError(UsageError):
    """The store could not be written; the previous file is untouched."""


# ---------------------------------------------------------------------------
# Terminal styling: one accent, no colour-only signal
# ---------------------------------------------------------------------------

_ANSI_RESET = "\x1b[0m"


class Style:
    """Minimal ANSI helper.  Disabled for non-TTY output, NO_COLOR, --no-color."""

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    @classmethod
    def from_env(cls, no_color_flag: bool = False) -> Style:
        if no_color_flag or os.environ.get("NO_COLOR"):
            return cls(False)
        if os.environ.get("TERM") == "dumb":
            return cls(False)
        try:
            return cls(bool(sys.stdout.isatty()))
        except (AttributeError, ValueError):
            return cls(False)

    def _wrap(self, code: str, text: str) -> str:
        if not self.enabled:
            return text
        return f"{code}{text}{_ANSI_RESET}"

    def accent(self, text: str) -> str:
        red, green, blue = THEME["accent_rgb"]
        return self._wrap(f"\x1b[38;2;{red};{green};{blue}m", text)

    def bold(self, text: str) -> str:
        return self._wrap("\x1b[1m", text)

    def dim(self, text: str) -> str:
        return self._wrap("\x1b[2m", text)

    def faint(self, text: str) -> str:
        return self._wrap("\x1b[2m", text)

    def banner(self, text: str) -> str:
        """Reverse video: used for CLOSED, so no second hue is introduced."""
        if not self.enabled:
            return text
        return self._wrap("\x1b[7m", f" {text} ")


def out(message: str = "") -> None:
    """Results go to stdout; flushed so prompts on stderr keep their order."""
    print(message)
    sys.stdout.flush()


def err(message: str = "") -> None:
    """Diagnostics and prompts go to stderr so stdout stays pipeable."""
    print(message, file=sys.stderr)
    sys.stderr.flush()


# ---------------------------------------------------------------------------
# Time helpers - every timestamp is UTC ISO-8601
# ---------------------------------------------------------------------------


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso(value: str) -> datetime:
    """Parse a stored UTC ISO-8601 timestamp, tolerating a trailing 'Z'."""
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


# ---------------------------------------------------------------------------
# Passphrase hashing (PBKDF2-HMAC-SHA256, per-store salt)
# ---------------------------------------------------------------------------


def hash_passphrase(passphrase: str, salt_hex: str, iterations: int) -> str:
    digest = hashlib.pbkdf2_hmac(
        "sha256", passphrase.encode("utf-8"), bytes.fromhex(salt_hex), iterations
    )
    return digest.hex()


def verify_passphrase(store: dict[str, Any], passphrase: str) -> bool:
    try:
        expected = str(store["passphrase_hash"])
        salt_hex = str(store["passphrase_salt"])
        iterations = int(store["passphrase_iterations"])
    except (KeyError, TypeError, ValueError):
        return False
    actual = hash_passphrase(passphrase, salt_hex, iterations)
    return hmac.compare_digest(expected, actual)


# ---------------------------------------------------------------------------
# Store: load + atomic save
# ---------------------------------------------------------------------------

REQUIRED_STORE_KEYS = (
    "schema_version",
    "passphrase_hash",
    "passphrase_salt",
    "passphrase_iterations",
    "max_preflight_age_hours",
    "prop_interval_hours",
    "default_checklist",
    "preflight_runs",
    "battery_log",
    "prop_log",
)


def new_store(
    passphrase: str,
    *,
    max_preflight_age_hours: float = DEFAULT_MAX_PREFLIGHT_AGE_HOURS,
    prop_interval_hours: float = DEFAULT_PROP_INTERVAL_HOURS,
) -> dict[str, Any]:
    salt_hex = secrets.token_hex(16)
    now = iso(utc_now())
    return {
        "schema_version": SCHEMA_VERSION,
        "created_at": now,
        "updated_at": now,
        "passphrase_hash": hash_passphrase(passphrase, salt_hex, PBKDF2_ITERATIONS),
        "passphrase_salt": salt_hex,
        "passphrase_iterations": PBKDF2_ITERATIONS,
        "max_preflight_age_hours": float(max_preflight_age_hours),
        "prop_interval_hours": float(prop_interval_hours),
        "default_checklist": list(DEFAULT_CHECKLIST),
        "preflight_runs": [],
        "battery_log": [],
        "prop_log": [],
    }


def store_path_from_args(args: argparse.Namespace) -> Path:
    raw = getattr(args, "store", None)
    if raw:
        return Path(raw).expanduser()
    return DEFAULT_STORE_PATH


def load_store(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise StoreMissing(
            f"No store at {path}; run '{APP} setup'",
            hint=f"Create one with: {APP} --store {path} setup",
        )
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except json.JSONDecodeError as exc:
        raise StoreCorrupt(
            f"Store at {path} is not readable JSON ({exc.msg} at line {exc.lineno})",
            hint=f"Restore a backup, or delete {path} and re-run '{APP} setup'",
        ) from exc
    except OSError as exc:
        raise StoreCorrupt(f"Store at {path} could not be read: {exc.strerror or exc}") from exc

    if not isinstance(data, dict):
        raise StoreCorrupt(f"Store at {path} is not a RotorTally store (expected an object)")
    missing = [key for key in REQUIRED_STORE_KEYS if key not in data]
    if missing:
        raise StoreCorrupt(
            f"Store at {path} is missing required fields: {', '.join(missing)}",
            hint=f"Delete {path} and re-run '{APP} setup' to start a fresh store",
        )
    if int(data.get("schema_version", 0)) > SCHEMA_VERSION:
        raise StoreCorrupt(
            f"Store at {path} uses schema version {data['schema_version']}; "
            f"this build understands version {SCHEMA_VERSION}",
            hint="Upgrade RotorTally to read this store",
        )
    for key in ("preflight_runs", "battery_log", "prop_log"):
        if not isinstance(data[key], list):
            raise StoreCorrupt(f"Store at {path} has a malformed '{key}' collection")
    return data


def save_store(path: Path, store: dict[str, Any]) -> None:
    """Write the whole store atomically: temp file in the same dir, then replace."""
    payload = dict(store)
    payload["updated_at"] = iso(utc_now())
    tmp_name: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle_fd, tmp_name = tempfile.mkstemp(
            prefix=".store-", suffix=".tmp", dir=str(path.parent)
        )
        with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        tmp_name = None
    except OSError as exc:
        raise StoreWriteError(
            f"Could not write store: {exc.strerror or exc}",
            hint=f"Check that {path.parent} is writable",
        ) from exc
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    store["updated_at"] = payload["updated_at"]


# ---------------------------------------------------------------------------
# Authentication: re-prompt on every protected invocation (no session file)
# ---------------------------------------------------------------------------


def read_line_from_stdin() -> str | None:
    """Return the next stdin line without the newline, or None at EOF."""
    line = sys.stdin.readline()
    if line == "":
        return None
    return line.rstrip("\r\n")


def ask_passphrase(prompt: str = "Passphrase: ") -> str | None:
    """Read one passphrase: hidden prompt on a TTY, first stdin line otherwise."""
    if sys.stdin.isatty():
        try:
            return getpass.getpass(prompt, stream=sys.stderr)
        except (EOFError, KeyboardInterrupt):
            return None
    return read_line_from_stdin()


def require_passphrase(store: dict[str, Any]) -> None:
    """Verify the passphrase for this invocation; raise AuthError after 3 misses."""
    for remaining in range(PASSPHRASE_ATTEMPTS, 0, -1):
        passphrase = ask_passphrase()
        if passphrase is None:
            raise AuthError(
                "No passphrase provided - every protected command needs the passphrase",
                hint="Pass it on the first line of stdin, or run on a terminal",
            )
        if verify_passphrase(store, passphrase):
            return
        left = remaining - 1
        if left:
            err(f"Wrong passphrase ({left} attempts left)")
            continue
        raise AuthError(
            "Wrong passphrase (0 attempts left)",
            hint=f"There is no passphrase recovery: delete the store and re-run '{APP} setup'",
        )


def open_authenticated(args: argparse.Namespace) -> tuple[Path, dict[str, Any]]:
    path = store_path_from_args(args)
    store = load_store(path)
    require_passphrase(store)
    return path, store


# ---------------------------------------------------------------------------
# Validation helpers (field-specific messages, exit code 2)
# ---------------------------------------------------------------------------


def parse_number(raw: str | None, field: str, *, allow_none: bool = False) -> float | None:
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        if allow_none:
            return None
        raise UsageError(f"{field} is required")
    try:
        return float(raw)
    except (TypeError, ValueError):
        raise UsageError(f"{field} must be a number (got {raw!r})") from None


def parse_integer(raw: str | None, field: str, *, allow_none: bool = False) -> int | None:
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        if allow_none:
            return None
        raise UsageError(f"{field} is required")
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        raise UsageError(f"{field} must be a whole number (got {raw!r})") from None


def validate_battery_id(raw: str | None) -> str:
    value = (raw or "").strip()
    if not value:
        raise UsageError(
            "battery id must not be empty", hint="Pass --battery <id>, e.g. --battery B1"
        )
    return value


def validate_minutes(raw: str | None) -> float:
    value = parse_number(raw, "minutes")
    assert value is not None
    if not (0 < value <= MAX_BATTERY_MINUTES):
        raise UsageError(f"minutes must be greater than 0 and at most {MAX_BATTERY_MINUTES:.0f}")
    return value


def validate_discharge(raw: str | None) -> float | None:
    value = parse_number(raw, "discharge", allow_none=True)
    if value is None:
        return None
    if not (0 <= value <= 100):
        raise UsageError("discharge must be a percentage between 0 and 100")
    return value


def validate_prop_set_id(raw: str | None) -> str:
    value = (raw or "").strip()
    if not value:
        raise UsageError("prop set id must not be empty", hint="Pass --set <id>, e.g. --set P1")
    return value


def validate_prop_hours(raw: str | None) -> float:
    value = parse_number(raw, "hours")
    assert value is not None
    if not (0 < value <= MAX_PROP_HOURS):
        raise UsageError(f"hours must be greater than 0 and at most {MAX_PROP_HOURS:.0f}")
    return value


def validate_flights(raw: str | None) -> int | None:
    value = parse_integer(raw, "flights", allow_none=True)
    if value is None:
        return None
    if value < 0:
        raise UsageError("flights must be 0 or more")
    return value


def validate_limit(raw: str | None) -> int:
    if raw is None:
        return DEFAULT_LOG_LIMIT
    value = parse_integer(raw, "limit")
    assert value is not None
    if value < 1:
        raise UsageError("limit must be a whole number of 1 or more")
    return value


# ---------------------------------------------------------------------------
# Gate: derived from preflight_runs on every run, never cached
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GateState:
    state: str  # "open" | "closed" | "unverified"
    last_passed_run_id: str | None
    last_passed_at: str | None
    age_hours: float | None
    max_age_hours: float
    reason: str
    open_until: str | None

    @property
    def is_writable(self) -> bool:
        return self.state == "open"


def newest_passed_run(store: dict[str, Any]) -> dict[str, Any] | None:
    candidates: list[tuple[datetime, dict[str, Any]]] = []
    for run in store.get("preflight_runs", []):
        if not isinstance(run, dict) or not run.get("passed"):
            continue
        stamp = run.get("finished_at") or run.get("started_at")
        if not stamp:
            continue
        try:
            candidates.append((parse_iso(str(stamp)), run))
        except ValueError:
            continue
    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0])
    return candidates[-1][1]


def derive_gate(store: dict[str, Any], now: datetime | None = None) -> GateState:
    """Compute the gate from preflight_runs.

    Boundary rule (documented and unit-tested): a run whose age is exactly the
    configured maximum is still OPEN; the gate closes once the age is greater
    than the limit ("older than max_preflight_age_hours").
    """
    max_age = float(store.get("max_preflight_age_hours", DEFAULT_MAX_PREFLIGHT_AGE_HOURS))
    moment = now or utc_now()
    run = newest_passed_run(store)
    if run is None:
        return GateState(
            state="unverified",
            last_passed_run_id=None,
            last_passed_at=None,
            age_hours=None,
            max_age_hours=max_age,
            reason="no passed preflight on record",
            open_until=None,
        )
    finished = parse_iso(str(run.get("finished_at") or run.get("started_at")))
    age_hours = (moment - finished).total_seconds() / 3600.0
    open_until = iso(finished + timedelta(hours=max_age))
    state = "open" if age_hours <= max_age else "closed"
    reason = f"last preflight {age_hours:.1f}h ago, limit {max_age:.1f}h"
    return GateState(
        state=state,
        last_passed_run_id=str(run.get("run_id") or ""),
        last_passed_at=iso(finished),
        age_hours=age_hours,
        max_age_hours=max_age,
        reason=reason,
        open_until=open_until,
    )


def require_open_gate(store: dict[str, Any]) -> GateState:
    gate = derive_gate(store)
    if gate.state == "open":
        return gate
    if gate.state == "closed":
        detail = f"last preflight {gate.age_hours:.1f}h ago, limit {gate.max_age_hours:.1f}h"
    else:
        detail = "no passed preflight on record"
    raise GateClosedError(
        f"Preflight gate closed ({detail}) - run '{APP} preflight'",
        hint="Reads always work: run 'status', 'battery log' or 'prop log' to inspect the store",
    )


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------


def battery_totals(store: dict[str, Any]) -> list[dict[str, Any]]:
    totals: dict[str, dict[str, Any]] = {}
    for entry in store.get("battery_log", []):
        if entry.get("type") != BATTERY_ENTRY_TYPE:
            continue
        battery_id = str(entry.get("battery_id", ""))
        bucket = totals.setdefault(
            battery_id, {"battery_id": battery_id, "cycles": 0, "minutes": 0.0}
        )
        bucket["cycles"] += 1
        bucket["minutes"] += float(entry.get("minutes", 0.0))
    return sorted(totals.values(), key=lambda row: row["battery_id"])


def prop_totals(store: dict[str, Any]) -> list[dict[str, Any]]:
    interval = float(store.get("prop_interval_hours", DEFAULT_PROP_INTERVAL_HOURS))
    totals: dict[str, dict[str, Any]] = {}
    for entry in store.get("prop_log", []):
        if entry.get("type") != PROP_ENTRY_TYPE:
            continue
        set_id = str(entry.get("prop_set_id", ""))
        bucket = totals.setdefault(
            set_id,
            {"prop_set_id": set_id, "hours": 0.0, "flights": 0, "interval_hours": interval},
        )
        bucket["hours"] += float(entry.get("hours", 0.0))
        flights = entry.get("flights")
        if isinstance(flights, int):
            bucket["flights"] += flights
    rows = []
    for bucket in sorted(totals.values(), key=lambda row: row["prop_set_id"]):
        bucket["remaining_hours"] = bucket["interval_hours"] - bucket["hours"]
        bucket["service_due"] = bucket["hours"] >= bucket["interval_hours"]
        rows.append(bucket)
    return rows


def newest_first(entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order log entries newest-first.

    Timestamps have second granularity, so two entries logged in the same second
    tie; the store is append-ordered, so the later index wins the tie.
    """
    indexed = list(enumerate(entries))
    indexed.sort(key=lambda pair: (str(pair[1].get("logged_at", "")), pair[0]), reverse=True)
    return [entry for _index, entry in indexed]


def cycle_indexes(entries: Sequence[dict[str, Any]]) -> dict[str, int]:
    """Map entry_id -> that battery's cycle number, counted oldest-first."""
    running: dict[str, int] = {}
    indexes: dict[str, int] = {}
    for entry in entries:
        battery_id = str(entry.get("battery_id", ""))
        running[battery_id] = running.get(battery_id, 0) + 1
        indexes[str(entry.get("entry_id", ""))] = running[battery_id]
    return indexes


# ---------------------------------------------------------------------------
# Rendering: aligned monospace columns, box-drawing rules
# ---------------------------------------------------------------------------


def hrule(width: int = 62) -> str:
    """Box-drawing separator; the only chrome this interface uses."""
    return "─" * width


def render_battery_summary(rows: Sequence[dict[str, Any]]) -> list[str]:
    """Aligned summary.  A lone battery reads exactly 'B1  2 cycles  25.0 min'."""
    id_width = max([len(row["battery_id"]) for row in rows], default=0)
    cycle_cells = [str(row["cycles"]) for row in rows]
    cycle_width = max([len(cell) for cell in cycle_cells], default=0)
    minute_cells = [f"{row['minutes']:.1f}" for row in rows]
    minute_width = max([len(cell) for cell in minute_cells], default=0)
    head = "BATTERY"
    if id_width > len(head):
        head = head.ljust(id_width)
    lines = [f"{head}  CYCLES  MINUTES"]
    for row, cycle_cell, minute_cell in zip(rows, cycle_cells, minute_cells):
        lines.append(
            f"{row['battery_id']:<{id_width}}  "
            f"{cycle_cell:>{cycle_width}} cycles  {minute_cell:>{minute_width}} min"
        )
    return lines


def render_prop_summary(rows: Sequence[dict[str, Any]]) -> list[str]:
    id_width = max([len(row["prop_set_id"]) for row in rows], default=0)
    hour_cells = [f"{row['hours']:.1f}" for row in rows]
    hour_width = max([len(cell) for cell in hour_cells], default=0)
    head = "PROP SET"
    if id_width > len(head):
        head = head.ljust(id_width)
    lines = [f"{head}  HOURS  OF  REMAINING"]
    for row, hour_cell in zip(rows, hour_cells):
        marker = "  SERVICE DUE" if row.get("service_due") else ""
        lines.append(
            f"{row['prop_set_id']:<{id_width}}  "
            f"{hour_cell:>{hour_width}}h of {row['interval_hours']:.1f}h  "
            f"{row['remaining_hours']:.1f}h remaining{marker}"
        )
    return lines


def render_battery_entries(
    entries: Sequence[dict[str, Any]], indexes: dict[str, int] | None = None
) -> list[str]:
    """Aligned cycle table: header row, right-aligned numbers, per-battery cycle index.

    ``indexes`` is computed from the store's append order (chronological) so the
    cycle number of an entry never depends on the order it is displayed in.
    """
    if not entries:
        return []
    if indexes is None:
        indexes = cycle_indexes(sorted(entries, key=lambda e: str(e.get("logged_at", ""))))
    stamps = [str(entry.get("logged_at", "")) for entry in entries]
    stamp_width = max([len("LOGGED_AT")] + [len(stamp) for stamp in stamps])
    ids = [str(entry.get("battery_id", "")) for entry in entries]
    id_width = max([len("BATTERY")] + [len(value) for value in ids])
    minutes = [f"{float(entry.get('minutes', 0.0)):.1f} min" for entry in entries]
    minute_width = max([len("MINUTES")] + [len(value) for value in minutes])
    cycles = [str(indexes.get(str(entry.get("entry_id", "")), 0)) for entry in entries]
    cycle_width = max([len("CYCLE")] + [len(value) for value in cycles])
    lines = [
        (
            f"{'LOGGED_AT':<{stamp_width}}  {'BATTERY':<{id_width}}  "
            f"{'MINUTES':>{minute_width}}  {'CYCLE':>{cycle_width}}  DETAIL"
        )
    ]
    for entry, stamp, battery_id, minute_cell, cycle_cell in zip(
        entries, stamps, ids, minutes, cycles
    ):
        discharge = entry.get("discharge_pct")
        discharge_text = (
            f"discharge {float(discharge):.0f}%" if discharge is not None else "discharge n/a"
        )
        notes = str(entry.get("notes") or "").strip()
        detail = discharge_text + (f"  notes: {notes}" if notes else "")
        lines.append(
            f"{stamp:<{stamp_width}}  {battery_id:<{id_width}}  "
            f"{minute_cell:>{minute_width}}  {cycle_cell:>{cycle_width}}  {detail}"
        )
    return lines


def render_prop_entries(entries: Sequence[dict[str, Any]]) -> list[str]:
    if not entries:
        return []
    stamps = [str(entry.get("logged_at", "")) for entry in entries]
    stamp_width = max([len("LOGGED_AT")] + [len(stamp) for stamp in stamps])
    ids = [str(entry.get("prop_set_id", "")) for entry in entries]
    id_width = max([len("PROP SET")] + [len(value) for value in ids])
    hours = [f"{float(entry.get('hours', 0.0)):.2f}" for entry in entries]
    hour_width = max([len("HOURS")] + [len(value) for value in hours])
    flight_cells = [
        str(entry["flights"]) if isinstance(entry.get("flights"), int) else "-" for entry in entries
    ]
    flight_width = max([len("FLIGHTS")] + [len(cell) for cell in flight_cells])
    lines = [
        (
            f"{'LOGGED_AT':<{stamp_width}}  {'PROP SET':<{id_width}}  "
            f"{'HOURS':>{hour_width}}  {'FLIGHTS':>{flight_width}}  NOTES"
        )
    ]
    for stamp, set_id, hour_cell, flight_cell, entry in zip(
        stamps, ids, hours, flight_cells, entries
    ):
        notes = str(entry.get("notes") or "").strip() or "-"
        lines.append(
            f"{stamp:<{stamp_width}}  {set_id:<{id_width}}  "
            f"{hour_cell + 'h':>{hour_width + 1}}  {flight_cell:>{flight_width}}  {notes}"
        )
    return lines


def gate_line(style: Style, gate: GateState) -> str:
    if gate.state == "open":
        label = style.accent(style.bold("OPEN"))
        return f"Gate: {label} ({gate.reason})"
    if gate.state == "closed":
        label = style.banner("CLOSED")
        return f"Gate: {label} ({gate.reason})"
    label = style.dim("UNVERIFIED")
    return f"Gate: {label} - run '{APP} preflight'"


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def cmd_setup(args: argparse.Namespace, style: Style) -> int:
    path = store_path_from_args(args)
    if path.exists():
        raise ConflictError(
            f"Store already exists at {path}",
            hint=f"Pick another --store path, or delete {path} to start over",
        )
    max_age = parse_number(args.max_preflight_age_hours, "max-preflight-age-hours")
    interval = parse_number(args.prop_interval_hours, "prop-interval-hours")
    assert max_age is not None and interval is not None
    if max_age <= 0:
        raise UsageError("max-preflight-age-hours must be greater than 0")
    if interval <= 0:
        raise UsageError("prop-interval-hours must be greater than 0")

    first = ask_passphrase("New passphrase: ")
    if first is None or first == "":
        raise UsageError(
            "Passphrase must not be empty",
            hint="Pipe the passphrase twice (one line each) when stdin is not a TTY",
        )
    second = ask_passphrase("Repeat passphrase: ")
    if second is None or second != first:
        raise UsageError("Passphrases do not match")

    store = new_store(first, max_preflight_age_hours=max_age, prop_interval_hours=interval)
    save_store(path, store)

    out(f"Store created at {path}")
    out(f"  max preflight age : {max_age:.1f}h")
    out(f"  prop interval     : {interval:.1f}h")
    out(f"  checklist items   : {len(store['default_checklist'])}")
    out(f"  schema version    : {SCHEMA_VERSION}")
    out()
    out(style.dim(f"Next: {APP} --store {path} preflight --check-all"))
    return EXIT_OK


def cmd_unlock(args: argparse.Namespace, style: Style) -> int:
    path = store_path_from_args(args)
    store = load_store(path)
    require_passphrase(store)
    out("Passphrase verified")
    out(style.dim("No session was created - every protected command re-verifies the passphrase."))
    return EXIT_OK


def cmd_status(args: argparse.Namespace, style: Style) -> int:
    _path, store = open_authenticated(args)
    gate = derive_gate(store)
    batteries = battery_totals(store)
    props = prop_totals(store)

    if getattr(args, "json", False):
        document = {
            "gate": {
                "state": gate.state,
                "last_passed_run_id": gate.last_passed_run_id,
                "last_passed_at": gate.last_passed_at,
                "age_hours": None if gate.age_hours is None else round(gate.age_hours, 3),
                "max_age_hours": gate.max_age_hours,
                "open_until": gate.open_until,
                "reason": gate.reason,
            },
            "batteries": [
                {
                    "battery_id": row["battery_id"],
                    "cycles": row["cycles"],
                    "minutes": round(row["minutes"], 2),
                }
                for row in batteries
            ],
            "props": [
                {
                    "prop_set_id": row["prop_set_id"],
                    "hours": round(row["hours"], 3),
                    "flights": row["flights"],
                    "interval_hours": row["interval_hours"],
                    "remaining_hours": round(row["remaining_hours"], 3),
                    "service_due": row["service_due"],
                }
                for row in props
            ],
        }
        out(json.dumps(document, indent=2))
        return EXIT_OK

    out(gate_line(style, gate))
    out(style.faint(hrule()))
    out()
    out(style.bold("Batteries"))
    out("\n".join(render_battery_summary(batteries)))
    if not batteries:
        out(
            style.dim(
                f"no battery cycles logged yet - run '{APP} battery add --battery <id> --minutes <n>'"
            )
        )
    out()
    out(style.bold("Prop sets"))
    out("\n".join(render_prop_summary(props)))
    if not props:
        out(style.dim(f"no prop hours logged yet - run '{APP} prop add --set <id> --hours <n>'"))
    out()
    if gate.state == "open":
        out(style.accent(f"Writes accepted until {gate.open_until}"))
    else:
        out(f"Run '{APP} preflight' to open the gate before logging new entries.")
    out(style.dim(f"preflight runs on record: {len(store.get('preflight_runs', []))}"))
    return EXIT_OK


def interactive_answer(prompt: str) -> str | None:
    """Read one checklist answer.  Returns None on EOF or Ctrl-C (abort)."""
    sys.stderr.write(prompt)
    sys.stderr.flush()
    try:
        if sys.stdin.isatty():
            line = input()
        else:
            line = read_line_from_stdin()
    except KeyboardInterrupt:
        return None
    if line is None:
        return None
    return line.strip().lower()


def cmd_preflight(args: argparse.Namespace, style: Style) -> int:
    path, store = open_authenticated(args)
    checklist = [str(item) for item in store.get("default_checklist", []) if str(item).strip()]
    if not checklist:
        raise UsageError(
            "Store has no checklist items - re-run setup to restore the default checklist",
            hint=f"Delete {path} and run '{APP} setup' again",
        )

    total = len(checklist)
    checked: list[dict[str, Any]] = []
    started_at = iso(utc_now())
    check_all = bool(getattr(args, "check_all", False))

    out(style.bold(f"Preflight checklist ({total} items)"))
    for index, label in enumerate(checklist, start=1):
        if check_all:
            checked.append({"label": label, "checked": True})
            out(f"  [{index}/{total}] {label}  {style.accent('yes')}")
            continue
        prompt = f"[{index}/{total}] {label} [y/n/q]: "
        while True:
            answer = interactive_answer(prompt)
            if answer is None:
                raise UsageError(
                    "Preflight aborted - no run recorded",
                    hint="Nothing was written to preflight_runs",
                )
            if answer in ("y", "yes"):
                checked.append({"label": label, "checked": True})
                out(f"  [{index}/{total}] {label}  {style.accent('yes')}")
                break
            if answer in ("n", "no"):
                checked.append({"label": label, "checked": False})
                out(f"  [{index}/{total}] {label}  n")
                break
            if answer in ("q", "quit"):
                raise UsageError(
                    "Preflight aborted - no run recorded",
                    hint="Nothing was written to preflight_runs",
                )
            err("Please answer y (yes), n (no) or q (quit).")

    confirmed = sum(1 for item in checked if item["checked"])
    passed = confirmed == total
    finished_at = iso(utc_now())
    run = {
        "run_id": new_id("pf"),
        "started_at": started_at,
        "finished_at": finished_at,
        "items": checked,
        "passed": passed,
    }
    store.setdefault("preflight_runs", []).append(run)
    save_store(path, store)

    out()
    out(f"{confirmed}/{total} confirmed, {total - confirmed} failed")
    out(f"Run {run['run_id']} recorded at {finished_at}")
    if passed:
        gate = derive_gate(store)
        out(style.accent(f"Preflight passed - gate open until {gate.open_until}"))
        return EXIT_OK
    err("Preflight NOT passed - gate remains closed")
    return EXIT_GATE_CLOSED


def _prompt_if_missing(raw: str | None, prompt: str) -> str | None:
    """Re-prompt once for a missing required value - only on an interactive TTY."""
    if raw not in (None, "") or not sys.stdin.isatty():
        return raw
    sys.stderr.write(prompt)
    sys.stderr.flush()
    try:
        return input()
    except (EOFError, KeyboardInterrupt):
        return None


def cmd_battery_add(args: argparse.Namespace, style: Style) -> int:
    path, store = open_authenticated(args)

    battery_raw = _prompt_if_missing(args.battery, "Battery id: ")
    minutes_raw = _prompt_if_missing(args.minutes, "Flight minutes: ")
    battery_id = validate_battery_id(battery_raw)
    minutes = validate_minutes(minutes_raw)
    discharge = validate_discharge(args.discharge)
    notes = (args.notes or "").strip()
    gate = require_open_gate(store)

    entry = {
        "entry_id": new_id("bc"),
        "type": BATTERY_ENTRY_TYPE,
        "battery_id": battery_id,
        "minutes": minutes,
        "discharge_pct": discharge,
        "notes": notes,
        "logged_at": iso(utc_now()),
        "preflight_run_id": gate.last_passed_run_id or "",
    }
    store.setdefault("battery_log", []).append(entry)
    save_store(path, store)

    totals = {row["battery_id"]: row for row in battery_totals(store)}
    cycles = totals[battery_id]["cycles"]
    out(f"Logged battery_cycle for {battery_id}: {minutes:.1f} min (cycle {cycles})")
    if discharge is not None:
        out(style.dim(f"  discharge {discharge:.0f}%  gate run {entry['preflight_run_id']}"))
    else:
        out(style.dim(f"  gate run {entry['preflight_run_id']}"))
    return EXIT_OK


def cmd_battery_log(args: argparse.Namespace, style: Style) -> int:
    _path, store = open_authenticated(args)
    limit = validate_limit(getattr(args, "limit", None))
    battery_filter = (getattr(args, "battery", None) or "").strip()

    rows = battery_totals(store)
    if battery_filter:
        rows = [row for row in rows if row["battery_id"] == battery_filter]

    all_entries = [
        entry for entry in store.get("battery_log", []) if entry.get("type") == BATTERY_ENTRY_TYPE
    ]
    cycle_map = cycle_indexes(all_entries)
    entries = [
        entry
        for entry in all_entries
        if not battery_filter or entry.get("battery_id") == battery_filter
    ]
    total_shown = len(entries)
    entries = newest_first(entries)[:limit]

    if getattr(args, "json", False):
        out(json.dumps(entries, indent=2))
        return EXIT_OK

    out("\n".join(render_battery_summary(rows)))
    out()
    if not entries:
        if battery_filter:
            out(
                f"No battery cycles logged for {battery_filter} yet - run "
                f"{APP} battery add --battery {battery_filter} --minutes <n>"
            )
        else:
            out(
                f"No battery cycles logged yet - run {APP} battery add --battery <id> --minutes <n>"
            )
        return EXIT_OK
    out(style.bold(f"Cycles (newest first, {len(entries)} of {total_shown} shown)"))
    out("\n".join(render_battery_entries(entries, cycle_map)))
    return EXIT_OK


def cmd_prop_add(args: argparse.Namespace, style: Style) -> int:
    path, store = open_authenticated(args)

    set_raw = _prompt_if_missing(args.set, "Prop set id: ")
    hours_raw = _prompt_if_missing(args.hours, "Hours flown: ")
    set_id = validate_prop_set_id(set_raw)
    hours = validate_prop_hours(hours_raw)
    flights = validate_flights(getattr(args, "flights", None))
    notes = (args.notes or "").strip()
    gate = require_open_gate(store)

    entry = {
        "entry_id": new_id("ph"),
        "type": PROP_ENTRY_TYPE,
        "prop_set_id": set_id,
        "hours": hours,
        "flights": flights,
        "notes": notes,
        "logged_at": iso(utc_now()),
        "preflight_run_id": gate.last_passed_run_id or "",
    }
    store.setdefault("prop_log", []).append(entry)
    save_store(path, store)

    rows = {row["prop_set_id"]: row for row in prop_totals(store)}
    total = rows[set_id]
    marker = "  SERVICE DUE" if total["service_due"] else ""
    out(
        f"Logged prop_hours for {set_id}: +{hours:.1f}h "
        f"({total['hours']:.1f}h total, {total['remaining_hours']:.1f}h remaining){marker}"
    )
    out(style.dim(f"  gate run {entry['preflight_run_id']}"))
    return EXIT_OK


def cmd_prop_log(args: argparse.Namespace, style: Style) -> int:
    _path, store = open_authenticated(args)
    limit = validate_limit(getattr(args, "limit", None))
    set_filter = (getattr(args, "set", None) or "").strip()

    rows = prop_totals(store)
    if set_filter:
        rows = [row for row in rows if row["prop_set_id"] == set_filter]

    entries = [entry for entry in store.get("prop_log", []) if entry.get("type") == PROP_ENTRY_TYPE]
    if set_filter:
        entries = [entry for entry in entries if entry.get("prop_set_id") == set_filter]
    entries = newest_first(entries)[:limit]

    if getattr(args, "json", False):
        out(json.dumps(entries, indent=2))
        return EXIT_OK

    out("\n".join(render_prop_summary(rows)))
    out()
    if not entries:
        if set_filter:
            out(
                f"No prop hours logged for {set_filter} yet - run "
                f"{APP} prop add --set {set_filter} --hours <n>"
            )
        else:
            out(f"No prop hours logged yet - run {APP} prop add --set <id> --hours <n>")
        return EXIT_OK
    all_prop_entries = [
        entry for entry in store.get("prop_log", []) if entry.get("type") == PROP_ENTRY_TYPE
    ]
    out(style.bold(f"Hour entries (newest first, {len(entries)} of {len(all_prop_entries)} shown)"))
    out("\n".join(render_prop_entries(entries)))
    return EXIT_OK


# ---------------------------------------------------------------------------
# argparse surface
# ---------------------------------------------------------------------------

EPILOG = f"""\
examples:
  {APP} setup                                  # create ~/.rotortally/store.json
  {APP} preflight --check-all                  # open the gate for 24h
  {APP} battery add --battery B1 --minutes 12.5 --discharge 40
  {APP} prop add --set P1 --hours 0.8 --flights 2
  {APP} battery log --limit 5
  {APP} prop log --json
  {APP} status

exit codes:
  0 ok   2 usage/validation   3 passphrase rejected   4 preflight gate closed
  5 state conflict (store already exists)

Every protected command verifies the passphrase on that invocation; no session
or token is ever written to disk."""


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--store",
        metavar="PATH",
        default=argparse.SUPPRESS,
        help=f"store file to use (default: {DEFAULT_STORE_PATH})",
    )
    common.add_argument(
        "--no-color",
        action="store_true",
        default=argparse.SUPPRESS,
        help="never emit ANSI colour (NO_COLOR is honoured too)",
    )

    parser = argparse.ArgumentParser(
        prog=APP,
        description=(
            "Drone battery cycle log, prop-hour accrual and a preflight gate that "
            "blocks new log entries when the last passed preflight is missing or stale."
        ),
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[common],
    )
    parser.add_argument("--version", action="version", version=f"{APP} {VERSION}")
    # NOTE: --store/--no-color keep default=SUPPRESS on the shared parent action so
    # that a value given before the subcommand is not overwritten by the subparser.
    parser.set_defaults(func=None, _parser=parser)

    sub = parser.add_subparsers(dest="command", metavar="COMMAND", title="commands")

    p_setup = sub.add_parser(
        "setup",
        parents=[common],
        help="create a passphrase-protected store",
        description=(
            "Create the store: prompt for a new passphrase twice, write the defaults and "
            "seed the default checklist. This is where the passphrase is set - no earlier "
            "passphrase is required."
        ),
    )
    p_setup.add_argument(
        "--max-preflight-age-hours",
        metavar="HOURS",
        default="24",
        help="hours a passed preflight stays valid (default 24, > 0)",
    )
    p_setup.add_argument(
        "--prop-interval-hours",
        metavar="HOURS",
        default="25",
        help="service interval per prop set in hours (default 25, > 0)",
    )
    p_setup.set_defaults(func=cmd_setup)

    p_unlock = sub.add_parser(
        "unlock",
        parents=[common],
        help="verify the passphrase and exit (creates no session)",
        description=(
            "Verify the passphrase for this store without creating a session. "
            "The passphrase is required on this invocation."
        ),
    )
    p_unlock.set_defaults(func=cmd_unlock)

    p_status = sub.add_parser(
        "status",
        parents=[common],
        help="show gate state, battery cycles and prop hours",
        description=(
            "Print the derived gate state and totals. Exits 0 whenever the passphrase "
            "verified, whatever the gate state. The passphrase is required on this invocation."
        ),
    )
    p_status.add_argument(
        "--json", action="store_true", help="emit one machine-readable JSON object"
    )
    p_status.set_defaults(func=cmd_status)

    p_preflight = sub.add_parser(
        "preflight",
        parents=[common],
        help="run the preflight checklist and record the result",
        description=(
            "Walk the stored checklist one item at a time (y/n/q) and append the run "
            "to preflight_runs. The passphrase is required on this invocation."
        ),
    )
    p_preflight.add_argument(
        "--check-all",
        action="store_true",
        help="confirm every item non-interactively (scripted runs)",
    )
    p_preflight.set_defaults(func=cmd_preflight)

    p_battery = sub.add_parser(
        "battery",
        parents=[common],
        help="battery cycle commands (add, log)",
        description=(
            "Record battery cycles and read the history back. "
            "Every action requires the passphrase on that invocation."
        ),
    )
    p_battery.set_defaults(func=None, _parser=p_battery)
    battery_sub = p_battery.add_subparsers(dest="battery_command", metavar="ACTION")

    p_battery_add = battery_sub.add_parser(
        "add",
        parents=[common],
        help="append one battery cycle (gate must be open)",
        description=(
            "Append one cycle to battery_log. The preflight gate must be open or the "
            "write is refused with exit code 4. The passphrase is required on this invocation."
        ),
    )
    p_battery_add.add_argument(
        "--battery",
        metavar="ID",
        default=None,
        help="battery id, e.g. B1 (required; prompts on a TTY when omitted)",
    )
    p_battery_add.add_argument(
        "--minutes", metavar="MIN", default=None, help="flight minutes, 0 < MIN <= 600 (required)"
    )
    p_battery_add.add_argument(
        "--discharge", metavar="PCT", default=None, help="discharge percent, 0-100 (optional)"
    )
    p_battery_add.add_argument(
        "--notes", metavar="TEXT", default="", help="free-text note (optional)"
    )
    p_battery_add.set_defaults(func=cmd_battery_add)

    p_battery_log = battery_sub.add_parser(
        "log",
        parents=[common],
        help="list battery cycles newest-first with per-battery totals",
        description="Read-only: works even when the gate is closed. The passphrase is required on this invocation.",
    )
    p_battery_log.add_argument(
        "--battery", metavar="ID", default=None, help="only show this battery id"
    )
    p_battery_log.add_argument(
        "--limit",
        metavar="N",
        default=None,
        help=f"how many entries to list (default {DEFAULT_LOG_LIMIT}, >= 1)",
    )
    p_battery_log.add_argument(
        "--json", action="store_true", help="emit the raw entries as one JSON array"
    )
    p_battery_log.set_defaults(func=cmd_battery_log)

    p_prop = sub.add_parser(
        "prop",
        parents=[common],
        help="prop-hour commands (add, log)",
        description=(
            "Accrue prop-set hours and read the history back. "
            "Every action requires the passphrase on that invocation."
        ),
    )
    p_prop.set_defaults(func=None, _parser=p_prop)
    prop_sub = p_prop.add_subparsers(dest="prop_command", metavar="ACTION")

    p_prop_add = prop_sub.add_parser(
        "add",
        parents=[common],
        help="accrue hours on a prop set (gate must be open)",
        description=(
            "Append one entry to prop_log. The preflight gate must be open or the write "
            "is refused with exit code 4. The passphrase is required on this invocation."
        ),
    )
    p_prop_add.add_argument(
        "--set",
        metavar="ID",
        default=None,
        help="prop set id, e.g. P1 (required; prompts on a TTY when omitted)",
    )
    p_prop_add.add_argument(
        "--hours", metavar="HOURS", default=None, help="hours flown, 0 < HOURS <= 24 (required)"
    )
    p_prop_add.add_argument(
        "--flights", metavar="N", default=None, help="flights flown on this set, >= 0 (optional)"
    )
    p_prop_add.add_argument("--notes", metavar="TEXT", default="", help="free-text note (optional)")
    p_prop_add.set_defaults(func=cmd_prop_add)

    p_prop_log = prop_sub.add_parser(
        "log",
        parents=[common],
        help="list prop hours newest-first against the service interval",
        description="Read-only: works even when the gate is closed. The passphrase is required on this invocation.",
    )
    p_prop_log.add_argument("--set", metavar="ID", default=None, help="only show this prop set id")
    p_prop_log.add_argument(
        "--limit",
        metavar="N",
        default=None,
        help=f"how many entries to list (default {DEFAULT_LOG_LIMIT}, >= 1)",
    )
    p_prop_log.add_argument(
        "--json", action="store_true", help="emit the raw entries as one JSON array"
    )
    p_prop_log.set_defaults(func=cmd_prop_log)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    handler: Callable[[argparse.Namespace, Style], int] | None = getattr(args, "func", None)
    if handler is None:
        # A bare invocation (or `rotortally battery`) prints help and exits 0:
        # help-first output is the documented entry point for this tool.
        target: argparse.ArgumentParser = getattr(args, "_parser", parser)
        target.print_help()
        return EXIT_OK
    style = Style.from_env(no_color_flag=bool(getattr(args, "no_color", False)))
    try:
        return handler(args, style)
    except RotorTallyError as exc:
        err(f"error: {exc.message}")
        if exc.hint:
            err(f"hint: {exc.hint}")
        return exc.exit_code
    except KeyboardInterrupt:
        err("aborted - nothing was written")
        return EXIT_USAGE
    except BrokenPipeError:
        # `rotortally battery log | head` closes the pipe early: exit quietly.
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except OSError:
            pass
        return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
