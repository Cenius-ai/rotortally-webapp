"""End-to-end smoke tests: drive the real CLI in a subprocess against a temp store.

These prove the whole loop (setup -> preflight -> battery/prop add -> status),
the preflight gate refusing writes, and the documented exit codes.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = PROJECT_ROOT / "rotortally.py"
PASSPHRASE = "hangar-door-42"


def run_cli(store: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    command = [sys.executable, str(SCRIPT), "--store", str(store), *args]
    return subprocess.run(
        command,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(PROJECT_ROOT),
        check=False,
    )


def age_newest_run(store_path: Path, hours: float) -> None:
    """Rewrite the newest preflight run's finished_at to `hours` in the past."""
    data = json.loads(store_path.read_text(encoding="utf-8"))
    stamp = (
        (datetime.now(timezone.utc) - timedelta(hours=hours))
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )
    newest = max(data["preflight_runs"], key=lambda item: item["finished_at"])
    newest["finished_at"] = stamp
    newest["started_at"] = stamp
    store_path.write_text(json.dumps(data, indent=2), encoding="utf-8")


class SmokeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.store = self.dir / "store.json"

    # -- helpers ---------------------------------------------------------
    def create_store(self, max_age: str = "24", interval: str = "25") -> None:
        result = run_cli(
            self.store,
            "setup",
            "--max-preflight-age-hours",
            max_age,
            "--prop-interval-hours",
            interval,
            stdin=f"{PASSPHRASE}\n{PASSPHRASE}\n",
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def pass_preflight(self) -> None:
        result = run_cli(self.store, "preflight", "--check-all", stdin=f"{PASSPHRASE}\n")
        self.assertEqual(result.returncode, 0, result.stderr)

    def open_store(self) -> dict:
        return json.loads(self.store.read_text(encoding="utf-8"))

    # -- the full loop ---------------------------------------------------
    def test_full_loop_from_empty_directory(self):
        self.create_store()
        unlock = run_cli(self.store, "unlock", stdin=f"{PASSPHRASE}\n")
        self.assertEqual(unlock.returncode, 0, unlock.stderr)
        self.assertIn("Passphrase verified", unlock.stdout)

        preflight = run_cli(self.store, "preflight", "--check-all", stdin=f"{PASSPHRASE}\n")
        self.assertEqual(preflight.returncode, 0, preflight.stderr)
        self.assertIn("6/6 confirmed", preflight.stdout)
        self.assertIn("Preflight passed - gate open until", preflight.stdout)

        battery = run_cli(
            self.store,
            "battery",
            "add",
            "--battery",
            "B1",
            "--minutes",
            "12.5",
            "--discharge",
            "40",
            stdin=f"{PASSPHRASE}\n",
        )
        self.assertEqual(battery.returncode, 0, battery.stderr)
        self.assertIn("Logged battery_cycle for B1: 12.5 min (cycle 1)", battery.stdout)

        prop = run_cli(
            self.store,
            "prop",
            "add",
            "--set",
            "P1",
            "--hours",
            "0.8",
            "--flights",
            "2",
            stdin=f"{PASSPHRASE}\n",
        )
        self.assertEqual(prop.returncode, 0, prop.stderr)
        self.assertIn("Logged prop_hours for P1: +0.8h", prop.stdout)

        status = run_cli(self.store, "status", stdin=f"{PASSPHRASE}\n")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn("Gate: OPEN", status.stdout)
        self.assertIn("B1  1 cycles  12.5 min", status.stdout)
        self.assertIn("P1  0.8h of 25.0h", status.stdout)

        data = self.open_store()
        self.assertEqual(len(data["battery_log"]), 1)
        self.assertEqual(data["battery_log"][0]["type"], "battery_cycle")
        self.assertTrue(data["battery_log"][0]["preflight_run_id"].startswith("pf_"))
        self.assertEqual(data["prop_log"][0]["type"], "prop_hours")
        self.assertTrue(data["prop_log"][0]["preflight_run_id"].startswith("pf_"))
        self.assertTrue(data["preflight_runs"][0]["passed"])
        self.assertTrue(all(item["checked"] for item in data["preflight_runs"][0]["items"]))

    def test_stale_preflight_closes_the_gate_and_refuses_writes(self):
        self.create_store()
        self.pass_preflight()
        logged = run_cli(
            self.store,
            "battery",
            "add",
            "--battery",
            "B1",
            "--minutes",
            "12.5",
            stdin=f"{PASSPHRASE}\n",
        )
        self.assertEqual(logged.returncode, 0, logged.stderr)
        age_newest_run(self.store, 25.0)

        refused = run_cli(
            self.store,
            "battery",
            "add",
            "--battery",
            "B1",
            "--minutes",
            "10",
            stdin=f"{PASSPHRASE}\n",
        )
        self.assertEqual(refused.returncode, 4)
        self.assertIn("Preflight gate closed", refused.stderr)
        self.assertIn("run 'rotortally preflight'", refused.stderr)
        self.assertEqual(len(self.open_store()["battery_log"]), 1)

        prop_refused = run_cli(
            self.store, "prop", "add", "--set", "P1", "--hours", "1.0", stdin=f"{PASSPHRASE}\n"
        )
        self.assertEqual(prop_refused.returncode, 4)
        self.assertEqual(len(self.open_store()["prop_log"]), 0)

        status = run_cli(self.store, "status", stdin=f"{PASSPHRASE}\n")
        self.assertEqual(status.returncode, 0, "status stays readable with the gate closed")
        self.assertIn("Gate: CLOSED (last preflight 25.0h ago, limit 24.0h)", status.stdout)

        # a fresh preflight reopens the gate with no flag to clear
        self.pass_preflight()
        reopened = run_cli(
            self.store,
            "battery",
            "add",
            "--battery",
            "B1",
            "--minutes",
            "10",
            stdin=f"{PASSPHRASE}\n",
        )
        self.assertEqual(reopened.returncode, 0, reopened.stderr)
        self.assertEqual(len(self.open_store()["battery_log"]), 2)

    def test_no_preflight_at_all_is_unverified(self):
        self.create_store()
        blocked = run_cli(
            self.store,
            "battery",
            "add",
            "--battery",
            "B1",
            "--minutes",
            "10",
            stdin=f"{PASSPHRASE}\n",
        )
        self.assertEqual(blocked.returncode, 4)
        self.assertIn("no passed preflight on record", blocked.stderr)
        status = run_cli(self.store, "status", stdin=f"{PASSPHRASE}\n")
        self.assertIn("Gate: UNVERIFIED - run 'rotortally preflight'", status.stdout)

    def test_failed_preflight_is_recorded_and_keeps_gate_closed(self):
        self.create_store()
        answers = f"{PASSPHRASE}\ny\nn\ny\ny\ny\ny\n"
        result = run_cli(self.store, "preflight", stdin=answers)
        self.assertEqual(result.returncode, 4)
        self.assertIn("Preflight NOT passed - gate remains closed", result.stderr)
        runs = self.open_store()["preflight_runs"]
        self.assertEqual(len(runs), 1)
        self.assertFalse(runs[0]["passed"])
        self.assertEqual(len(runs[0]["items"]), 6)

    def test_quit_mid_preflight_writes_no_run(self):
        self.create_store()
        result = run_cli(self.store, "preflight", stdin=f"{PASSPHRASE}\ny\nq\n")
        self.assertEqual(result.returncode, 2)
        self.assertIn("no run recorded", result.stderr)
        self.assertEqual(self.open_store()["preflight_runs"], [])

    # -- auth ------------------------------------------------------------
    def test_three_wrong_passphrases_exit_3_without_leaking_store(self):
        self.create_store()
        self.pass_preflight()
        result = run_cli(self.store, "status", stdin="nope\nnope\nnope\n")
        self.assertEqual(result.returncode, 3)
        self.assertIn("Wrong passphrase (0 attempts left)", result.stderr)
        self.assertNotIn("Gate:", result.stdout)
        self.assertNotIn("pf_", result.stdout)

    def test_unlock_persists_nothing(self):
        self.create_store()
        before = sorted(path.name for path in self.dir.iterdir())
        unlock = run_cli(self.store, "unlock", stdin=f"{PASSPHRASE}\n")
        self.assertEqual(unlock.returncode, 0)
        after = sorted(path.name for path in self.dir.iterdir())
        self.assertEqual(before, after, "unlock must not create a session or token file")

        # a following status still needs the passphrase: no remembering across runs
        silent = run_cli(self.store, "status", stdin="")
        self.assertEqual(silent.returncode, 3)
        self.assertIn("No passphrase provided", silent.stderr)

    def test_passphrase_plaintext_never_on_disk(self):
        self.create_store()
        self.assertNotIn(PASSPHRASE, self.store.read_text(encoding="utf-8"))

    def test_no_store_exit_2(self):
        result = run_cli(self.store, "status", stdin=f"{PASSPHRASE}\n")
        self.assertEqual(result.returncode, 2)
        self.assertIn("No store at", result.stderr)
        self.assertIn("rotortally setup", result.stderr)

    def test_setup_conflict_exit_5(self):
        self.create_store()
        again = run_cli(self.store, "setup", stdin=f"{PASSPHRASE}\n{PASSPHRASE}\n")
        self.assertEqual(again.returncode, 5)
        self.assertIn("Store already exists at", again.stderr)

    def test_setup_passphrase_mismatch_exit_2(self):
        result = run_cli(self.store, "setup", stdin="one\ntwo\n")
        self.assertEqual(result.returncode, 2)
        self.assertIn("Passphrases do not match", result.stderr)
        self.assertFalse(self.store.exists())

    # -- reads and validation -------------------------------------------
    def test_empty_logs_say_what_to_run(self):
        self.create_store()
        battery = run_cli(self.store, "battery", "log", stdin=f"{PASSPHRASE}\n")
        self.assertEqual(battery.returncode, 0)
        self.assertIn("BATTERY  CYCLES  MINUTES", battery.stdout)
        self.assertIn(
            "No battery cycles logged yet - run rotortally battery add --battery <id> --minutes <n>",
            battery.stdout,
        )
        prop = run_cli(self.store, "prop", "log", stdin=f"{PASSPHRASE}\n")
        self.assertEqual(prop.returncode, 0)
        self.assertIn("PROP SET  HOURS  OF  REMAINING", prop.stdout)
        self.assertIn(
            "No prop hours logged yet - run rotortally prop add --set <id> --hours <n>",
            prop.stdout,
        )

    def test_battery_log_totals_and_newest_first(self):
        self.create_store()
        self.pass_preflight()
        for minutes in ("12.5", "12.5"):
            logged = run_cli(
                self.store,
                "battery",
                "add",
                "--battery",
                "B1",
                "--minutes",
                minutes,
                stdin=f"{PASSPHRASE}\n",
            )
            self.assertEqual(logged.returncode, 0, logged.stderr)
        log = run_cli(self.store, "battery", "log", stdin=f"{PASSPHRASE}\n")
        self.assertIn("B1  2 cycles  25.0 min", log.stdout)
        rows = [line for line in log.stdout.splitlines() if line.startswith("20")]
        self.assertEqual(len(rows), 2)
        self.assertIn("CYCLE", log.stdout)
        # newest first, and the cycle number follows the append order even when
        # both entries landed in the same timestamp second
        cycle_numbers = [row.split("min")[1].split()[0] for row in rows]
        self.assertEqual(cycle_numbers, ["2", "1"])
        self.assertIn("MINUTES  CYCLE", log.stdout)

    def test_prop_log_remaining_hours(self):
        self.create_store()
        self.pass_preflight()
        for _ in range(2):
            run_cli(
                self.store, "prop", "add", "--set", "P1", "--hours", "0.8", stdin=f"{PASSPHRASE}\n"
            )
        log = run_cli(self.store, "prop", "log", stdin=f"{PASSPHRASE}\n")
        self.assertEqual(log.returncode, 0)
        self.assertIn("P1  1.6h of 25.0h  23.4h remaining", log.stdout)

    def test_service_due_marker_when_hours_exceed_interval(self):
        self.create_store()
        self.pass_preflight()
        for _ in range(2):
            run_cli(
                self.store, "prop", "add", "--set", "P1", "--hours", "24", stdin=f"{PASSPHRASE}\n"
            )
        log = run_cli(self.store, "prop", "log", stdin=f"{PASSPHRASE}\n")
        self.assertIn("SERVICE DUE", log.stdout)

    def test_json_outputs_are_single_documents(self):
        self.create_store()
        self.pass_preflight()
        run_cli(
            self.store,
            "battery",
            "add",
            "--battery",
            "B1",
            "--minutes",
            "12.5",
            stdin=f"{PASSPHRASE}\n",
        )
        run_cli(self.store, "prop", "add", "--set", "P1", "--hours", "0.8", stdin=f"{PASSPHRASE}\n")

        status = run_cli(self.store, "status", "--json", stdin=f"{PASSPHRASE}\n")
        document = json.loads(status.stdout)
        self.assertEqual(document["gate"]["state"], "open")
        self.assertEqual(document["batteries"][0]["battery_id"], "B1")
        self.assertEqual(document["batteries"][0]["cycles"], 1)
        self.assertAlmostEqual(document["batteries"][0]["minutes"], 12.5)
        self.assertEqual(document["props"][0]["prop_set_id"], "P1")
        self.assertAlmostEqual(document["props"][0]["interval_hours"], 25.0)
        self.assertAlmostEqual(document["props"][0]["remaining_hours"], 24.2, places=3)

        battery_json = run_cli(self.store, "battery", "log", "--json", stdin=f"{PASSPHRASE}\n")
        entries = json.loads(battery_json.stdout)
        self.assertIsInstance(entries, list)
        self.assertEqual(entries[0]["type"], "battery_cycle")

        prop_json = run_cli(self.store, "prop", "log", "--json", stdin=f"{PASSPHRASE}\n")
        prop_entries = json.loads(prop_json.stdout)
        self.assertEqual(prop_entries[0]["type"], "prop_hours")

    def test_validation_errors_name_the_field(self):
        self.create_store()
        self.pass_preflight()
        cases = [
            (
                ("battery", "add", "--battery", "B1", "--minutes", "-3"),
                "minutes must be greater than 0 and at most 600",
            ),
            (("battery", "add", "--battery", "B1", "--minutes", "abc"), "minutes must be a number"),
            (
                ("battery", "add", "--battery", "B1", "--minutes", "10", "--discharge", "150"),
                "discharge must be a percentage between 0 and 100",
            ),
            (
                ("prop", "add", "--set", "P1", "--hours", "30"),
                "hours must be greater than 0 and at most 24",
            ),
            (("prop", "add", "--set", "", "--hours", "1"), "prop set id must not be empty"),
            (("battery", "log", "--limit", "0"), "limit must be a whole number of 1 or more"),
        ]
        for args, expected in cases:
            with self.subTest(args=args):
                result = run_cli(self.store, *args, stdin=f"{PASSPHRASE}\n")
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(expected, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(self.open_store()["battery_log"], [])

    def test_corrupt_store_is_reported_not_traced(self):
        self.store.write_text("not json at all", encoding="utf-8")
        result = run_cli(self.store, "status", stdin=f"{PASSPHRASE}\n")
        self.assertEqual(result.returncode, 2)
        self.assertIn("is not readable JSON", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_unknown_command_exits_2(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "frobnicate"],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=str(PROJECT_ROOT),
            check=False,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid choice", result.stderr)

    def test_help_lists_every_command(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--help"],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=str(PROJECT_ROOT),
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        for command in ("setup", "unlock", "status", "preflight", "battery", "prop"):
            self.assertIn(command, result.stdout)
        self.assertIn("exit codes", result.stdout)

    def test_battery_add_help_states_ranges_and_passphrase(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "battery", "add", "--help"],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=str(PROJECT_ROOT),
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("0 < MIN <= 600", result.stdout)
        self.assertIn("passphrase is required on this invocation", result.stdout)


if __name__ == "__main__":
    unittest.main()
