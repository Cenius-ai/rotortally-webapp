# USAGE

Every command below is shown with the output you actually get. Examples use the seeded demo
store so you can follow along:

```bash
python3 examples/seed_demo_store.py          # ./demo-store.json, passphrase: cenius
alias rt='python3 rotortally.py --store demo-store.json'
printf 'cenius\n' | rt status                # or just type the passphrase when prompted
```

---

## 1. `setup` — create the store

Prompts twice (hidden on a terminal), writes defaults and the six-item checklist.

```
$ rt setup
New passphrase:
Repeat passphrase:
Store created at /home/dana/.rotortally/store.json
  max preflight age : 24.0h
  prop interval     : 25.0h
  checklist items   : 6
  schema version    : 1
```

Flags: `--max-preflight-age-hours 24` and `--prop-interval-hours 25` (both accept floats,
must be > 0). A store already at the path is refused with exit `5`. Mismatched passphrases
exit `2` and create nothing.

In a pipe, supply the passphrase twice, one line each:
`printf 'pw\npw\n' | python3 rotortally.py setup`.

## 2. `unlock` — prove the passphrase, create nothing

```
$ rt unlock
Passphrase verified
No session was created - every protected command re-verifies the passphrase.
```

Three wrong attempts in one invocation:

```
$ printf 'nope\nnope\nnope\n' | rt unlock
Wrong passphrase (2 attempts left)
Wrong passphrase (1 attempts left)
error: Wrong passphrase (0 attempts left)
hint: There is no passphrase recovery: delete the store and re-run 'rotortally setup'
$ echo $?
3
```

`unlock` writes no file. The next command prompts again — that is the design: an on-disk
unlock token would be an unencrypted secret in your home directory.

## 3. `preflight` — walk the checklist, open the gate

Interactive (`y` / `n` / `q` per item):

```
$ rt preflight
Preflight checklist (6 items)
[1/6] Airframe and props inspected for cracks, nicks and loose hardware [y/n/q]: y
  [1/6] Airframe and props inspected for cracks, nicks and loose hardware  yes
[2/6] Battery seated, latched and above 30% charge [y/n/q]: y
  [2/6] Battery seated, latched and above 30% charge  yes
...
6/6 confirmed, 0 failed
Run pf_51e04d7eccf6 recorded at 2026-05-01T12:30:15Z
Preflight passed - gate open until 2026-05-02T12:30:15Z
```

Scripted (`--check-all`):

```
$ rt preflight --check-all
Preflight checklist (6 items)
  [1/6] Airframe and props inspected for cracks, nicks and loose hardware  yes
  ...
6/6 confirmed, 0 failed
Run pf_2f60d7b1c845 recorded at 2026-05-01T12:30:15Z
Preflight passed - gate open until 2026-05-02T12:30:15Z
```

Answer `n` to one item and the run is still recorded, but as a failure:

```
Preflight NOT passed - gate remains closed
$ echo $?
4
```

Press `q` (or Ctrl-C, or close stdin) mid-run and **nothing** is written:

```
error: Preflight aborted - no run recorded
hint: Nothing was written to preflight_runs
$ echo $?
2
```

## 4. `battery add` — one flight, one cycle

```
$ rt battery add --battery B1 --minutes 12.5 --discharge 40 --notes "hover practice"
Logged battery_cycle for B1: 12.5 min (cycle 4)
  discharge 41%  gate run pf_2f60d7b1c845
```

The entry stores `type: "battery_cycle"`, UTC `logged_at`, and the `preflight_run_id` of the
run that opened the gate. Validation is field-specific, exit `2`, and nothing is written:

```
$ rt battery add --battery B1 --minutes -3
error: minutes must be greater than 0 and at most 600
$ rt battery add --battery B1 --minutes abc
error: minutes must be a number (got 'abc')
$ rt battery add --battery B1 --minutes 10 --discharge 150
error: discharge must be a percentage between 0 and 100
```

Omit `--battery`/`--minutes` on a terminal and it prompts once for each.

## 5. `prop add` — accrue hours on a set

```
$ rt prop add --set P1 --hours 0.8 --flights 2
Logged prop_hours for P1: +0.8h (2.0h total, 23.0h remaining)
```

Past the interval the confirmation says so:

```
$ rt prop add --set P2 --hours 2.5 --flights 8
Logged prop_hours for P2: +2.5h (26.5h total, -1.5h remaining)  SERVICE DUE
```

## 6. `battery log` — totals then history

```
$ rt battery log --limit 4
BATTERY   CYCLES  MINUTES
B1        3 cycles  55.0 min
B2        2 cycles  38.0 min
B2-NIGHT  1 cycles   9.0 min
B3-MINI   1 cycles   8.0 min

Cycles (newest first, 4 of 7 shown)
LOGGED_AT             BATTERY    MINUTES  CYCLE  DETAIL
2026-04-30T18:10:00Z  B2-NIGHT   9.0 min      1  discharge n/a  notes: camera test before dusk
2026-04-30T11:20:00Z  B1        12.5 min      3  discharge 41%  notes: hover practice in the park
2026-04-26T21:30:00Z  B2        16.5 min      2  discharge 47%  notes: orbit shots at the quarry
2026-04-21T08:45:00Z  B3-MINI    8.0 min      1  discharge 38%  notes: indoor test flight
```

