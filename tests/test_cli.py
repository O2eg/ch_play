from __future__ import annotations

import json

from ch_play import cli


def test_run_returns_nonzero_for_a_durable_failed_state(monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "_dispatch", lambda _args: {"state": "failed"})
    result = cli.main(
        [
            "run",
            "experiment.yml",
            "--plan-hash",
            "sha256:test",
            "--run-id",
            "run-1",
        ]
    )
    assert result == 1
    assert json.loads(capsys.readouterr().out) == {"state": "failed"}
