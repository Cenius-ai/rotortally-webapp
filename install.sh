#!/usr/bin/env bash
# RotorTally install: project-level dependencies only, then exit.
#
# Runs as an unprivileged user. It never uses sudo/apt/brew, never starts a
# server and never prompts. Re-running it is safe (idempotent).
set -euo pipefail
cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3}"

if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "error: $PYTHON not found. RotorTally needs Python 3.9 or newer (see INSTALL.md)." >&2
  exit 1
fi

"$PYTHON" - <<'PY'
import sys
if sys.version_info < (3, 9):
    sys.exit("error: RotorTally needs Python 3.9 or newer; found %s" % sys.version.split()[0])
print("python:", sys.version.split()[0])
PY

# 1. Refresh packaging tooling so the editable install below works on old pip.
#    Purely cosmetic when offline: RotorTally itself has no dependencies.
"$PYTHON" -m pip install --upgrade pip setuptools wheel --quiet \
  || echo "warning: could not refresh pip/setuptools/wheel (offline?) - continuing" >&2

# 2. Project dependencies (declared, pinned). Nothing to fetch today: stdlib only.
"$PYTHON" -m pip install -r requirements.txt

# 3. Install the `rotortally` console script (editable, no build isolation).
if ! "$PYTHON" -m pip install -e . --no-deps --no-build-isolation --quiet; then
  echo "warning: could not install the 'rotortally' console script;" >&2
  echo "         run the tool directly as: $PYTHON rotortally.py" >&2
fi

# 4. Import self-check: an incomplete requirements file fails here, not at first use.
"$PYTHON" -c "import rotortally; print('rotortally', rotortally.VERSION, 'imports cleanly')"

echo
echo "Setup complete - nothing is running and no store was created."
echo "  Try it   : $PYTHON rotortally.py --help"
echo "  Full demo: bash demo.sh"
echo "  Your own : $PYTHON rotortally.py setup      (creates ~/.rotortally/store.json)"
