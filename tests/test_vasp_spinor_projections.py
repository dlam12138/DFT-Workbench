from collections.abc import Iterator
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from dft_workbench import Workbench
from dft_workbench.core.config import Config

_COMMAND = "vasp.read_electronic_context"
_PARAMS = {"workspace_id": "sample", "view": "spinor_projections"}
_ORBITALS = "s py pz px dxy dyz dz2 dxz x2-y2".split()


def _xml() -> str:
    root = ET.fromstring("""<modeling>
      <parameters><separator>
        <i name="LSORBIT">T</i><i name="LNONCOLLINEAR">T</i>
        <i name="LORBIT">11</i><i name="LHFCALC">F</i>
        <i name="NBANDS">2</i><v name="SAXIS">1 1 1</v>
      </separator></parameters>
      <atominfo><atoms>2</atoms></atominfo>
      <kpoints><varray name="kpointlist"><v>0 0 0</v><v>0.5 0 0</v></varray></kpoints>
      <calculation><projected><array /></projected></calculation>
    </modeling>""")
    array = root.find("./calculation/projected/array")
    for dim, label in enumerate(("ion", "band", "kpoint", "spin"), start=1):
        ET.SubElement(array, "dimension", dim=str(dim)).text = label
    for orbital in _ORBITALS:
        ET.SubElement(array, "field").text = orbital
    data = ET.SubElement(array, "set")
    for component, scale in enumerate((1, -1, 0.5, -0.25), start=1):
        block = ET.SubElement(data, "set", comment=f"spin{component}")
        for kpoint in (1, 2):
            kp = ET.SubElement(block, "set", comment=f"kpoint {kpoint}")
            for band in (1, 2):
                state = ET.SubElement(kp, "set", comment=f"band {band}")
                for ion in (1, 2):
                    weight = (4 * (kpoint - 1) + 2 * (band - 1) + ion) / 16
                    ET.SubElement(state, "r").text = " ".join(str(scale * (weight + m / 128)) for m in range(9))
    return ET.tostring(root, encoding="unicode")


@pytest.fixture
def calculation(config: Config, tmp_path: Path) -> Iterator[tuple[Workbench, Path]]:
    folder = tmp_path / "calc"
    folder.mkdir()
    path = folder / "vasprun.xml"
    path.write_text(_xml(), encoding="utf-8")
    with Workbench(config=config) as bench:
        bench.runtime.workspaces.add(name="Synthetic spinor projections", path=folder, workspace_id="sample")
        yield bench, path


def test_spinor_projections_page_signed_values_with_only_xml(
    calculation: tuple[Workbench, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    bench, path = calculation
    for name in ("OUTCAR", "INCAR", "POTCAR", "WAVECAR", "CHGCAR"):
        path.with_name(name).touch()
    opened = Path.open

    def open_source(candidate: Path, *args, **kwargs):
        if candidate.parent == path.parent:
            assert candidate == path
        return opened(candidate, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_source)
    first = bench.call(_COMMAND, **_PARAMS, limit=3)
    assert first.status.value == "ok", first.errors
    data = first.data
    assert data["total_rows"] == 8 and data["next_offset"] == 3
    assert data["dimensions"] == {"kpoints": 2, "bands": 2, "sites": 2}
    assert data["component_order"] == ["weight", "x", "y", "z"]
    assert data["projection_basis"] == "vasp_spinor"
    assert data["saxis"] == [1.0, 1.0, 1.0] and data["spin_orbit_coupling"] is True
    assert data["units"] == {"orbital_projections": "dimensionless"}
    assert data["rows"][0]["orbital_projections"]["s"] == [0.0625, -0.0625, 0.03125, -0.015625]
    assert data["rows"][0]["orbital_projections"]["px"] == [0.0859375, -0.0859375, 0.04296875, -0.021484375]
    raw = path.read_bytes()
    assert data["source_files"] == [{
        "role": "vasprun.xml", "relative_path": "vasprun.xml", "size_bytes": len(raw), "sha256": sha256(raw).hexdigest(),
    }]

    continuation = {"offset": data["next_offset"], "expected_id": data["dataset_id"]}
    second = bench.call(_COMMAND, **_PARAMS, **continuation)
    assert second.status.value == "ok", second.errors
    assert second.data["source_files"] == data["source_files"] and second.data["next_offset"] is None
    rows = data["rows"] + second.data["rows"]
    assert [(r["k_index"], r["band_index"], r["site_index"]) for r in rows] == [
        (kpoint, band, site) for kpoint in (1, 2) for band in (1, 2) for site in (1, 2)
    ]
    assert rows[-1]["orbital_projections"]["x2-y2"] == [0.5625, -0.5625, 0.28125, -0.140625]
    path.write_bytes(raw + b"\n")
    changed = bench.call(_COMMAND, **_PARAMS, **continuation)
    assert changed.errors[0].details["reason"] == "source_changed"


def test_spinor_projections_noncollinear_without_spin_orbit(calculation: tuple[Workbench, Path]) -> None:
    bench, path = calculation
    path.write_text(_xml().replace('name="LSORBIT">T', 'name="LSORBIT">F'), encoding="utf-8")
    result = bench.call(_COMMAND, **_PARAMS)
    assert result.status.value == "ok", result.errors
    assert result.data["spin_orbit_coupling"] is False


def test_spinor_projections_require_xml(calculation: tuple[Workbench, Path]) -> None:
    bench, path = calculation
    (path.parent / "empty").mkdir()
    result = bench.call(_COMMAND, **_PARAMS, calculation_path="empty")
    assert result.errors[0].details["reason"] == "missing_source"


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        ('<v name="SAXIS">1 1 1</v>', "", "unsupported_layout"),
        ('name="SAXIS">1 1 1', 'name="SAXIS">0 0 0', "unsupported_layout"),
        ('name="LNONCOLLINEAR">T', 'name="LNONCOLLINEAR">F', "unsupported_layout"),
        ('name="LHFCALC">F', 'name="LHFCALC">T', "unsupported_layout"),
        ('name="NBANDS">2', 'name="NBANDS">8193', "record_limit"),
        ("<v>0.5 0 0</v>", "", "shape_mismatch"),
        ("<field>px</field>", "<field>py</field>", "unsupported_layout"),
        ('comment="spin4"', 'comment="spin3"', "shape_mismatch"),
        ("-0.140625</r>", "nan</r>", "non_finite"),
        ("-0.140625</r>", "</r>", "shape_mismatch"),
        ("0.0625 0.0703125", "-0.0625 0.0703125", "shape_mismatch"),
        ("</calculation>", "<projected_kpoints_opt /></calculation>", "unsupported_layout"),
        ("</modeling>", "<calculation /></modeling>", "unsupported_layout"),
        ("</modeling>", "<unfinished></modeling>", "shape_mismatch"),
    ],
)
def test_spinor_projections_verify_layout_and_tail_on_the_first_page(
    calculation: tuple[Workbench, Path], old: str, new: str, reason: str,
) -> None:
    bench, path = calculation
    xml = path.read_text(encoding="utf-8")
    assert old in xml
    path.write_text(xml.replace(old, new, 1), encoding="utf-8")
    result = bench.call(_COMMAND, **_PARAMS, limit=1)
    assert result.status.value == "invalid"
    assert result.errors[0].code == "CALCULATION_INVALID"
    assert result.errors[0].details["reason"] == reason
