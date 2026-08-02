from __future__ import annotations

from pathlib import Path

import pytest

from ch_play.manifest import ManifestError, load_manifest


def _files(tmp_path: Path, *, topology: str = "") -> Path:
    stand = tmp_path / "stand"
    workload = tmp_path / "workload"
    stand.mkdir()
    workload.mkdir()
    (stand / "stand.yml").write_text(topology or "placeholder\n", encoding="utf-8")
    manifest = tmp_path / "experiment.yml"
    manifest.write_text(
        """api_version: ch_play/v1
kind: ClickHouseExperiment
metadata:
  id: imdb-test
spec:
  stand:
    config: stand/stand.yml
    project: stand
  workload:
    project: workload
    profiles: [imdb_cluster]
    duration_seconds: 10
  diagnostics:
    collection_mode: remote-db-only
    target_scope: cluster
    interval_seconds: 1
""",
        encoding="utf-8",
    )
    return manifest


def test_manifest_resolves_paths_and_defaults(tmp_path: Path) -> None:
    manifest = load_manifest(_files(tmp_path))
    assert manifest.experiment_id == "imdb-test"
    assert manifest.stand.project == (tmp_path / "stand").resolve()
    assert manifest.workload.profiles == ("imdb_cluster",)
    assert manifest.workload.database == "ch_workload"
    assert manifest.workload.install is True
    assert manifest.workload.recreate is False
    assert manifest.diagnostics.report_name == "during-workload"
    assert manifest.document_hash.startswith("sha256:")


def test_manifest_rejects_secrets_as_unknown_fields(tmp_path: Path) -> None:
    path = _files(tmp_path)
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            "profiles: [imdb_cluster]", "profiles: [imdb_cluster]\n    password: secret"
        ),
        encoding="utf-8",
    )
    with pytest.raises(ManifestError, match="unknown spec.workload field.*password"):
        load_manifest(path)


def test_manifest_rejects_unbounded_snapshot_count(tmp_path: Path) -> None:
    path = _files(tmp_path)
    value = path.read_text(encoding="utf-8").replace(
        "duration_seconds: 10", "duration_seconds: 1000"
    )
    path.write_text(value.replace("interval_seconds: 1", "interval_seconds: 0.2"), encoding="utf-8")
    with pytest.raises(ManifestError, match="snapshot count"):
        load_manifest(path)
