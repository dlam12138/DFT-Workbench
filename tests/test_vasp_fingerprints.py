"""Byte-level scan invariants. No VASP or optional parser backend is needed."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from dft_workbench import Workbench
from dft_workbench.core.config import Config, default_config
from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.plugins.vasp import scan_fingerprints as fingerprints

FILES = ("INCAR", "KPOINTS", "POSCAR", "CONTCAR", "OUTCAR", "OSZICAR", "vasprun.xml")
BODIES = {name: f"synthetic {name} data\n".encode() for name in FILES}


def _write(path: Path, contents: dict[str, bytes] | None = None) -> None:
    path.mkdir(parents=True, exist_ok=True)
    for name, data in (BODIES if contents is None else contents).items():
        (path / name).write_bytes(data)


def _work(root: Path, **security) -> Workbench:
    home = root.parent / "local"
    raw = default_config()
    raw["security"].update(security)
    work = Workbench(Config(home=home, config_path=home / "config.toml", source=None, raw=raw))
    work.runtime.workspaces.add(name="Archive", workspace_id="runs", path=root)
    return work


def _scan(work, **params):
    return work.call_dict("vasp.scan_workspace", workspace_id="runs", fingerprint="p0_sha256", **params)


def _digest(data):
    records = [[k, len(v), hashlib.sha256(v).hexdigest()] for k, v in sorted(data.items())]
    canonical = json.dumps(["p0_sha256_v1", records], separators=(",", ":")).encode("ascii")
    return hashlib.sha256(canonical).hexdigest()


def _by_path(payload):
    return {r["calculation_path"]: r["p0_fingerprint"] for r in payload["data"]["calculations"]}


def test_metadata_scan_default_never_opens_inputs(tmp_path, monkeypatch):
    root = tmp_path / "runs"
    _write(root / "case")
    work = _work(root)
    original = Path.open

    def trace(path, *args, **kwargs):
        if path.is_relative_to(root):
            pytest.fail("Metadata scan opened a calculation file")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", trace)
    before = work.call_dict("vasp.scan_workspace", workspace_id="runs")
    explicit = work.call_dict("vasp.scan_workspace", workspace_id="runs", fingerprint="none")
    assert before == explicit
    assert before["status"] == "ok" and "fingerprints" not in before["data"]
    assert "p0_fingerprint" not in before["data"]["calculations"][0]


@pytest.mark.parametrize("invalid", [True, None, "sha1", "POTCAR", ["p0_sha256"]])
def test_fingerprint_uses_closed_schema(tmp_path, invalid):
    root = tmp_path / "runs"
    _write(root / "a")
    result = _work(root).call_dict("vasp.scan_workspace", workspace_id="runs", fingerprint=invalid)
    assert result["errors"][0]["code"] == "ARGUMENT_INVALID"


def test_exact_archive_groups_are_stable_and_path_independent(tmp_path, monkeypatch):
    root = tmp_path / "runs"
    _write(root / "z")
    _write(root / "表面" / "b")
    _write(root / "same-size", {**BODIES, "INCAR": BODIES["INCAR"].replace(b"data", b"DATA")})
    missing = {key: value for key, value in BODIES.items() if key != "KPOINTS"}
    _write(root / "a", missing)
    _write(root / "a-copy", missing)
    forbidden = ["POTCAR", "WAVECAR", "CHG", "CHGCAR", "LOCPOT", "PROCAR", "XDATCAR"]
    for name in forbidden:
        (root / "z" / name).write_bytes(b"PRIVATE_BODY")
    work = _work(root)
    opened = []
    original = Path.open

    def trace(path, *args, **kwargs):
        if path.is_relative_to(root):
            opened.append(path)
            assert path.name in FILES and args[0] == "rb"
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", trace)
    first = _scan(work)
    assert first["status"] == "ok"
    assert len(opened) == len(set(opened)) == 33
    assert first == _scan(work)
    assert "PRIVATE_BODY" not in json.dumps(first) and "synthetic" not in json.dumps(first)
    assert str(tmp_path) not in json.dumps(first)
    by_path = _by_path(first)
    assert by_path["z"] == by_path["表面/b"] == {"status": "hashed", "sha256": _digest(BODIES)}
    assert by_path["same-size"] != by_path["z"] != by_path["a"]
    info = first["data"]["fingerprints"]
    assert info["hashed"] == 5 and info["skipped"] == 0
    assert info["bytes_read"] == 3 * sum(map(len, BODIES.values())) + 2 * sum(map(len, missing.values()))
    assert info["identical_p0_groups"] == [
        {"sha256": _digest(missing), "calculation_paths": ["a", "a-copy"]},
        {"sha256": _digest(BODIES), "calculation_paths": ["z", "表面/b"]},
    ]
    single = _scan(work, relative_path="表面", max_depth=1)
    assert single["data"]["fingerprints"]["identical_p0_groups"] == []
    assert _by_path(single)["表面/b"] == by_path["z"]


@pytest.mark.parametrize("depth, count", [(None, 2), (0, 1), (1, 2), (2, 2), (32, 2)])
def test_scan_can_only_reduce_local_depth(tmp_path, depth, count):
    root = tmp_path / "runs"
    for d in (root, root / "a", root / "a/b", root / "a/b/c"):
        _write(d)
    work = _work(root, max_workspace_depth=1)
    for mode in ["none", "p0_sha256"]:
        result = work.call_dict("vasp.scan_workspace", workspace_id="runs", max_depth=depth, fingerprint=mode)
        assert result["data"]["count"] == count
        assert result["data"]["max_depth"] == count - 1


def test_fingerprint_needs_observed_output_and_rejects_empty_inputs(tmp_path):
    root = tmp_path / "runs"
    for d, files in [("only", {"POSCAR": b"unit"}), ("empty", {"OUTCAR": b""}), ("ok", {"OSZICAR": b"energy"})]:
        _write(root / d, files)
    result = _scan(_work(root))
    assert result["status"] == "partial"
    rows = _by_path(result)
    assert rows["only"] == rows["empty"] == {"status": "no_run_output", "sha256": None}
    assert rows["ok"]["status"] == "hashed"
    assert result["data"]["fingerprints"]["bytes_read"] == 6


def test_scan_limit_stops_groups_and_does_not_falsely_truncate_last_record(tmp_path):
    root = tmp_path / "runs"
    _write(root)
    work = _work(root, max_scan_results=1)
    result = _scan(work)
    assert result["status"] == "ok" and not result["data"]["truncated"]
    _write(root / "more")
    incomplete = _scan(work)
    assert incomplete["status"] == "partial" and incomplete["data"]["truncated"]
    assert incomplete["data"]["fingerprints"]["identical_p0_groups"] == []


def test_scan_size_and_total_limits_reserve_whole_sets(tmp_path, monkeypatch):
    root = tmp_path / "runs"
    _write(root / "a", {"OUTCAR": b"A" * 12, "INCAR": b"B" * 2})
    _write(root / "b", {"OUTCAR": b"A" * 13})
    _write(root / "c", {"OUTCAR": b"A" * 6})
    _write(root / "large", {"OUTCAR": b"a" * (1024**2 + 1)})
    monkeypatch.setattr(fingerprints, "MAX_SCAN_BYTES", 20)
    monkeypatch.setattr(fingerprints, "BLOCK_BYTES", 3)
    result = _scan(_work(root, max_file_size_mb=1))
    rows = _by_path(result)
    assert result["status"] == "partial" and result["data"]["fingerprints"]["bytes_read"] == 20
    assert rows["a"]["status"] == rows["c"]["status"] == "hashed"
    assert rows["b"] == {"status": "budget_exceeded", "sha256": None}
    assert rows["large"] == {"status": "size_limit", "sha256": None}


@pytest.mark.parametrize("action", ["grow", "swap", "resize", "new_file", "disappear", "timestamp"])
def test_grouping_rechecks_file_set_and_previous_directories(tmp_path, monkeypatch, action):
    root = tmp_path / "runs"
    baseline = {"OUTCAR": b"output"}
    _write(root / "a", baseline)
    _write(root / "b", baseline)
    original = fingerprints._hash_snapshot

    def mutate(snapshot, budget):
        result = original(snapshot, budget)
        if snapshot["OUTCAR"][0].parent.name == "b":
            path = root / "a" / "OUTCAR"
            if action == "grow":
                path.write_bytes(b"output extra")
            elif action == "swap":
                path.rename(root / "held")
                path.write_bytes(b"OUTPUT")
            elif action == "resize":
                path.write_bytes(b"out")
            elif action == "new_file":
                (path.parent / "INCAR").write_bytes(b"late input")
            elif action == "timestamp":
                now = path.stat().st_mtime_ns + 10**10
                os.utime(path, ns=(now, now))
            else:
                path.rename(root / "held")
        return result

    monkeypatch.setattr(fingerprints, "_hash_snapshot", mutate)
    result = _scan(_work(root))
    assert result["status"] == "partial" and not result["data"]["fingerprints"]["identical_p0_groups"]
    rows = _by_path(result)
    assert rows["a"] == {"status": "source_changed", "sha256": None}
    assert rows["b"]["sha256"] == _digest(baseline)
    assert result["data"]["fingerprints"]["bytes_read"] == 12


@pytest.mark.parametrize("action", ["grow", "truncate", "replace"])
def test_no_extra_reads_when_a_file_changes_just_before_open(tmp_path, monkeypatch, action):
    root = tmp_path / "runs"
    _write(root, {"OUTCAR": b"abcdef"})
    original = fingerprints._hash_file

    def change(path, expected, budget):
        if action == "replace":
            path.rename(root / "held")
            path.write_bytes(b"ABCDEF")
        else:
            path.write_bytes(b"0123456789" if action == "grow" else b"12")
        return original(path, expected, budget)

    monkeypatch.setattr(fingerprints, "_hash_file", change)
    payload = _scan(_work(root))
    assert payload["status"] == "partial" and payload["data"]["fingerprints"]["bytes_read"] == 0
    assert _by_path(payload)["."] == {"status": "source_changed", "sha256": None}


def test_reject_hard_link_to_an_excluded_input_even_if_internal_links_allowed(tmp_path, monkeypatch):
    root = tmp_path / "runs"
    _write(root, {"OUTCAR": b"test", "protected": b"synthetic alias"})
    os.link(root / "protected", root / "INCAR")
    work = _work(root, follow_symlinks=True)
    monkeypatch.setattr(fingerprints, "_hash_file", lambda *args: pytest.fail("Opened an ambiguous file set"))
    result = _scan(work)
    assert _by_path(result)["."] == {"status": "unsafe_entry", "sha256": None}


def test_alias_and_non_file_do_not_silently_look_like_missing_p0_files(tmp_path):
    root = tmp_path / "runs"
    _write(root / "a", {"OUTCAR": b"test"})
    _write(root / "b", {"OUTCAR": b"test", "poscar": b"mismatched case"})
    _write(root / "c", {"OUTCAR": b"test"})
    (root / "c" / "POSCAR").mkdir()
    result = _scan(_work(root))
    rows = _by_path(result)
    assert rows["a"]["status"] == "hashed"
    assert rows["b"]["status"] == rows["c"]["status"] == "unexpected_entry"
    assert result["data"]["fingerprints"]["identical_p0_groups"] == []


def test_file_guard_and_unreadable_file_are_reported_without_private_details(tmp_path, monkeypatch):
    root = tmp_path / "runs"
    for folder in ("blocked", "denied", "valid"):
        _write(root / folder, {"OUTCAR": b"output"})
    work = _work(root)
    original = work.runtime.workspaces.resolve
    original_hash = fingerprints._hash_file
    paths = []

    def guarded(workspace, relative, **kwargs):
        if kwargs.get("must_be_file"):
            paths.append(relative)
            if relative.startswith("blocked/"):
                raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "PRIVATE_MARKER")
        return original(workspace, relative, **kwargs)

    def fail(path, *args):
        assert path.parent.name != "blocked"
        if path.parent.name == "denied":
            raise PermissionError("PRIVATE_MARKER")
        return original_hash(path, *args)

    monkeypatch.setattr(work.runtime.workspaces, "resolve", guarded)
    monkeypatch.setattr(fingerprints, "_hash_file", fail)
    payload = _scan(work)
    assert payload["status"] == "partial"
    assert _by_path(payload)["blocked"]["status"] == "unsafe_entry"
    assert _by_path(payload)["denied"]["status"] == "unreadable"
    assert _by_path(payload)["valid"]["status"] == "hashed"
    assert paths.count("valid/OUTCAR") == 2 and "blocked/OUTCAR" in paths
    assert "PRIVATE_MARKER" not in json.dumps(payload)


def test_empty_scan_preserves_unknown_state(tmp_path):
    root = tmp_path / "runs"
    root.mkdir()
    result = _scan(_work(root))
    assert result["status"] == "unknown"
    assert result["data"]["count"] == 0 and result["data"]["fingerprints"]["hashed"] == 0
