from __future__ import annotations

import os
from pathlib import Path

import pytest

from ch_play.runner import ComponentExecutionError, terminate_recorded_process
from ch_play.state import process_start_ticks, write_json


def test_cancel_refuses_a_mismatched_process_executable(tmp_path: Path) -> None:
    path = tmp_path / "active.json"
    write_json(
        path,
        {
            "schema_version": "ch_play/active-process-v1",
            "pid": os.getpid(),
            "process_start_ticks": process_start_ticks(os.getpid()),
            "owner_uid": os.getuid(),
            "executable": "/definitely/not/the/current/executable",
        },
    )
    with pytest.raises(ComponentExecutionError, match="mismatched executable"):
        terminate_recorded_process(path)
