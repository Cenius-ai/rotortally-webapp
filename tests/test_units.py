"""Unit tests for the RotorTally core: store io, passphrase hashing, gate, validators.

Runs under both ``python -m unittest discover tests`` and ``pytest``.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import rotortally as rt


def make_store(passphrase: str = "hangar-door-42") -> dict:
    return rt.new_store(passphrase)


def iso_hours_ago(hours: float, now: datetime | None = None) -> str:
    moment = now or rt.utc_now()
    return rt.iso(moment - timedelta(hours=hours))


class PassphraseHashingTests(unittest.TestCase):
    def test_hash_round_trip(self):
        store = make_store("correct horse")
        self.assertTrue(rt.verify_passphrase(store, "correct horse"))
        self.assertFalse(rt.verify_passphrase(store, "correct horsE"))
        self.assertFalse(rt.verify_passphrase(store, ""))

    def test_salt_is_per_store(self):
        first = make_store("same passphrase")
        second = make_store("same passphrase")
        self.assertNotEqual(first["passphrase_salt"], second["passphrase_salt"])
        self.assertNotEqual(first["passphrase_hash"], second["passphrase_hash"])
        self.assertEqual(first["passphrase_iterations"], rt.PBKDF2_ITERATIONS)

    def test_plaintext_never_stored(self):
        passphrase = "a-very-distinctive-passphrase"
        store = make_store(passphrase)
        blob = json.dumps(store)
        self.assertNotIn(passphrase, blob)
        self.assertIn("passphrase_hash", store)
        self.assertIn("passphrase_salt", store)

    def test_hash_is_deterministic_for_same_salt_and_rounds(self):
        salt = "0" * 32
        first = rt.hash_passphrase("pw", salt, 1000)
        second = rt.hash_passphrase("pw", salt, 1000)
        self.assertEqual(first, second)
        self.assertEqual(len(first), 64)


class StoreIoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "store.json"

    def test_save_then_load_round_trip(self):
        store = make_store()
        store["battery_log"].append(
            {
                "entry_id": "bc_1",
                "type": rt.BATTERY_ENTRY_TYPE,
                "battery_id": "B1",
                "minutes": 12.5,
                "discharge_pct": 40.0,
                "notes": "hover practice",
                "logged_at": rt.iso(rt.utc_now()),
                "preflight_run_id": "pf_1",
            }
        )
        rt.save_store(self.path, store)
        loaded = rt.load_store(self.path)

        self.assertEqual(loaded["battery_log"], store["battery_log"])
        self.assertEqual(loaded["preflight_runs"], [])
        self.assertEqual(loaded["prop_log"], [])
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        for key in ("preflight_runs", "battery_log", "prop_log"):
            self.assertIn(key, raw)
        self.assertEqual(raw["schema_version"], rt.SCHEMA_VERSION)

    def test_missing_store_raises_store_missing(self):
        with self.assertRaises(rt.StoreMissing) as ctx:
            rt.load_store(self.path)
        self.assertIn("No store at", ctx.exception.message)
        self.assertIn("rotortally setup", ctx.exception.message)
        self.assertEqual(ctx.exception.exit_code, rt.EXIT_USAGE)

    def test_corrupt_store_raises_store_corrupt(self):
        self.path.write_text("{ this is not json", encoding="utf-8")
        with self.assertRaises(rt.StoreCorrupt) as ctx:
            rt.load_store(self.path)
        self.assertIn("is not readable JSON", ctx.exception.message)

    def test_store_missing_required_fields(self):
        self.path.write_text(json.dumps({"schema_version": 1}), encoding="utf-8")
        with self.assertRaises(rt.StoreCorrupt):
            rt.load_store(self.path)

    def test_failed_write_leaves_previous_file_intact(self):
        store = make_store()
        rt.save_store(self.path, store)
        before = self.path.read_text(encoding="utf-8")

        store["battery_log"].append({"entry_id": "bc_x", "type": rt.BATTERY_ENTRY_TYPE})
        with mock.patch.object(
            rt.os, "replace", side_effect=OSError(28, "No space left on device")
        ), self.assertRaises(rt.StoreWriteError) as ctx:
            rt.save_store(self.path, store)

        self.assertIn("Could not write store", ctx.exception.message)
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        json.loads(before)  # still valid JSON
        leftovers = [p.name for p in Path(self.tmp.name).iterdir() if p.name != "store.json"]
        self.assertEqual(leftovers, [], "temp file should be cleaned up after a failed write")

    def test_write_creates_parent_directory(self):
        nested = Path(self.tmp.name) / "nested" / "deeper" / "store.json"
        rt.save_store(nested, make_store())
        self.assertTrue(nested.exists())


class GateTests(unittest.TestCase):
    """Boundary rule: age <= max_preflight_age_hours is OPEN; older is CLOSED."""

    def store_with_run(self, finished_at: str, passed: bool = True) -> dict:
        store = make_store()
        store["preflight_runs"].append(
            {
                "run_id": "pf_boundary",
                "started_at": finished_at,
                "finished_at": finished_at,
                "items": [{"label": "Battery seated", "checked": passed}],
                "passed": passed,
            }
        )
        return store

    def test_no_runs_is_unverified(self):
        gate = rt.derive_gate(make_store())
        self.assertEqual(gate.state, "unverified")
        self.assertIsNone(gate.age_hours)
        self.assertIsNone(gate.last_passed_at)
        self.assertFalse(gate.is_writable)

    def test_zero_hours_old_is_open(self):
        now = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
        gate = rt.derive_gate(self.store_with_run(rt.iso(now)), now=now)
        self.assertEqual(gate.state, "open")
        self.assertAlmostEqual(gate.age_hours, 0.0)

    def test_one_hour_old_is_open_with_one_decimal_reason(self):
        now = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
        gate = rt.derive_gate(self.store_with_run(iso_hours_ago(1.0, now)), now=now)
        self.assertEqual(gate.state, "open")
        self.assertEqual(gate.reason, "last preflight 1.0h ago, limit 24.0h")

    def test_exactly_at_max_age_resolves_to_open(self):
        """The documented single boundary state: age == limit is still OPEN."""
        now = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
        gate = rt.derive_gate(self.store_with_run(iso_hours_ago(24.0, now)), now=now)
        self.assertEqual(gate.state, "open", "a run exactly at the limit counts as fresh")
        self.assertAlmostEqual(gate.age_hours, 24.0)

    def test_just_past_the_boundary_is_closed(self):
        now = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
        gate = rt.derive_gate(self.store_with_run(iso_hours_ago(24.0 + 1 / 3600, now)), now=now)
        self.assertEqual(gate.state, "closed")

    def test_twenty_five_hours_old_is_closed(self):
        now = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
        gate = rt.derive_gate(self.store_with_run(iso_hours_ago(25.0, now)), now=now)
        self.assertEqual(gate.state, "closed")
        self.assertEqual(gate.reason, "last preflight 25.0h ago, limit 24.0h")

    def test_failed_run_never_opens_the_gate(self):
        now = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
        store = self.store_with_run(rt.iso(now), passed=False)
        gate = rt.derive_gate(store, now=now)
        self.assertEqual(gate.state, "unverified")

    def test_newest_passed_run_wins(self):
        now = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
        store = self.store_with_run(iso_hours_ago(30.0, now))
        store["preflight_runs"].append(
            {
                "run_id": "pf_newer",
                "started_at": iso_hours_ago(0.5, now),
                "finished_at": iso_hours_ago(0.5, now),
                "items": [],
                "passed": True,
            }
        )
        gate = rt.derive_gate(store, now=now)
        self.assertEqual(gate.state, "open")
        self.assertEqual(gate.last_passed_run_id, "pf_newer")

    def test_custom_max_age_is_honoured(self):
        store = self.store_with_run(iso_hours_ago(3.0))
        store["max_preflight_age_hours"] = 2.0
        self.assertEqual(rt.derive_gate(store).state, "closed")
        store["max_preflight_age_hours"] = 4.0
        self.assertEqual(rt.derive_gate(store).state, "open")

    def test_require_open_gate_raises_gate_closed(self):
        store = make_store()
        with self.assertRaises(rt.GateClosedError) as ctx:
            rt.require_open_gate(store)
        self.assertEqual(ctx.exception.exit_code, rt.EXIT_GATE_CLOSED)
        self.assertIn("no passed preflight on record", ctx.exception.message)
        self.assertIn("rotortally preflight", ctx.exception.message)

    def test_open_gate_reports_until_stamp(self):
        now = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
        gate = rt.derive_gate(self.store_with_run(rt.iso(now)), now=now)
        self.assertEqual(gate.open_until, rt.iso(now + timedelta(hours=24)))


class ValidatorTests(unittest.TestCase):
    def test_minutes_accepts_bounds(self):
        self.assertEqual(rt.validate_minutes("0.5"), 0.5)
        self.assertEqual(rt.validate_minutes("600"), 600.0)

    def test_minutes_rejects_out_of_range(self):
        for raw in ("0", "-3", "600.1"):
            with self.assertRaises(rt.UsageError) as ctx:
                rt.validate_minutes(raw)
            self.assertIn("minutes must be greater than 0 and at most 600", ctx.exception.message)
            self.assertEqual(ctx.exception.exit_code, rt.EXIT_USAGE)

    def test_minutes_rejects_non_numeric(self):
        with self.assertRaises(rt.UsageError) as ctx:
            rt.validate_minutes("abc")
        self.assertIn("minutes", ctx.exception.message)
        self.assertIn("number", ctx.exception.message)

    def test_hours_bounds(self):
        self.assertEqual(rt.validate_prop_hours("0.1"), 0.1)
        self.assertEqual(rt.validate_prop_hours("24"), 24.0)
        for raw in ("0", "-1", "24.5", "abc"):
            with self.assertRaises(rt.UsageError):
                rt.validate_prop_hours(raw)

    def test_discharge_optional_and_bounded(self):
        self.assertIsNone(rt.validate_discharge(None))
        self.assertIsNone(rt.validate_discharge(""))
        self.assertEqual(rt.validate_discharge("0"), 0.0)
        self.assertEqual(rt.validate_discharge("100"), 100.0)
        for raw in ("-1", "101", "lots"):
            with self.assertRaises(rt.UsageError):
                rt.validate_discharge(raw)

    def test_ids_must_not_be_empty(self):
        with self.assertRaises(rt.UsageError) as ctx:
            rt.validate_battery_id("   ")
        self.assertIn("battery id", ctx.exception.message)
        with self.assertRaises(rt.UsageError) as ctx:
            rt.validate_prop_set_id(None)
        self.assertIn("prop set id", ctx.exception.message)
        self.assertEqual(rt.validate_battery_id(" B2 "), "B2")

    def test_flights_and_limit(self):
        self.assertIsNone(rt.validate_flights(None))
        self.assertEqual(rt.validate_flights("3"), 3)
        with self.assertRaises(rt.UsageError):
            rt.validate_flights("-1")
        self.assertEqual(rt.validate_limit(None), rt.DEFAULT_LOG_LIMIT)
        self.assertEqual(rt.validate_limit("5"), 5)
        with self.assertRaises(rt.UsageError):
            rt.validate_limit("0")


class AggregationAndRenderTests(unittest.TestCase):
    def store_with_logs(self) -> dict:
        store = make_store()
        store["battery_log"] = [
            {
                "entry_id": "bc_1",
                "type": rt.BATTERY_ENTRY_TYPE,
                "battery_id": "B1",
                "minutes": 12.5,
                "discharge_pct": 40.0,
                "notes": "",
                "logged_at": "2026-05-01T10:00:00Z",
                "preflight_run_id": "pf_1",
            },
            {
                "entry_id": "bc_2",
                "type": rt.BATTERY_ENTRY_TYPE,
                "battery_id": "B1",
                "minutes": 12.5,
                "discharge_pct": None,
                "notes": "",
                "logged_at": "2026-05-01T11:00:00Z",
                "preflight_run_id": "pf_1",
            },
            {
                "entry_id": "bc_3",
                "type": rt.BATTERY_ENTRY_TYPE,
                "battery_id": "NIGHT-FALCON",
                "minutes": 37.5,
                "discharge_pct": 55.0,
                "notes": "long survey",
                "logged_at": "2026-05-01T12:00:00Z",
                "preflight_run_id": "pf_1",
            },
        ]
        store["prop_log"] = [
            {
                "entry_id": "ph_1",
                "type": rt.PROP_ENTRY_TYPE,
                "prop_set_id": "P1",
                "hours": 0.8,
                "flights": 2,
                "notes": "",
                "logged_at": "2026-05-01T10:00:00Z",
                "preflight_run_id": "pf_1",
            },
            {
                "entry_id": "ph_2",
                "type": rt.PROP_ENTRY_TYPE,
                "prop_set_id": "P1",
                "hours": 25.0,
                "flights": 4,
                "notes": "replaced after service",
                "logged_at": "2026-05-01T11:00:00Z",
                "preflight_run_id": "pf_1",
            },
        ]
        return store

    def test_battery_totals(self):
        rows = {row["battery_id"]: row for row in rt.battery_totals(self.store_with_logs())}
        self.assertEqual(rows["B1"]["cycles"], 2)
        self.assertAlmostEqual(rows["B1"]["minutes"], 25.0)
        self.assertEqual(rows["NIGHT-FALCON"]["cycles"], 1)

    def test_prop_totals_and_service_due(self):
        rows = {row["prop_set_id"]: row for row in rt.prop_totals(self.store_with_logs())}
        self.assertAlmostEqual(rows["P1"]["hours"], 25.8)
        self.assertAlmostEqual(rows["P1"]["interval_hours"], 25.0)
        self.assertLess(rows["P1"]["remaining_hours"], 0)
        self.assertTrue(rows["P1"]["service_due"])
        self.assertEqual(rows["P1"]["flights"], 6)

    def test_summary_row_is_exact_for_a_single_battery(self):
        lines = rt.render_battery_summary([{"battery_id": "B1", "cycles": 2, "minutes": 25.0}])
        self.assertEqual(lines[0], "BATTERY  CYCLES  MINUTES")
        self.assertEqual(lines[1], "B1  2 cycles  25.0 min")

    def test_summary_columns_align_for_different_id_lengths(self):
        rows = rt.battery_totals(self.store_with_logs())
        lines = rt.render_battery_summary(rows)
        self.assertIn("BATTERY", lines[0])
        self.assertIn("NIGHT-FALCON", lines[1] + lines[2])
        rows_with_short_id = [line for line in lines[1:] if line.startswith("B1 ")]
        self.assertEqual(len(rows_with_short_id), 1)
        # the trailing ' min' suffix ends at the same column for every row
        self.assertEqual(len({line.index(" min") for line in lines[1:]}), 1)

    def test_prop_summary_row_is_exact(self):
        lines = rt.render_prop_summary(
            [
                {
                    "prop_set_id": "P1",
                    "hours": 1.6,
                    "interval_hours": 25.0,
                    "remaining_hours": 23.4,
                    "service_due": False,
                }
            ]
        )
        self.assertEqual(lines[0], "PROP SET  HOURS  OF  REMAINING")
        self.assertEqual(lines[1], "P1  1.6h of 25.0h  23.4h remaining")

    def test_service_due_marker_is_text_not_colour(self):
        lines = rt.render_prop_summary(
            [
                {
                    "prop_set_id": "P1",
                    "hours": 26.0,
                    "interval_hours": 25.0,
                    "remaining_hours": -1.0,
                    "service_due": True,
                }
            ]
        )
        self.assertIn("SERVICE DUE", lines[1])

    def test_gate_line_states(self):
        style = rt.Style(False)
        open_gate = rt.GateState(
            "open",
            "pf_1",
            "2026-05-01T10:00:00Z",
            1.0,
            24.0,
            "last preflight 1.0h ago, limit 24.0h",
            "2026-05-02T10:00:00Z",
        )
        self.assertEqual(
            rt.gate_line(style, open_gate), "Gate: OPEN (last preflight 1.0h ago, limit 24.0h)"
        )
        closed = rt.GateState(
            "closed",
            "pf_1",
            "2026-05-01T10:00:00Z",
            25.0,
            24.0,
            "last preflight 25.0h ago, limit 24.0h",
            "2026-05-02T10:00:00Z",
        )
        self.assertEqual(
            rt.gate_line(style, closed), "Gate: CLOSED (last preflight 25.0h ago, limit 24.0h)"
        )
        unverified = rt.GateState(
            "unverified", None, None, None, 24.0, "no passed preflight on record", None
        )
        self.assertEqual(
            rt.gate_line(style, unverified), "Gate: UNVERIFIED - run 'rotortally preflight'"
        )

    def test_style_disables_colour_for_pipes(self):
        self.assertEqual(rt.Style(False).accent("OPEN"), "OPEN")
        self.assertIn("\x1b[", rt.Style(True).accent("OPEN"))


class TimeHelperTests(unittest.TestCase):
    def test_iso_is_utc_zulu(self):
        moment = datetime(2026, 5, 1, 12, 30, 15, 999999, tzinfo=timezone.utc)
        self.assertEqual(rt.iso(moment), "2026-05-01T12:30:15Z")

    def test_parse_iso_round_trip(self):
        moment = datetime(2026, 5, 1, 12, 30, 15, tzinfo=timezone.utc)
        self.assertEqual(rt.parse_iso(rt.iso(moment)), moment)

    def test_parse_iso_assumes_utc_when_naive(self):
        self.assertEqual(
            rt.parse_iso("2026-05-01T12:30:15"),
            datetime(2026, 5, 1, 12, 30, 15, tzinfo=timezone.utc),
        )


if __name__ == "__main__":
    unittest.main()
