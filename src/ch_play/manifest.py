"""Strict declarative ClickHouse experiment manifest."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ch_play.contract import canonical_hash

API_VERSION = "ch_play/v1"
KIND = "ClickHouseExperiment"
_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,62}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


class ManifestError(ValueError):
    """The experiment manifest is incomplete, unsafe, or inconsistent."""


@dataclass(frozen=True)
class StandSpec:
    config: Path
    project: Path
    timeout_seconds: float


@dataclass(frozen=True)
class WorkloadSpec:
    project: Path
    profiles: tuple[str, ...]
    database: str
    scale: float
    seed: int
    duration_seconds: int
    workers: int | None
    install: bool
    recreate: bool
    resource_monitor: bool


@dataclass(frozen=True)
class DiagnosticSpec:
    collection_mode: str
    target_scope: str
    interval_seconds: float
    report_name: str


@dataclass(frozen=True)
class ExperimentManifest:
    source: Path
    experiment_id: str
    artifact_root: Path
    stand: StandSpec
    workload: WorkloadSpec
    diagnostics: DiagnosticSpec
    document_hash: str


def _mapping(value: Any, label: str, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ManifestError(f"{label} must be a mapping")
    unknown = sorted(set(value).difference(allowed))
    if unknown:
        raise ManifestError(f"unknown {label} field(s): {', '.join(unknown)}")
    return value


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ManifestError(f"{label} must be a non-empty string")
    return value.strip()


def _boolean(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise ManifestError(f"{label} must be boolean")
    return value


def _positive_float(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise ManifestError(f"{label} must be a positive number")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ManifestError(f"{label} must be a positive number") from exc
    if not math.isfinite(result) or result <= 0:
        raise ManifestError(f"{label} must be a positive number")
    return result


def _integer(value: Any, label: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ManifestError(f"{label} must be an integer")
    if minimum is not None and value < minimum:
        raise ManifestError(f"{label} must be >= {minimum}")
    return value


def _path(base: Path, value: Any, label: str) -> Path:
    raw = Path(_text(value, label)).expanduser()
    return (base / raw).resolve() if not raw.is_absolute() else raw.resolve()


def load_manifest(path: str | Path) -> ExperimentManifest:
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise ManifestError(f"experiment manifest does not exist: {source}")
    try:
        document = yaml.safe_load(source.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ManifestError(f"cannot read experiment manifest: {exc}") from exc
    root = _mapping(document, "document", {"api_version", "kind", "metadata", "spec"})
    if root.get("api_version") != API_VERSION:
        raise ManifestError(f"api_version must be {API_VERSION}")
    if root.get("kind") != KIND:
        raise ManifestError(f"kind must be {KIND}")
    metadata = _mapping(root.get("metadata"), "metadata", {"id"})
    experiment_id = _text(metadata.get("id"), "metadata.id")
    if not _ID_RE.fullmatch(experiment_id):
        raise ManifestError(f"metadata.id must match {_ID_RE.pattern}")

    spec = _mapping(root.get("spec"), "spec", {"artifact_root", "stand", "workload", "diagnostics"})
    base = source.parent
    artifact_root = _path(
        base,
        spec.get("artifact_root", f".ch_play/experiments/{experiment_id}"),
        "spec.artifact_root",
    )
    stand_raw = _mapping(
        spec.get("stand"),
        "spec.stand",
        {"config", "project", "timeout_seconds"},
    )
    stand = StandSpec(
        config=_path(base, stand_raw.get("config"), "spec.stand.config"),
        project=_path(base, stand_raw.get("project", "."), "spec.stand.project"),
        timeout_seconds=_positive_float(
            stand_raw.get("timeout_seconds", 600), "spec.stand.timeout_seconds"
        ),
    )
    if not stand.config.is_file():
        raise ManifestError(f"stand configuration does not exist: {stand.config}")
    if not stand.project.is_dir():
        raise ManifestError(f"stand project directory does not exist: {stand.project}")

    workload_raw = _mapping(
        spec.get("workload"),
        "spec.workload",
        {
            "project",
            "profiles",
            "database",
            "scale",
            "seed",
            "duration_seconds",
            "workers",
            "install",
            "recreate",
            "resource_monitor",
        },
    )
    profiles_raw = workload_raw.get("profiles")
    if not isinstance(profiles_raw, list) or not profiles_raw:
        raise ManifestError("spec.workload.profiles must be a non-empty list")
    profiles = tuple(_text(value, "spec.workload.profiles[]") for value in profiles_raw)
    if len(profiles) != len(set(profiles)):
        raise ManifestError("spec.workload.profiles must not contain duplicates")
    invalid = [value for value in profiles if not _NAME_RE.fullmatch(value)]
    if invalid:
        raise ManifestError("invalid workload profile name(s): " + ", ".join(invalid))
    workers_raw = workload_raw.get("workers")
    workers = (
        None if workers_raw is None else _integer(workers_raw, "spec.workload.workers", minimum=1)
    )
    workload = WorkloadSpec(
        project=_path(base, workload_raw.get("project"), "spec.workload.project"),
        profiles=profiles,
        database=_text(workload_raw.get("database", "ch_workload"), "spec.workload.database"),
        scale=_positive_float(workload_raw.get("scale", 1.0), "spec.workload.scale"),
        seed=_integer(workload_raw.get("seed", 20260802), "spec.workload.seed"),
        duration_seconds=_integer(
            workload_raw.get("duration_seconds", 60),
            "spec.workload.duration_seconds",
            minimum=1,
        ),
        workers=workers,
        install=_boolean(workload_raw.get("install", True), "spec.workload.install"),
        recreate=_boolean(workload_raw.get("recreate", False), "spec.workload.recreate"),
        resource_monitor=_boolean(
            workload_raw.get("resource_monitor", True),
            "spec.workload.resource_monitor",
        ),
    )
    if not workload.project.is_dir():
        raise ManifestError(f"workload project directory does not exist: {workload.project}")
    if not _IDENTIFIER_RE.fullmatch(workload.database):
        raise ManifestError("spec.workload.database must be a safe ClickHouse identifier")

    diagnostics_raw = _mapping(
        spec.get("diagnostics", {}),
        "spec.diagnostics",
        {"collection_mode", "target_scope", "interval_seconds", "report_name"},
    )
    collection_mode = _text(
        diagnostics_raw.get("collection_mode", "remote"),
        "spec.diagnostics.collection_mode",
    )
    if collection_mode not in {"remote", "remote-db-only"}:
        raise ManifestError("spec.diagnostics.collection_mode must be remote or remote-db-only")
    target_scope = _text(
        diagnostics_raw.get("target_scope", "cluster"),
        "spec.diagnostics.target_scope",
    )
    if target_scope not in {"node", "cluster"}:
        raise ManifestError("spec.diagnostics.target_scope must be node or cluster")
    interval = _positive_float(
        diagnostics_raw.get("interval_seconds", 5),
        "spec.diagnostics.interval_seconds",
    )
    if interval < 0.2 or interval > workload.duration_seconds:
        raise ManifestError(
            "spec.diagnostics.interval_seconds must be between 0.2 and duration_seconds"
        )
    if math.ceil(workload.duration_seconds / interval) + 1 > 360:
        raise ManifestError("diagnostic snapshot count must not exceed 360")
    report_name = _text(
        diagnostics_raw.get("report_name", "during-workload"),
        "spec.diagnostics.report_name",
    )
    if not _NAME_RE.fullmatch(report_name):
        raise ManifestError("spec.diagnostics.report_name contains unsafe characters")
    diagnostics = DiagnosticSpec(
        collection_mode=collection_mode,
        target_scope=target_scope,
        interval_seconds=interval,
        report_name=report_name,
    )
    return ExperimentManifest(
        source=source,
        experiment_id=experiment_id,
        artifact_root=artifact_root,
        stand=stand,
        workload=workload,
        diagnostics=diagnostics,
        document_hash=canonical_hash(document),
    )
