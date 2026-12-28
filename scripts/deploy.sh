#!/bin/sh
# SPDX-FileCopyrightText: 2026 Greg Pfountz
# SPDX-License-Identifier: GPL-3.0-only
# Update the checkout, then launch the typed Python deployment helper from any
# working directory.
set -eu

SCRIPT_DIRECTORY=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PROJECT_DIRECTORY=$(dirname -- "$SCRIPT_DIRECTORY")

# Arguments such as --help never deploy, and the helper rejects root, so neither pulls.
if [ "$#" -eq 0 ] && [ "$(id -u)" -ne 0 ]; then
    echo "Updating the checkout with git pull."
    if ! git -C "$PROJECT_DIRECTORY" pull --ff-only; then
        echo "Deployment stopped: git pull failed; nothing was deployed." >&2
        exit 1
    fi
fi

if [ -x "$PROJECT_DIRECTORY/.venv/bin/python" ]; then
    PYTHON_EXECUTABLE="$PROJECT_DIRECTORY/.venv/bin/python"
else
    PYTHON_EXECUTABLE=python3
fi

exec "$PYTHON_EXECUTABLE" "$SCRIPT_DIRECTORY/deploy.py" "$@"
