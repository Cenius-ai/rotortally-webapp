# RotorTally — complete Full-stack app command-line tool example app

Need a self-hosted command-line tool? **RotorTally** is the open-source answer: a Full-stack app project you can clone, run, and own. RotorTally is a clean, minimal single-file Python CLI for a solo drone operator to protect maintenance records with a local passphrase, run a fixed preflight checklist as a hard gate, and record battery cycles and pro…. Every RotorTally line of code is here — no stripped demo, no paywalled features. Apache-2.0-licensed; [remix RotorTally on cenius.ai](https://cenius.ai/marketplace/p/rotortally?ref=gh&utm_campaign=rotortally-webapp) for a bespoke custom version.


[![License: Apache 2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE) ![Stack](https://img.shields.io/badge/Stack-Full--stack%20app-3b82f6) [![Built with cenius.ai](https://img.shields.io/badge/Built%20with-cenius.ai-8b5cf6)](https://cenius.ai)

[![Open in cenius.ai](https://img.shields.io/badge/▶%20Open%20%26%20edit%20in-cenius.ai-8b5cf6?style=for-the-badge)](https://cenius.ai/marketplace/p/rotortally?ref=gh&utm_campaign=rotortally-webapp)

> **▶ [Open & edit in cenius.ai](https://cenius.ai/marketplace/p/rotortally?ref=gh&utm_campaign=rotortally-webapp)** — one click to an editable workspace: describe changes in plain English, get an instant preview, one-click deploy and host. Modifications made on the platform come with full rebrand & relicense rights.

_Local clone? See [Quick start](#quick-start) below. cenius.ai is the zero-setup path._

## Demo

![RotorTally demo — command-line tool built with Full-stack app](.github/media/hero.gif)

▶ **[Watch the full demo video](https://cenius.ai/marketplace/p/rotortally?ref=gh&utm_campaign=rotortally-webapp)** — the complete walkthrough, playing on the project's cenius.ai page · [MP4 file](.github/media/demo.mp4)

## Screenshots

<img src=".github/media/shot-1.png" width="32%" alt="RotorTally command-line tool screenshot 1"/> <img src=".github/media/shot-2.png" width="32%" alt="RotorTally command-line tool screenshot 2"/>

## Architecture

The repository contains 24 files of Full-stack app source, organised under `examples/`, `tests/`. `./install.sh` gets you from a fresh clone to a running instance with sample data in a single step. See [`INSTALL.md`](INSTALL.md) for complete setup instructions.

## Features

- Local operator access gate
- Preflight checklist hard gate
- Battery pack registry and cycle logging
- Prop set registry and hours accrual
- Status view and human-readable JSON store
- Input validation and safe writes

## Quick start

```bash
./install.sh   # installs dependencies + seeds demo data
```

See [`INSTALL.md`](INSTALL.md) for full setup and usage instructions.

## Usage guide

Every command below is shown with the output you actually get. Examples use the seeded demo
store so you can follow along:

```bash
python3 examples/seed_demo_store.py          # ./demo-store.json, passphrase: cenius
alias rt='python3 rotortally.py --store demo-store.json'
printf 'cenius\n' | rt status                # or just type the passphrase when prompted
```

---

### 1. `setup` — create the store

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

### 2. `unlock` — prove the passphrase, create nothing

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

_Full guide: [`USAGE.md`](USAGE.md)_

## FAQ

### Can I deploy RotorTally on my own infrastructure?

Pull the repo, run `./install.sh`, and you are up — the script installs packages and pre-seeds the database. [`INSTALL.md`](INSTALL.md) covers any platform-specific tweaks.

### Can I build a business on RotorTally?

It is. Apache-2.0 licensing means you can build a product on it, sell it, or use it inside a company with no fees. Details: [LICENSE](LICENSE).

### Is RotorTally editable without a developer?

Open it on [cenius.ai](https://cenius.ai/marketplace/p/rotortally?ref=gh&utm_campaign=rotortally-webapp) and describe the changes you want in plain English — the platform modifies the app and gives you a new, downloadable build.

### What technologies are in RotorTally's stack?

Full-stack app. The full source in this repository is exactly what the app runs. Highlights include status view and human-readable JSON store.

### How do I make RotorTally my own brand?

Yes. The MIT license lets you remove the original branding and ship under your own name. For a guided approach, [remix it on cenius.ai](https://cenius.ai/marketplace/p/rotortally?ref=gh&utm_campaign=rotortally-webapp): you get a fresh build with full rebrand and relicense rights.

## License & rebranding

Released under the [Apache License 2.0](LICENSE) (© 2026 Cenius AI) — free for personal and commercial use. The Cenius name/logo are trademarks (see NOTICE).

**Need a customized version?** [Remix this app on cenius.ai](https://cenius.ai/marketplace/p/rotortally?ref=gh&utm_campaign=rotortally-webapp) — modifications made on the platform come with **full rebrand & relicense rights** over your derivative.

## Built with cenius.ai

This entire application — code, design, seeded demo data — was generated on **[cenius.ai](https://cenius.ai)** from a plain-English description.

- 🚀 [Build your own app on cenius.ai](https://cenius.ai)
- 🎛️ [Remix RotorTally on the marketplace](https://cenius.ai/marketplace/p/rotortally?ref=gh&utm_campaign=rotortally-webapp) — open it in a workspace, prompt for changes, and ship your own version.

More open-source apps: [the Cenius-ai catalog](https://github.com/Cenius-ai) · [showcase index](https://github.com/Cenius-ai/showcase)
