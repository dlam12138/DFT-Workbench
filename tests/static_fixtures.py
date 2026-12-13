"""Small synthetic neutral-cell records for the static chemistry contracts."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

_VALENCE = {"Si": 4, "H": 1, "Mg": 2, "O": 6}


def _xml_tags(values):
    tags = []
    for key, value in values.items():
        kind = {bool: "logical", int: "int", float: "float", str: "string"}[type(value)]
        text = str(value)[0] if kind == "logical" else str(value)
        tags.append(f'<i name="{key}" type="{kind}">{text}</i>')
    return "\n".join(tags)


def static_case(
    root: Path, name: str, species: list[str], energy: float, *, cell=8, mesh="3 3 1",
    shift=0.0, version="6.5.0", variant="", request=None, report=None, coordinates=None,
) -> Path:
    calc = root / name
    calc.mkdir()
    counts = Counter(species)
    n = len(species)
    charges = [_VALENCE[s] for s in counts]
    electrons = sum(_VALENCE[s] for s in species)
    titles = {s: f"PAW_PBE {s}{variant if s == 'Si' else ''} 01Jan2001" for s in counts}
    lattice = [f"{cell} 0 0", f"0 {cell} 0", f"0 0 {cell}"]
    coords = [f"{i / 5 + (shift if i == n - 1 else 0):.6f} 0.1 0.2" for i in range(n)]
    if coordinates is not None:
        assert len(coordinates) == n
        coords = [" ".join(map(str, position)) for position in coordinates]
    count_line = " ".join(map(str, counts.values()))
    pos = "\n".join(["Synthetic", "1", *lattice, " ".join(counts), count_line, "Direct", *coords, ""])
    for filename in ["POSCAR", "CONTCAR"]:
        (calc / filename).write_text(pos, encoding="utf-8")
    (calc / "KPOINTS").write_text(f"Synthetic\n0\nGamma\n{mesh}\n0 0 0\n", encoding="utf-8")
    requested = {
        "ENCUT": 460, "GGA": "PE", "LHFCALC": False, "ALGO": "Normal", "PREC": "Accurate",
        "ISMEAR": 0, "SIGMA": 0.01, "NSW": 0, "IBRION": -1, "EDIFF": 1e-6, **(request or {}),
    }
    (calc / "INCAR").write_text("\n".join(f"{k} = {v}" for k, v in requested.items()) + "\n", encoding="utf-8")
    reported = {
        **requested, "NELECT": float(electrons), "ISPIN": 1, "LSORBIT": False, "LNONCOLLINEAR": False,
        "NUPDOWN": -1.0, "LDAU": False, "ICHARG": 2, "NELM": 60, "LREAL": False, "ADDGRID": True,
        "LASPH": True, "LMAXMIX": 4, "ISIF": 2, "LDIPOL": False, "LUSE_VDW": False, "IVDW": 0,
        "IDIPOL": 0, "EFIELD": 0.0, "I_CONSTRAINED_M": 0, "IALGO": 38, "ENMAX": requested["ENCUT"],
        **(report or {}),
    }
    reported.pop("ENCUT")
    reported.pop("ALGO")
    symbols = "".join(f"<rc><c>{s}</c><c>{list(counts).index(s)+1}</c></rc>" for s in species)
    types = "".join(
        f"<rc><c>{counts[s]}</c><c>{s}</c><c>1</c><c>{_VALENCE[s]}</c><c>{titles[s]}</c></rc>"
        for s in counts
    )
    basis = "".join(f"<v>{v}</v>" for v in lattice)
    positions = "".join(f"<v>{v}</v>" for v in coords)
    geom = f'<crystal><varray name="basis">{basis}</varray></crystal><varray name="positions">{positions}</varray>'
    block = (
        f'<energy><i name="e_fr_energy">{energy - 0.002:.8f}</i>'
        f'<i name="e_wo_entrp">{energy + 0.002:.8f}</i><i name="e_0_energy">{energy:.8f}</i></energy>'
    )
    xml = f"""<modeling>
<generator><i name="program" type="string">vasp</i><i name="version" type="string">{version}</i></generator>
<incar>{_xml_tags(requested)}</incar>
<kpoints><generation param="Gamma"><v name="divisions">{mesh}</v><v name="usershift">0 0 0</v></generation>
<varray name="kpointlist"><v>0 0 0</v></varray><varray name="weights"><v>1</v></varray></kpoints>
<atominfo><atoms>{n}</atoms><types>{len(counts)}</types>
<array name="atoms"><set>{symbols}</set></array><array name="atomtypes"><set>{types}</set></array></atominfo>
<parameters><separator name="electronic">{_xml_tags(reported)}<v name="SAXIS">0 0 1</v></separator></parameters>
<structure name="initialpos">{geom}</structure>
<calculation><scstep>{block}</scstep>{block}<structure>{geom}</structure></calculation>
</modeling>"""
    (calc / "vasprun.xml").write_text(xml, encoding="utf-8")
    meta = "".join(f" VRHFIN ={s}:test\n TITEL = {title}\n ENMAX = 245.0;\n" for s, title in titles.items())
    outcar = f""" vasp.{version}
{meta} NIONS = {n}
 ions per type = {count_line}
 ZVAL = {" ".join(map(str, charges))}
 Iteration 1(1)
 number of electron {electrons:.6f} magnetization
 aborting loop because EDIFF is reached
 FREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)
 free  energy   TOTEN  =      {energy - 0.002:.8f} eV
 energy  without entropy=    {energy + 0.002:.8f}  energy(sigma->0) =    {energy:.8f}
 Elapsed time (sec): 1.0
 General timing and accounting informations for this job:
"""
    (calc / "OUTCAR").write_text(outcar, encoding="utf-8")
    (calc / "OSZICAR").write_text(f" 1 F= {energy - 0.002:.8f} E0= {energy:.8f}\n", encoding="utf-8")
    return calc


def adsorption_fixture(root: Path) -> None:
    static_case(root, "clean", ["Si", "Si"], -10.0)
    static_case(root, "ads", ["Si", "Si", "H"], -14.0)
    static_case(root, "gas", ["H", "H"], -6.0, cell=15, mesh="1 1 1")
