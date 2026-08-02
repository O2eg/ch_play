"""Command-line interface for safe ch_play operations."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from ch_play import __version__
from ch_play.service import ChPlayService


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ch-play",
        description="Run reproducible ClickHouse workloads with concurrent diagnostics",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    capabilities = commands.add_parser("capabilities", help="inspect component contracts")
    capabilities.add_argument("--component", choices=("ch_stand", "ch_workload", "ch_diag"))
    for name, help_text in (
        ("validate", "validate a manifest and component inputs"),
        ("plan", "create the reviewed deterministic plan"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("manifest")
    for name, help_text in (
        ("run", "run an unchanged plan synchronously"),
        ("start", "run an unchanged plan in a detached worker"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("manifest")
        command.add_argument("--plan-hash", required=True)
        command.add_argument("--run-id", required=True)
    for name, help_text in (
        ("status", "show durable experiment state"),
        ("events", "read append-only experiment events"),
        ("cancel", "request cooperative cancellation"),
        ("teardown", "remove the retained stand"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("manifest")
        command.add_argument("--run-id", required=True)
        if name == "events":
            command.add_argument("--after-sequence", type=int, default=0)
            command.add_argument("--limit", type=int, default=1000)
        elif name == "cancel":
            command.add_argument("--reason")
        elif name == "teardown":
            command.add_argument("--clear-data", action="store_true")
            command.add_argument("--force", action="store_true")
    inspect = commands.add_parser("inspect-report", help="summarize a ch_diag report")
    inspect.add_argument("report")
    compare = commands.add_parser("compare-reports", help="compare two ch_diag reports")
    compare.add_argument("baseline")
    compare.add_argument("candidate")
    return parser


def _dispatch(args: argparse.Namespace) -> dict[str, Any]:
    service = ChPlayService()
    if args.command == "capabilities":
        return service.component_capabilities(args.component)
    if args.command == "validate":
        return service.validate_experiment(args.manifest)
    if args.command == "plan":
        return service.plan_experiment(args.manifest)
    if args.command == "run":
        return service.run_experiment(
            args.manifest,
            plan_hash=args.plan_hash,
            run_id=args.run_id,
        )
    if args.command == "start":
        return service.start_experiment(
            args.manifest,
            plan_hash=args.plan_hash,
            run_id=args.run_id,
        )
    if args.command == "status":
        return service.experiment_status(args.manifest, args.run_id)
    if args.command == "events":
        return service.experiment_events(
            args.manifest,
            args.run_id,
            after_sequence=args.after_sequence,
            limit=args.limit,
        )
    if args.command == "cancel":
        return service.cancel_experiment(args.manifest, args.run_id, reason=args.reason)
    if args.command == "teardown":
        return service.teardown_experiment(
            args.manifest,
            args.run_id,
            clear_data=args.clear_data,
            force=args.force,
        )
    if args.command == "inspect-report":
        return service.inspect_diagnostic_report(args.report)
    if args.command == "compare-reports":
        return service.compare_diagnostic_reports(args.baseline, args.candidate)
    raise AssertionError(f"unhandled command: {args.command}")


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        result = _dispatch(args)
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"ch-play: error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    if args.command == "run":
        return {
            "succeeded": 0,
            "partial": 5,
            "cancelled": 7,
        }.get(str(result.get("state")), 1)
    return 0