The `CYCLE` column counts that battery's cycles in the order they were logged. `--battery ID`
narrows both the totals and the history; `--json` prints the raw entries instead:

```
$ rt battery log --json | head -12
[
  {
    "battery_id": "B2-NIGHT",
    "discharge_pct": null,
    "entry_id": "bc_d05b83c9e7a1",
    "logged_at": "2026-04-30T18:10:00Z",
    "minutes": 9.0,
    "notes": "camera test before dusk",
    "preflight_run_id": "pf_2f60d7b1c845",
    "type": "battery_cycle"
  },
```

Empty store:

```
$ rt battery log
BATTERY  CYCLES  MINUTES

No battery cycles logged yet - run rotortally battery add --battery <id> --minutes <n>
```

## 7. `prop log` — hours against the service interval

```
$ rt prop log
PROP SET  HOURS  OF  REMAINING
P1   2.0h of 25.0h  23.0h remaining
P2  26.5h of 25.0h  -1.5h remaining  SERVICE DUE

Hour entries (newest first, 4 of 4 shown)
LOGGED_AT             PROP SET  HOURS  FLIGHTS  NOTES
2026-04-26T21:30:00Z  P2         2.50h        8  two sorties before the interval
2026-04-21T08:45:00Z  P2        24.00h       30  long-lived set, watch for tip wear
2026-04-19T09:15:00Z  P1         0.80h        2  stock props, no damage
2026-04-30T11:20:00Z  P1         1.20h        3  replaced one nicked blade
```

(`--json` prints the raw entries; `--set ID` filters.)

## 8. `status` — the one view

```
$ rt status
Gate: OPEN (last preflight 2.0h ago, limit 24.0h)
──────────────────────────────────────────────────────────────

Batteries
BATTERY   CYCLES  MINUTES
B1        3 cycles  55.0 min
B2        2 cycles  38.0 min
B3-MINI   1 cycles   8.0 min

Prop sets
PROP SET  HOURS  OF  REMAINING
P1   2.0h of 25.0h  23.0h remaining
P2  26.5h of 25.0h  -1.5h remaining  SERVICE DUE

Writes accepted until 2026-05-02T12:30:15Z
preflight runs on record: 4
```

With no preflight on record:

```
Gate: UNVERIFIED - run 'rotortally preflight'
```

With a stale one:

```
Gate: CLOSED (last preflight 25.0h ago, limit 24.0h)
```

`status` exits `0` in all three cases — the gate state is data, not an error. `--json`:

```json
{
  "gate": {
    "state": "open",
    "last_passed_run_id": "pf_2f60d7b1c845",
    "last_passed_at": "2026-05-01T10:30:15Z",
    "age_hours": 2.0,
    "max_age_hours": 24.0,
    "open_until": "2026-05-02T10:30:15Z",
    "reason": "last preflight 2.0h ago, limit 24.0h"
  },
  "batteries": [{ "battery_id": "B1", "cycles": 3, "minutes": 55.0 }],
  "props": [
    {
      "prop_set_id": "P1",
      "hours": 2.0,
      "flights": 5,
      "interval_hours": 25.0,
      "remaining_hours": 23.0,
      "service_due": false
    }
  ]
}
```

## 9. The gate, in practice

```
$ rt battery add --battery B1 --minutes 10
error: Preflight gate closed (last preflight 25.0h ago, limit 24.0h) - run 'rotortally preflight'
hint: Reads always work: run 'status', 'battery log' or 'prop log' to inspect the store
$ echo $?
4
```

Reads are never blocked, so you can always inspect a locked store. One fresh
`rotortally preflight` re-opens the gate with no flag to clear — the state is derived from
`preflight_runs` on every run, never cached. A run recorded with `passed: false` never opens
it.

The gate boundary is inclusive: a run exactly `max_preflight_age_hours` old is still **OPEN**;
it closes once the age is greater than the limit.

## 10. Scripting recipes

```bash
# Fail the script if the gate is closed
printf '%s\n' "$PASSPHRASE" | rotortally status --json | jq -e '.gate.state == "open"' >/dev/null

# Total minutes per battery as CSV
printf '%s\n' "$PASSPHRASE" | rotortally status --json \
  | jq -r '.batteries[] | [.battery_id, .cycles, .minutes] | @csv'

# Which prop sets are due for service?
printf '%s\n' "$PASSPHRASE" | rotortally status --json | jq -r '.props[] | select(.service_due) | .prop_set_id'
```

Every command accepts `--store PATH`, so one machine can hold several logbooks
(`--store ~/drones/heavy-lift.json`).
