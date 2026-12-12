"""The download script checks every file against the pin's checksum."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest
from conftest import ROOT


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "download_model", ROOT / "scripts" / "download_model.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _entry(source: Path, sha256: str) -> dict[str, str]:
    return {"name": "file.bin", "url": source.as_uri(), "sha256": sha256}


def test_download_checks_the_checksum(tmp_path: Path) -> None:
    script = _load()
    source = tmp_path / "source.bin"
    source.write_bytes(b"model bytes")
    good = script.sha256_of(source)
    target = tmp_path / "out"
    target.mkdir()

    script.download_file(_entry(source, good), target)
    assert (target / "file.bin").read_bytes() == b"model bytes"

    # Already present with the right checksum: not fetched again.
    source.write_bytes(b"changed upstream")
    script.download_file(_entry(source, good), target)
    assert (target / "file.bin").read_bytes() == b"model bytes"


def test_download_rejects_a_wrong_checksum_and_keeps_nothing(tmp_path: Path) -> None:
    script = _load()
    source = tmp_path / "source.bin"
    source.write_bytes(b"tampered")
    target = tmp_path / "out"
    target.mkdir()
    with pytest.raises(SystemExit, match="does not match"):
        script.download_file(_entry(source, "0" * 64), target)
    assert not list(target.iterdir())


def test_a_partial_download_is_continued(tmp_path: Path) -> None:
    script = _load()
    source = tmp_path / "source.bin"
    source.write_bytes(b"0123456789" * 1000)
    target = tmp_path / "out"
    target.mkdir()
    # file:// URLs ignore Range and send everything, which must still end in
    # a good file rather than a doubled one.
    (target / "file.bin.part").write_bytes(b"01234")
    script.download_file(_entry(source, script.sha256_of(source)), target)
    assert (target / "file.bin").read_bytes() == source.read_bytes()
    assert not (target / "file.bin.part").exists()
