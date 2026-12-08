# INSTALL

RotorTally is one Python file. Install takes about ten seconds and creates no services,
no database and no background process.

## 1. Prerequisites (installed by the OS, not by this project)

| Requirement | Why | Check |
| --- | --- | --- |
| Python **3.9 or newer** | the interpreter the tool runs on | `python3 --version` |
| `pip` for that interpreter | installs the console script | `python3 -m pip --version` |

Nothing else is needed: no compiler, no `libsqlite3`, no database server, no Node, no
network at runtime. RotorTally imports only the Python standard library
(`argparse`, `json`, `hashlib`, `secrets`, `getpass`, `tempfile`, `datetime`).

**Package manager: pip only.** There is no `package-lock.json`, no `Gemfile`, no Cargo
workspace — `requirements.txt` declares the (empty) runtime dependency set and
`pyproject.toml` declares the `rotortally` console script.

## 2. Install the project (one command, exits when done)

```bash
bash install.sh
```

It performs, in order:

1. a Python version check (>= 3.9),
2. `pip install --upgrade pip setuptools wheel` (skipped with a warning when offline),
3. `pip install -r requirements.txt` — nothing to fetch, stdlib only,
4. `pip install -e . --no-deps --no-build-isolation` — puts `rotortally` on your `PATH`,
5. `python3 -c "import rotortally"` — an import self-check so a broken environment fails
   loudly here rather than at first use.

It never uses `sudo`, never installs a system package, never prompts and never starts a
server. Re-running it is safe.

Prefer zero installation? Skip this step entirely and call the file directly:
`python3 rotortally.py --help`.

## 3. Seed demo data (optional, its own step)

```bash
python3 examples/seed_demo_store.py     # writes ./demo-store.json, passphrase: cenius
```

This is a *demo* store for evaluation. For your own logbook, do step 4 instead, which asks
for your passphrase and starts empty.

## 4. Run it

There is no server to start. A CLI command *is* the run:

```bash
python3 rotortally.py --help                     # complete reference
python3 rotortally.py setup                      # create ~/.rotortally/store.json
python3 rotortally.py preflight --check-all      # open the gate for 24h
python3 rotortally.py battery add --battery B1 --minutes 12.5 --discharge 40
python3 rotortally.py prop add --set P1 --hours 0.8 --flights 2
python3 rotortally.py status
```

Or, once `install.sh` has run, drop the prefix:

```bash
rotortally setup
rotortally status
```

With the seeded demo store from step 3:

```bash
python3 rotortally.py --store demo-store.json status
python3 rotortally.py --store demo-store.json battery log
```

The passphrase prompt appears on every protected command; in a pipe, pass it on the first
line of stdin: `printf 'cenius\n' | python3 rotortally.py --store demo-store.json status`.

Non-interactive end-to-end demonstration of every feature:

```bash
bash demo.sh
```

## 5. Verify the install

```bash
python3 -m unittest discover tests      # 60 tests
python3 -m pytest -q                    # same suite via pytest, if installed
```

## Uninstall

```bash
python3 -m pip uninstall rotortally            # removes the console script
rm -f ~/.rotortally/store.json                 # removes your logbook (see below!)
rm -f demo-store.json
```

There is no passphrase recovery. If you lose the passphrase, delete the store file and run
`rotortally setup` again — the old logbook is unreadable to the tool by design.
