"""Detached ch_play experiment worker."""

from __future__ import annotations

import sys

from ch_play.manifest import load_manifest
from ch_play.service import ChPlayService
from ch_play.state import append_event, read_state, write_state


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) != 3:
        print("usage: python -m ch_play.worker MANIFEST PLAN_HASH RUN_ID", file=sys.stderr)
        return 2
    manifest_path, plan_hash, run_id = arguments
    try:
        result = ChPlayService().execute_queued(
            manifest_path,
            plan_hash=plan_hash,
            run_id=run_id,
        )
        return 0 if result.get("state") in {"succeeded", "partial", "cancelled"} else 1
    except BaseException as exc:
        try:
            manifest = load_manifest(manifest_path)
            run_directory = (manifest.artifact_root / run_id).resolve()
            state_path = run_directory / "state.json"
            state = read_state(state_path)
            if state.get("state") not in {"succeeded", "partial", "failed", "cancelled"}:
                state["state"] = "failed"
                state["current_step"] = "worker_failed"
                state["error"] = {"code": "worker_error", "message": str(exc)}
                write_state(state_path, state)
                append_event(
                    run_directory / "events.jsonl",
                    run_id=run_id,
                    event_type="worker_failed",
                    state="failed",
                    step="worker_failed",
                )
        except BaseException:
            pass
        print(f"ch-play worker: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
