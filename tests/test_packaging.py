from __future__ import annotations

import json
from importlib import metadata
from importlib.resources import files

import ch_play


def test_version_matches_installed_metadata() -> None:
    assert ch_play.__version__ == metadata.version("ch-play") == "0.1.1"


def test_component_dependency_floors_match_machine_contract_releases() -> None:
    requirements = set(metadata.requires("ch-play") or [])
    assert {
        "ch-diag<1,>=0.8.3",
        "ch-stand<1,>=0.1.1",
        "ch-workload<1,>=0.1.2",
    }.issubset(requirements)


def test_public_schemas_are_packaged_and_parseable() -> None:
    root = files("ch_play").joinpath("schema")
    expected = {
        "ch_play-v1.schema.json",
        "run-event-v1.schema.json",
        "run-state-v1.schema.json",
    }
    assert {item.name for item in root.iterdir()} == expected
    for name in expected:
        document = json.loads(root.joinpath(name).read_text(encoding="utf-8"))
        assert document["$schema"] == "https://json-schema.org/draft/2020-12/schema"
