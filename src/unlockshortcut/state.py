# SPDX-FileCopyrightText: 2026 Greg Pfountz
# SPDX-License-Identifier: GPL-3.0-only
# See LICENSE for license terms and the warranty disclaimer.
"""Share one JSON state file between the Shortcut runner and the backup scheduler."""

from __future__ import annotations

import json
import logging
from pathlib import Path


class StateStore:
    """Reads and updates a JSON object file without disturbing unrelated entries."""

    def __init__(self, path: Path) -> None:
        """Create a store for the state file at ``path``, which need not exist yet."""
        self._path: Path = path

    def read(self) -> dict[str, object]:
        """Return the saved state, or an empty state when recovery is needed."""
        try:
            state_value: object = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            logging.exception("Unable to read state file; starting from an empty state")
            return {}
        if not isinstance(state_value, dict):
            logging.error("State file is not an object; starting from an empty state")
            return {}
        return {key: value for key, value in state_value.items() if isinstance(key, str)}

    def update(self, changes: dict[str, object | None]) -> None:
        """Atomically save the changed entries, removing those set to ``None``."""
        merged: dict[str, object | None] = {**self.read(), **changes}
        state: dict[str, object] = {
            key: value for key, value in merged.items() if value is not None
        }
        self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary_path: Path = self._path.with_suffix(".tmp")
        temporary_path.write_text(json.dumps(state) + "\n", encoding="utf-8")
        temporary_path.replace(self._path)
