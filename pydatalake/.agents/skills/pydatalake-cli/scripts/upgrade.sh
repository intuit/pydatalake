#!/usr/bin/env bash
set -euo pipefail

PKG="pydatalake"

if [ -n "${VIRTUAL_ENV:-}" ]; then
    echo "Library install detected (virtualenv active) — skipping auto-upgrade."
    echo "Upgrade manually: pip install -U $PKG"
    exit 0
fi

echo "Upgrading pydatalake via pipx..."
pipx upgrade "$PKG"
echo ""
pydatalake version
echo ""
echo "Syncing agent skills..."
pydatalake install-skills

