"""Generate and read back k-point paths."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

from .worker_input_validation import OperationFailure
from .worker_parameters import _kpt_list, _labels, _paths, _spg


def _kgen_readback(code: str, filename: str, output: Path) -> list[dict]:
    generated = []
    if code == "vasp":
        from pymatgen.io.vasp.inputs import Kpoints

        candidates = [item for item in output.rglob("KPOINTS*") if item.is_file()]
        for item in candidates:
            parsed = Kpoints.from_file(str(item))
            if not parsed.kpts or any(not math.isfinite(float(x)) for row in parsed.kpts for x in row):
                raise OperationFailure("PLOT_VERIFICATION_FAILED", "kgen_readback_failed")
            generated.append({"file": item.relative_to(output).as_posix(), "point_count": len(parsed.kpts)})
    elif code == "castep":
        from sumo.io.castep import CastepCell

        candidates = [item for item in output.glob("*.cell") if item.is_file()]
        for item in candidates:
            parsed = CastepCell.from_file(str(item))
            key = "phonon_fine_kpoint_list" if "phonon_fine_kpoint_list" in parsed.blocks else "spectral_kpoint_list"
            block = parsed.blocks.get(key)
            if block is None or not block.values:
                raise OperationFailure("PLOT_VERIFICATION_FAILED", "castep_kgen_readback_failed")
            count = 0
            for row in block.values:
                try:
                    values = [float(value) for value in row[:3]]
                except (TypeError, ValueError):
                    raise OperationFailure("PLOT_VERIFICATION_FAILED", "castep_kgen_readback_failed") from None
                if len(values) != 3 or any(not math.isfinite(value) for value in values):
                    raise OperationFailure("PLOT_VERIFICATION_FAILED", "castep_kgen_readback_failed")
                count += 1
            generated.append({"file": item.relative_to(output).as_posix(), "point_count": count})
    elif code == "questaal":
        extension = Path(filename).name.rsplit(".", 1)[-1]
        expected = output / f"syml.{extension}"
        if expected.is_file():
            text = expected.read_text(encoding="utf-8", errors="strict")
            count = 0
            for line in text.splitlines():
                cells = line.split()
                if not cells:
                    continue
                if len(cells) >= 7 and cells[0].lstrip("+-").isdigit():
                    try:
                        numeric = [float(value) for value in cells[1:7]]
                        samples = int(cells[0])
                    except ValueError:
                        raise OperationFailure("PLOT_VERIFICATION_FAILED", "questaal_kgen_readback_failed") from None
                    if samples < 0 or any(not math.isfinite(value) for value in numeric):
                        raise OperationFailure("PLOT_VERIFICATION_FAILED", "questaal_kgen_readback_failed")
                    count += samples
                else:
                    try:
                        numeric = [float(value) for value in cells]
                    except ValueError:
                        raise OperationFailure("PLOT_VERIFICATION_FAILED", "questaal_kgen_readback_failed") from None
                    if len(numeric) != 3 or any(not math.isfinite(value) for value in numeric):
                        raise OperationFailure("PLOT_VERIFICATION_FAILED", "questaal_kgen_readback_failed")
                    count += 1
            if count:
                generated.append({"file": expected.relative_to(output).as_posix(), "point_count": count})
    return generated


def _questaal_kgen(filename, p, output, path, labels):
    """Use Sumo's path/writer with preprocessing explicitly disabled.

    The public kgen default auto-executes rdfile on PATH for init files and
    misclassifies absolute site filenames. This fixed equivalent avoids both.
    """
    import numpy as np
    from sumo.io.questaal import QuestaalInit, QuestaalSite, write_kpoint_files
    from sumo.symmetry.kpoints import get_path_data

    main = Path(filename)
    if main.name.startswith("site."):
        site = QuestaalSite.from_file(filename)
        structure, alat = site.structure, site.alat
    elif main.name.startswith("init."):
        text = main.read_text(encoding="utf-8")
        if re.search(r"(?im)^\s*[%&]|\b(?:include|rdfile)\b|\$", text):
            raise OperationFailure("CALCULATION_INVALID", "questaal_preprocessing_unsupported")
        try:
            structure = QuestaalInit.from_file(filename, preprocessor=False).structure
        except (ValueError, KeyError, IndexError):
            raise OperationFailure("CALCULATION_INVALID", "questaal_preprocessing_or_structure_unsupported") from None
        alat = None
    else:
        raise OperationFailure("CALCULATION_INVALID", "questaal_structure_filename_invalid")
    if p.get("kpts_per_split") is not None:
        raise OperationFailure("CALCULATION_INVALID", "questaal_split_upstream_unsupported")
    kpath, kpoints, resolved_labels = get_path_data(
        structure, mode=p.get("mode", "bradcrack"), symprec=p.get("symprec", 0.01),
        kpt_list=path, labels=labels, spg=_spg(p.get("spg")), line_density=p.get("density", 60),
        cart_coords=p.get("cart_coords", False))
    if not path and not np.allclose(structure.lattice.matrix, kpath.prim.lattice.matrix):
        QuestaalInit.from_structure(kpath.prim).to_file(str(output / (main.name + "_prim")))
    if p.get("cart_coords", False):
        kpoints = [kpoint / (2 * np.pi) for kpoint in kpoints]
        if alat is not None:
            kpoints = [kpoint * alat * 0.5291772 for kpoint in kpoints]
    write_kpoint_files(filename, kpoints, resolved_labels, make_folders=False,
                      directory=str(output), cart_coords=p.get("cart_coords", False))


def _run_kgen(p, inputs, output):
    from sumo.cli.kgen import kgen

    filename = (_paths(inputs, "filename") or [None])[0]
    if filename is None:
        raise OperationFailure("CALCULATION_INVALID", "structure_file_required")
    code = p.get("code", "vasp")
    if p.get("phonon", False) and code != "castep":
        raise OperationFailure("CALCULATION_INVALID", "phonon_kgen_code_unsupported")
    path = _kpt_list(p.get("kpt_list"))
    labels = _labels(p.get("labels"), path)
    ibzkpt = (_paths(inputs, "ibzkpt") or [None])[0]
    if ibzkpt is not None and code != "vasp":
        raise OperationFailure("CALCULATION_INVALID", "hybrid_ibzkpt_vasp_only")
    split = p.get("kpts_per_split")
    # A large explicit chunk size means one output file and avoids Sumo's
    # interactive input() branch when hybrid data is supplied.
    if ibzkpt is not None and split is None:
        split = 100_000
    if code == "questaal":
        _questaal_kgen(filename, p, output, path, labels)
    else:
        kgen(
            filename=filename,
            code=code,
            directory=str(output),
            make_folders=False,
            symprec=p.get("symprec", 0.01),
            kpts_per_split=split,
            ibzkpt=ibzkpt,
            spg=_spg(p.get("spg")),
            density=p.get("density", 60),
            phonon=p.get("phonon", False),
            mode=p.get("mode", "bradcrack"),
            cart_coords=p.get("cart_coords", False),
            kpt_list=path,
            labels=labels,
        )
    generated = _kgen_readback(code, filename, output)
    if not generated:
        raise OperationFailure("PLOT_VERIFICATION_FAILED", "kgen_output_missing")
    data = {"schema": "dftw.sumo.kgen/1", "code": code, "generated_kpoints": generated, "coordinate_mode": "cartesian" if p.get("cart_coords") and code != "castep" else "reciprocal", "calculation_started": False}
    with (output / "analysis.json").open("x", encoding="utf-8") as handle:
        json.dump(data, handle, allow_nan=False, indent=2)
    return {"api": "sumo.cli.kgen.kgen", "units": {"coordinates": data["coordinate_mode"]}, "energy_zero": None, "safe_adapter": "QuestaalInit(preprocessor=False) + Sumo get_path_data/write_kpoint_files" if code == "questaal" else None}
