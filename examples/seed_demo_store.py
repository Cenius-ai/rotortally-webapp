#!/usr/bin/env python3
"""Create a populated RotorTally demo store with the passphrase ``cenius``.

Run from the project root:

    python3 examples/seed_demo_store.py            # writes ./demo-store.json
    python3 rotortally.py --store demo-store.json status

Every timestamp is relative to *today*, so the preflight gate reads OPEN on a
fresh seed no matter when you run it.  Re-running the script rebuilds the same
store (check-before-write, never a duplicate row).
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import rotortally as rt

DEMO_PASSPHRASE = "cenius"
TARGET = Path(__file__).resolve().parent.parent / "demo-store.json"


def stamp(now: datetime, *, hours: float = 0.0, days: float = 0.0) -> str:
    return rt.iso(now - timedelta(hours=hours, days=days))


def build_store(now: datetime) -> dict:
    store = rt.new_store(DEMO_PASSPHRASE)
    checklist = list(store["default_checklist"])

    store["preflight_runs"] = []
    for run_id, days_ago, hours_ago, passed in [
        ("pf_7c1a90b2d4e0", 19.0, 0.0, True),
        ("pf_41be55c9a7f2", 12.0, 0.0, True),
        ("pf_a93d02ff18bc", 5.0, 0.0, False),
        ("pf_2f60d7b1c845", 0.0, 2.0, True),
    ]:
        items = [
            {"label": label, "checked": passed or index != 2}
            for index, label in enumerate(checklist)
        ]
        store["preflight_runs"].append(
            {
                "run_id": run_id,
                "started_at": stamp(now, days=days_ago, hours=hours_ago),
                "finished_at": stamp(now, days=days_ago, hours=hours_ago),
                "items": items,
                "passed": passed,
            }
        )

    cycles = [
        # (entry_id, battery, minutes, discharge, notes, days_ago, run_id)
        (
            "bc_11f4a6c39d0e",
            "B1",
            18.0,
            62.0,
            "waypoint run along the river",
            18.4,
            "pf_7c1a90b2d4e0",
        ),
        ("bc_5d27bb0841aa", "B2", 21.5, 55.0, "roof survey, three passes", 18.1, "pf_7c1a90b2d4e0"),
        ("bc_9c03e1a7b6f5", "B1", 24.5, 71.0, "windy, landed early", 11.3, "pf_41be55c9a7f2"),
        ("bc_2ab6d907ce31", "B3-MINI", 8.0, 38.0, "indoor test flight", 11.0, "pf_41be55c9a7f2"),
        ("bc_74e8c0fa3b62", "B2", 16.5, 47.0, "orbit shots at the quarry", 4.6, "pf_a93d02ff18bc"),
        ("bc_3f91c7d2ab48", "B1", 12.5, 41.0, "hover practice in the park", 1.2, "pf_2f60d7b1c845"),
        (
            "bc_d05b83c9e7a1",
            "B2-NIGHT",
            9.0,
            None,
            "camera test before dusk",
            0.4,
            "pf_2f60d7b1c845",
        ),
    ]
    store["battery_log"] = [
        {
            "entry_id": entry_id,
            "type": rt.BATTERY_ENTRY_TYPE,
            "battery_id": battery_id,
            "minutes": minutes,
            "discharge_pct": discharge,
            "notes": notes,
            "logged_at": stamp(now, days=days_ago),
            "preflight_run_id": run_id,
        }
        for entry_id, battery_id, minutes, discharge, notes, days_ago, run_id in cycles
    ]

    proppings = [
        # (entry_id, set, hours, flights, notes, days_ago, run_id)
        ("ph_6b12df890a4c", "P1", 0.8, 2.0, "stock props, no damage", 18.4, "pf_7c1a90b2d4e0"),
        (
            "ph_e47a1c05d9b3",
            "P2",
            24.0,
            30.0,
            "long-lived set, watch for tip wear",
            11.3,
            "pf_41be55c9a7f2",
        ),
        (
            "ph_0c85b39f612e",
            "P2",
            2.5,
            8.0,
            "two sorties before the interval",
            4.6,
            "pf_a93d02ff18bc",
        ),
        ("ph_91d3e7ba26c0", "P1", 1.2, 3.0, "replaced one nicked blade", 1.2, "pf_2f60d7b1c845"),
    ]
    store["prop_log"] = [
        {
            "entry_id": entry_id,
            "type": rt.PROP_ENTRY_TYPE,
            "prop_set_id": set_id,
            "hours": hours,
            "flights": int(flights),
            "notes": notes,
            "logged_at": stamp(now, days=days_ago),
            "preflight_run_id": run_id,
        }
        for entry_id, set_id, hours, flights, notes, days_ago, run_id in proppings
    ]
    return store


def main() -> int:
    now = rt.utc_now()
    store = build_store(now)
    if TARGET.exists():
        print(f"Replacing the existing demo store at {TARGET}")
    rt.save_store(TARGET, store)
    print(f"Demo store written at {TARGET}")
    print(f"  passphrase: {DEMO_PASSPHRASE}")
    print(
        f"  {len(store['battery_log'])} battery cycles, "
        f"{len(store['prop_log'])} prop-hour entries, "
        f"{len(store['preflight_runs'])} preflight runs"
    )
    print()
    print(f"Next: python3 rotortally.py --store {TARGET.name} status")
    return 0


if __name__ == "__main__":
    sys.exit(main())
