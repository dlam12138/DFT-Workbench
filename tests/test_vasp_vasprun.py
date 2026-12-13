from __future__ import annotations

import os
from pathlib import Path

from pymatgen.core import Lattice, Structure

from dft_workbench.plugins.vasp.parser.vasprun import parse_vasprun


class FakeVasprun:
    def __init__(self, *_args, **_kwargs) -> None:
        self.structures = [
            Structure(Lattice.cubic(5.43), ["Si", "Si"], [[0, 0, 0], [0.25, 0.25, 0.25]])
        ]
        self.final_energy = -10.5
        self.converged_electronic = True
        self.converged_ionic = False
        self.run_type = "relax"
        self.is_spin = False
        self.parameters = {"ENCUT": 400, "NSW": 10}
        self.ionic_steps = [
            {"e_fr_energy": -10.0, "e_wo_entrp": -10.0, "e_0_energy": -10.0},
            {"e_fr_energy": -10.5, "e_wo_entrp": -10.4, "e_0_energy": -10.5},
        ]


def test_parse_vasprun_serializes_summary(monkeypatch) -> None:
    monkeypatch.setattr("pymatgen.io.vasp.outputs.Vasprun", FakeVasprun)
    result = parse_vasprun(Path("vasprun.xml"))
    assert result["status"] == "ok"
    assert result["final_energy_eV"] == -10.5
    assert result["converged_electronic"] is True
    assert result["converged_ionic"] is False
    assert result["structures"][0]["formula"] == "Si2"
    assert result["ionic_step_count"] == 2
    assert result["ionic_steps"][1]["free_energy_TOTEN_eV"] == -10.5
    assert result["ionic_steps"][1]["energy_sigma_to_zero_eV"] == -10.5


def test_parse_vasprun_from_minimal_xml() -> None:
    result = parse_vasprun(Path(__file__).parent / "vasprun_min.xml")
    assert result["status"] == "ok"
    assert result["final_energy_eV"] == -10.1
    assert result["parameters"]["ENCUT"] == 400.0
    assert result["structures"][0]["formula"] == "Si2"
    assert result["ionic_steps"][0]["energy_without_entropy_eV"] == -10.0


def test_parse_vasprun_degrades_on_parser_failure(monkeypatch) -> None:
    class BrokenVasprun:
        def __init__(self, *_args, **_kwargs) -> None:
            raise ValueError("bad xml")

    monkeypatch.setattr("pymatgen.io.vasp.outputs.Vasprun", BrokenVasprun)
    result = parse_vasprun(Path("vasprun.xml"))
    assert result["status"] == "partial"
    assert result["structures"] == []
    assert any("could not be parsed" in warning for warning in result["warnings"])


def test_broken_parameter_does_not_probe_companion_files(tmp_path, monkeypatch) -> None:
    template = Path(__file__).with_name("vasprun_min.xml").read_text(encoding="utf-8")
    path = tmp_path / "vasprun.xml"
    path.write_text(template.replace(
        "</incar>", '<separator name="group"><v name="MAGMOM">1 ****</v></separator></incar>'
    ), encoding="utf-8")
    (tmp_path / "stale-INCAR").write_text("MAGMOM = 1 2", encoding="utf-8")
    probes = []
    original = os.listdir

    def watch(directory):
        if Path(directory) == tmp_path:
            probes.append(directory)
        return original(directory)

    monkeypatch.setattr(os, "listdir", watch)
    result = parse_vasprun(path)
    assert not probes
    assert result["status"] == "partial"
    assert "parameters" not in result


def test_vector_parser_restores_actual_xml_filename(tmp_path) -> None:
    template = Path(__file__).with_name("vasprun_min.xml").read_text(encoding="utf-8")
    path = tmp_path / "vasprun.xml"
    path.write_text(template.replace(
        "</parameters>", '<separator name="spin"><v name="MAGMOM">1 2</v></separator></parameters>'
    ), encoding="utf-8")
    result = parse_vasprun(path)
    assert result["status"] == "ok"
    assert result["parameters"]["MAGMOM"] == [1.0, 2.0]
    assert result["ionic_step_count"] == 1
