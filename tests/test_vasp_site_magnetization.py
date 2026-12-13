from collections.abc import Iterator
from hashlib import sha256
from pathlib import Path

import pytest

from dft_workbench import Workbench
from dft_workbench.core.config import Config

_HEADER = " vasp.6.4.3\n NIONS = 2\n LSORBIT = T\n"
_ITERATION = "----- Iteration 1( 1) -----\n"


def _table(axis: str, *moments: str) -> str:
    rows = "".join(f" {ion} 0 {value}\n" for ion, value in enumerate(moments, start=1))
    footer = "-----------\n tot 0 0\n" if len(moments) > 1 else ""
    return f" magnetization ({axis})\n\n# of ion s tot\n-----------\n{rows}{footer}\n"


_X = _table("x", "0.1", "-0.1")
_Y = _table("y", "0.2", "-0.2")
_Z = _table("z", "1.5", "-1.5")
_GROUP = " total charge\n" + _X + _Y + _Z


@pytest.fixture
def calculation(config: Config, tmp_path: Path) -> Iterator[tuple[Workbench, Path]]:
    folder = tmp_path / "calc"
    folder.mkdir()
    with Workbench(config=config) as bench:
        bench.runtime.workspaces.add(name="Synthetic site moments", path=folder, workspace_id="sample")
        yield bench, folder


def test_site_magnetization_pages_share_latest_group_and_source(
    calculation: tuple[Workbench, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    bench, folder = calculation
    (folder / "OUTCAR").write_bytes((
        _HEADER + " Euler angles ALPHA= 0.7853982 BETA= 0.9553166\n"
        + _ITERATION + _GROUP.replace("1.5", "2.5") + _GROUP
    ).encode().replace(b"\n", b"\r"))
    (folder / "POTCAR").touch()
    (folder / "vasprun.xml").touch()
    (folder / "POSCAR").touch()
    opened = Path.open

    def open_source(path: Path, *args, **kwargs):
        if path.parent == folder:
            assert path.name == "OUTCAR"
        return opened(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_source)
    params = {"workspace_id": "sample", "view": "site_magnetization", "limit": 1}
    first = bench.call("vasp.read_electronic_context", **params)
    assert first.status.value == "ok", first.errors
    assert first.data["rows"] == [{"site_index": 1, "magnetization_vector_muB": [0.1, 0.2, 1.5]}]
    assert first.data["total_rows"] == 2 and first.data["next_offset"] == 1
    assert first.data["units"] == {"magnetization_vector_muB": "muB/site"}
    assert first.data["magnetization_vector_basis"] == "vasp_spinor"
    assert first.data["spin_axis_euler_angles_rad"] == {"alpha": 0.7853982, "beta": 0.9553166}
    raw = (folder / "OUTCAR").read_bytes()
    assert first.data["source_files"] == [{
        "role": "OUTCAR", "relative_path": "OUTCAR", "size_bytes": len(raw), "sha256": sha256(raw).hexdigest(),
    }]
    second = bench.call("vasp.read_electronic_context", **params, offset=1, expected_id=first.data["dataset_id"])
    assert second.status.value == "ok", second.errors
    assert second.data["next_offset"] is None
    assert second.data["rows"] == [{"site_index": 2, "magnetization_vector_muB": [-0.1, -0.2, -1.5]}]
    for field in ("dataset_id", "units", "magnetization_vector_basis", "spin_axis_euler_angles_rad", "source_files"):
        assert second.data[field] == first.data[field]
    (folder / "OUTCAR").write_bytes(raw + b"\r additional diagnostics\r\n")
    changed = bench.call("vasp.read_electronic_context", **params, offset=1, expected_id=first.data["dataset_id"])
    assert changed.errors[0].details["reason"] == "source_changed"


def test_site_magnetization_accepts_one_ion_without_aggregate_row(
    calculation: tuple[Workbench, Path],
) -> None:
    bench, folder = calculation
    (folder / "OUTCAR").write_text(
        _HEADER.replace("NIONS = 2", "NIONS = 1") + _ITERATION
        + _table("x", "0") + _table("y", "0.3") + _table("z", "-0.7"), encoding="utf-8",
    )
    result = bench.call("vasp.read_electronic_context", workspace_id="sample", view="site_magnetization")
    assert result.status.value == "ok", result.errors
    assert result.data["rows"] == [{"site_index": 1, "magnetization_vector_muB": [0.0, 0.3, -0.7]}]
    assert result.data["spin_axis_euler_angles_rad"] is None


@pytest.mark.parametrize(
    ("suffix", "reason"),
    [
        (_ITERATION + _X + _Z, "shape_mismatch"),
        (_ITERATION + _X + _Y.replace("0.2", "nan", 1) + _Z, "non_finite"),
        (_ITERATION + _X + _Y.replace("s tot", "p tot") + _Z, "shape_mismatch"),
        (_ITERATION + _X + _Y.replace(" 2 0", " 1 0") + _Z, "shape_mismatch"),
        (_ITERATION + _GROUP.rsplit("tot 0 0", 1)[0], "shape_mismatch"),
        (_ITERATION + _X + "\n total charge\n" + _Y + _Z, "shape_mismatch"),
        (_ITERATION + _X + " independent block\n" + _Y + _Z, "shape_mismatch"),
        (_ITERATION + _X + _Y + _X + _Z, "shape_mismatch"),
        (_ITERATION + _X + _Y + " vasp.6.4.3\n" + _Z, "shape_mismatch"),
        (_ITERATION, "unsupported_layout"),
        (" vasp.6.4.3\n" + _ITERATION, "unsupported_layout"),
        (" vasp.6.4.3\n" + _ITERATION + _GROUP, "shape_mismatch"),
        (" vasp.6.4.3\n NIONS = 2\n ISPIN = 2\n" + _ITERATION + _X, "unsupported_layout"),
        (" NIONS = 4097\n" + _ITERATION + _GROUP, "record_limit"),
    ],
)
def test_site_magnetization_rejects_incomplete_or_unusable_latest_evidence(
    calculation: tuple[Workbench, Path], suffix: str, reason: str,
) -> None:
    bench, folder = calculation
    (folder / "OUTCAR").write_text(_HEADER + _ITERATION + _GROUP + suffix, encoding="utf-8")
    result = bench.call("vasp.read_electronic_context", workspace_id="sample", view="site_magnetization")
    assert result.status.value == "invalid"
    assert result.errors[0].code == "CALCULATION_INVALID"
    assert result.errors[0].details["reason"] == reason


def test_site_magnetization_requires_outcar(calculation: tuple[Workbench, Path]) -> None:
    bench, _ = calculation
    result = bench.call("vasp.read_electronic_context", workspace_id="sample", view="site_magnetization")
    assert result.errors[0].details["reason"] == "missing_source"
