"""Isolated subprocess adapter for ch_play components."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ch_play.contract import ContractError, validate_envelope
from ch_play.state import (
    process_executable,
    process_start_ticks,
    read_state,
    recorded_process_is_alive,
    write_json,
)

EXECUTABLES = {
    "ch_stand": "ch-stand",
    "ch_workload": "ch-workload",
    "ch_diag": "ch-diag",
}


class ComponentExecutionError(RuntimeError):
    """A component process could not produce a valid machine response."""


class ComponentCancelledError(ComponentExecutionError):
    """A component process was stopped after a durable cancellation request."""


@dataclass(frozen=True)
class ComponentInvocation:
    component: str
    arguments: tuple[str, ...]
    request_id: str
    cwd: Path | None = None
    environment: dict[str, str] | None = None
    timeout_seconds: float = 600.0
    cancel_path: Path | None = None
    active_process_path: Path | None = None
    cancel_grace_seconds: float = 10.0


class ComponentRunner:
    def run(self, invocation: ComponentInvocation) -> dict[str, Any]:
        executable_name = EXECUTABLES.get(invocation.component)
        if executable_name is None:
            raise ComponentExecutionError(f"unsupported component: {invocation.component}")
        self._validate_arguments(invocation.arguments)
        executable = shutil.which(executable_name)
        if executable is None:
            sibling = Path(sys.executable).absolute().with_name(executable_name)
            executable = str(sibling) if sibling.is_file() else None
        if executable is None:
            raise ComponentExecutionError(
                f"component executable is not installed: {executable_name}"
            )
        command = [
            executable,
            "--machine",
            "--request-id",
            invocation.request_id,
            *invocation.arguments,
        ]
        environment = os.environ.copy()
        environment.update(invocation.environment or {})
        if invocation.cancel_path is not None or invocation.active_process_path is not None:
            completed = self._run_cancellable(invocation, command, environment)
        else:
            try:
                completed = subprocess.run(
                    command,
                    cwd=invocation.cwd,
                    env=environment,
                    text=True,
                    capture_output=True,
                    check=False,
                    timeout=invocation.timeout_seconds,
                )
            except subprocess.TimeoutExpired as exc:
                raise ComponentExecutionError(
                    f"{invocation.component} timed out after {invocation.timeout_seconds}s"
                ) from exc
        try:
            payload = json.loads(completed.stdout)
            return validate_envelope(payload, expected_component=invocation.component)
        except (json.JSONDecodeError, ContractError) as exc:
            detail = self._safe_stderr(
                completed.stderr,
                secrets=tuple((invocation.environment or {}).values()),
            )
            raise ComponentExecutionError(
                f"{invocation.component} returned invalid machine output"
                + (f": {detail}" if detail else "")
            ) from exc

    def _run_cancellable(
        self,
        invocation: ComponentInvocation,
        command: list[str],
        environment: dict[str, str],
    ) -> subprocess.CompletedProcess[str]:
        if invocation.cancel_path is not None and invocation.cancel_path.exists():
            raise ComponentCancelledError(
                f"{invocation.component} was not started because cancellation was requested"
            )
        process = subprocess.Popen(
            command,
            cwd=invocation.cwd,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        if invocation.active_process_path is not None:
            write_json(
                invocation.active_process_path,
                {
                    "schema_version": "ch_play/active-process-v1",
                    "pid": process.pid,
                    "process_start_ticks": process_start_ticks(process.pid),
                    "owner_uid": os.getuid() if hasattr(os, "getuid") else None,
                    "executable": process_executable(process.pid),
                    "launcher": str(Path(command[0]).resolve()),
                    "component": invocation.component,
                    "request_id": invocation.request_id,
                },
            )
        started = time.monotonic()
        try:
            while True:
                if invocation.cancel_path is not None and invocation.cancel_path.exists():
                    self._terminate_process_group(process, invocation.cancel_grace_seconds)
                    raise ComponentCancelledError(
                        f"{invocation.component} cancelled by experiment request"
                    )
                elapsed = time.monotonic() - started
                if elapsed >= invocation.timeout_seconds:
                    self._terminate_process_group(process, invocation.cancel_grace_seconds)
                    raise ComponentExecutionError(
                        f"{invocation.component} timed out after {invocation.timeout_seconds}s"
                    )
                try:
                    stdout, stderr = process.communicate(
                        timeout=min(0.25, invocation.timeout_seconds - elapsed)
                    )
                    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if invocation.active_process_path is not None:
                invocation.active_process_path.unlink(missing_ok=True)

    @staticmethod
    def _terminate_process_group(process: subprocess.Popen[str], grace_seconds: float) -> None:
        if process.poll() is not None:
            return
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=max(0.1, grace_seconds))
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            return
        process.wait(timeout=max(0.1, grace_seconds))

    @staticmethod
    def _validate_arguments(arguments: tuple[str, ...]) -> None:
        forbidden = {"--password", "--show-password"}
        for argument in arguments:
            option = argument.partition("=")[0]
            if option in forbidden:
                raise ComponentExecutionError(f"secret-bearing argument is forbidden: {option}")

    @staticmethod
    def _safe_stderr(value: str, *, secrets: tuple[str, ...] = ()) -> str:
        for secret in secrets:
            if secret:
                value = value.replace(secret, "<redacted>")
        lines = [line.strip() for line in value.splitlines() if line.strip()]
        return " | ".join(lines[-3:])[:600]


def terminate_recorded_process(path: Path, *, grace_seconds: float = 10.0) -> bool:
    """Terminate only the exact component process recorded by ch_play."""
    record = read_state(path)
    if record.get("state") == "not_found":
        return False
    if record.get("schema_version") != "ch_play/active-process-v1":
        raise ComponentExecutionError(f"invalid active process record: {path}")
    if not recorded_process_is_alive(record):
        path.unlink(missing_ok=True)
        return False
    if hasattr(os, "getuid") and record.get("owner_uid") != os.getuid():
        raise ComponentExecutionError("refusing to terminate a process owned by another uid")
    pid = int(record["pid"])
    expected_executable = record.get("executable")
    actual_executable = process_executable(pid)
    if (
        not isinstance(expected_executable, str)
        or actual_executable is None
        or Path(actual_executable) != Path(expected_executable)
    ):
        raise ComponentExecutionError(
            "refusing to terminate a process with mismatched executable identity"
        )
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        path.unlink(missing_ok=True)
        return False
    deadline = time.monotonic() + max(0.1, grace_seconds)
    while recorded_process_is_alive(record) and time.monotonic() < deadline:
        time.sleep(0.05)
    if recorded_process_is_alive(record):
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    path.unlink(missing_ok=True)
    return True
