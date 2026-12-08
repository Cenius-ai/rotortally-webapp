#!/usr/bin/env bash
# RotorTally end-to-end demo. Non-interactive, offline, safe to re-run.
#
# It builds a throwaway store in a temp directory (passphrase: cenius), walks the
# whole loop - preflight -> gate -> battery cycles -> prop hours -> status - then
# ages the preflight to show the gate refusing writes, and re-opens it.
set -uo pipefail
cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3}"
DEMO_PASS="cenius"
WORKDIR="$(mktemp -d)"
STORE="$WORKDIR/demo-store.json"
cleanup() { rm -rf "$WORKDIR"; }
trap cleanup EXIT

# rt [args...] -> runs one command with the demo passphrase piped on stdin
rt() { printf '%s\n' "$DEMO_PASS" | "$PYTHON" rotortally.py --store "$STORE" "$@"; }

say() {
  printf '\n'
  printf '══════════════════════════════════════════════════════════════════════\n'
  printf '  %s\n' "$1"
  printf '══════════════════════════════════════════════════════════════════════\n'
}

printf 'RotorTally demo - drone battery cycles, prop hours and the preflight gate\n'
printf 'store: %s (temporary, removed when the demo ends)\n' "$STORE"
printf 'passphrase: %s\n' "$DEMO_PASS"

say "1. rotortally setup  - create the store and its defaults"
printf '%s\n%s\n' "$DEMO_PASS" "$DEMO_PASS" | "$PYTHON" rotortally.py --store "$STORE" setup

say "2. rotortally unlock  - verify the passphrase (no session is written)"
rt unlock

say "3. rotortally preflight  - walk the checklist; every answer is y"
rt preflight --check-all

say "4. rotortally battery add  - log cycles (the gate is open, so writes land)"
rt battery add --battery B1 --minutes 12.5 --discharge 41 --notes "hover practice in the park"
rt battery add --battery B1 --minutes 18.0 --discharge 62 --notes "waypoint run, light wind"
rt battery add --battery B2 --minutes 21.5 --discharge 55 --notes "roof survey, 3 passes"
rt battery add --battery B2-NIGHT --minutes 9.0 --notes "camera test before dusk"

say "5. rotortally prop add  - accrue hours against each prop set"
rt prop add --set P1 --hours 0.8 --flights 2 --notes "stock props, no damage"
rt prop add --set P2 --hours 24 --flights 30 --notes "long-lived set, watch for tip wear"
rt prop add --set P2 --hours 2.5 --flights 8 --notes "two more sorties before the interval"
printf '\n(set P2 is now past its 25.0h interval - the log marks it SERVICE DUE)\n'

say "6. rotortally status  - gate state plus every total in one view"
rt status

say "7. rotortally battery log  - aligned totals, then the newest-first history"
rt battery log --limit 4

say "8. rotortally prop log  - hours against the 25.0h service interval"
rt prop log

say "9. rotortally status --json  - the same facts for scripts"
rt status --json

say "10. the gate closes: age the last passed preflight past the 24h limit"
"$PYTHON" - "$STORE" <<'PY'
import datetime, json, sys
path = sys.argv[1]
store = json.load(open(path, encoding="utf-8"))
old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=25)).replace(
    microsecond=0).isoformat().replace("+00:00", "Z")
newest = max(store["preflight_runs"], key=lambda run: run["finished_at"])
newest["finished_at"] = old
newest["started_at"] = old
json.dump(store, open(path, "w", encoding="utf-8"), indent=2)
print("rewrote the newest passed run's finished_at to %s" % old)
PY
rt status | head -3
printf '\n%s\n' "attempting a battery log entry against the closed gate:"
rt battery add --battery B1 --minutes 10
printf 'exit code: %s (4 = gate closed, nothing written)\n' "$?"
rt prop add --set P1 --hours 1.0
printf 'exit code: %s (4 = gate closed, nothing written)\n' "$?"

say "11. rotortally preflight again  - one fresh run re-opens the gate"
rt preflight --check-all
rt battery add --battery B1 --minutes 14.0 --discharge 48 --notes "post-check flight"
rt status | head -1

say "12. the gate is real: three wrong passphrases abort with exit 3"
printf 'wrong-passphrase\nwrong-passphrase\nwrong-passphrase\n' \
  | "$PYTHON" rotortally.py --store "$STORE" status
printf 'exit code: %s (3 = passphrase rejected, nothing printed)\n' "$?"
printf '\nNo session or token file was created next to the store:\n'
ls -1 "$WORKDIR"

say "done - that is the whole loop"
printf 'Your own store: %s rotortally.py setup   (default ~/.rotortally/store.json)\n' "$PYTHON"
