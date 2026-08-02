from __future__ import annotations

import json
from pathlib import Path

from ch_play.state import append_event, read_events, read_state, write_state


def test_state_is_atomic_and_events_are_ordered(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    value = {"state": "queued"}
    write_state(state_path, value)
    assert read_state(state_path)["state"] == "queued"
    events = tmp_path / "events.jsonl"
    append_event(events, run_id="run-1", event_type="queued", state="queued")
    append_event(events, run_id="run-1", event_type="running", state="running")
    result = read_events(events, after_sequence=1, limit=10)
    assert [event["sequence"] for event in result["events"]] == [2]
    assert result["last_sequence"] == 2


def test_append_event_repairs_only_a_torn_tail(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    first = append_event(path, run_id="run-1", event_type="queued")
    with path.open("ab") as output:
        output.write(b'{"schema_version":')
    second = append_event(path, run_id="run-1", event_type="running")
    assert first["sequence"] == 1
    assert second["sequence"] == 2
    assert [json.loads(line)["sequence"] for line in path.read_text().splitlines()] == [1, 2]


def test_append_event_separates_a_valid_non_newline_tail(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    first = append_event(path, run_id="run-1", event_type="queued")
    path.write_bytes(path.read_bytes().removesuffix(b"\n"))
    second = append_event(path, run_id="run-1", event_type="running")
    assert first["sequence"] == 1
    assert second["sequence"] == 2
    assert [json.loads(line)["sequence"] for line in path.read_text().splitlines()] == [1, 2]
