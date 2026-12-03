#!/usr/bin/env bash
set -euo pipefail

PKG="pydatalake[local]"

if [ -n "${VIRTUAL_ENV:-}" ]; then
    echo "Virtual environment detected: $VIRTUAL_ENV"
    pip install "$PKG"
else
    echo "No virtual environment detected — installing via pipx"
    pipx install "$PKG"
fi

echo ""
echo "Verifying installation..."
pydatalake version

