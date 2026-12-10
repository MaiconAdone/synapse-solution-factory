"""Schedule commands for the data operations monitor. Printed only: the user creates the task."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any


def schedule_commands(root: Path, project: str, policy: dict[str, Any], frequency: str | None = None, at: str | None = None,
                      python: str | None = None) -> dict[str, str]:
    defaults = policy["schedule_defaults"]
    frequency = (frequency or defaults["frequency"]).upper()
    if frequency not in {"DAILY", "HOURLY", "WEEKLY"}:
        raise ValueError("frequency must be DAILY, HOURLY or WEEKLY")
    at = at or defaults["time"]
    hour, minute = at.split(":")
    if not (0 <= int(hour) < 24 and 0 <= int(minute) < 60):
        raise ValueError("time must be HH:MM")
    interpreter = python or sys.executable
    script = root / "scripts" / "synapse_ops.py"
    task = f"{defaults['task_prefix']} - {project}"
    action = f'\\"{interpreter}\\" \\"{script}\\" run --trigger scheduled'
    windows = f'schtasks /Create /TN "{task}" /TR "{action}" /SC {frequency}' + (f" /ST {at}" if frequency != "HOURLY" else "") + " /F"
    cron_time = {"DAILY": f"{int(minute)} {int(hour)} * * *", "HOURLY": f"{int(minute)} * * * *", "WEEKLY": f"{int(minute)} {int(hour)} * * 1"}[frequency]
    cron = f'{cron_time} cd "{root.as_posix()}" && "{interpreter}" scripts/synapse_ops.py run --trigger scheduled'
    return {"task_name": task, "windows": windows, "cron": cron, "remove_windows": f'schtasks /Delete /TN "{task}" /F',
            "note": "Run the command yourself to create the task; Synapse never creates scheduled tasks on its own."}
