"""VASP plugin registration and P0 command handlers."""

from __future__ import annotations

from typing import Any

from ...core.context import PluginContext
from ...core.models import ResultEnvelope
from ...core.registry import CommandRegistry
from .bader import read_bader
from .electronic import read_doscar, read_eigenval, read_electronic_context, read_procar
from .ionic_frames import read_ionic_frames
from .neb import read_neb
from .services import ServiceResult, VaspService
from .stage_handoff import check_stage_handoff
from .static_terms import audit_static_terms
from .structure import read_structure
from .trajectory import read_xdatcar
from .vibrations import read_vibrations

CAPABILITIES = [
    "read_bader",
    "read_ionic_frames",
    "read_xdatcar",
    "read_vibrations",
    "scan_workspace",
    "inspect_calculation",
    "check_convergence",
    "extract_series",
    "compare_calculations",
    "audit_static_terms",
    "read_structure",
    "read_electronic_context",
    "read_doscar",
    "read_eigenval",
    "read_procar",
    "read_neb",
    "check_stage_handoff",
]


def _result(command: str, result: ServiceResult) -> ResultEnvelope:
    return ResultEnvelope(
        command=command,
        status=result.status,
        data=result.data,
        warnings=result.warnings,
    )


def plugin_info(_context: PluginContext, _params: dict[str, Any]) -> dict[str, Any]:
    return {
        "plugin": "vasp",
        "version": "0.1.0",
        "phase": "P3-PR1",  # Legacy identifier. Discover current operations via capabilities.
        "capabilities": list(CAPABILITIES),
        "files": ["OUTCAR", "OSZICAR", "vasprun.xml", "INCAR", "KPOINTS", "POSCAR", "CONTCAR", "DOSCAR", "EIGENVAL", "PROCAR", "XDATCAR", "ACF.dat"],
        "notice": "P0, native electronic, geometry, vibration and trajectory readers are available. Bader requires an existing ACF.dat. No raw charge-density reader is provided.",
    }


def scan_workspace(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    service = VaspService(context)
    return _result(
        "vasp.scan_workspace",
        service.scan(
            workspace_id=params["workspace_id"],
            relative_path=params.get("relative_path", "."),
            max_depth=params.get("max_depth"),
            fingerprint=params.get("fingerprint", "none"),
        ),
    )


def inspect_calculation(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    service = VaspService(context)
    return _result(
        "vasp.inspect_calculation",
        service.inspect(params["workspace_id"], params.get("calculation_path", ".")),
    )


def check_convergence(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    service = VaspService(context)
    return _result(
        "vasp.check_convergence",
        service.check_convergence(params["workspace_id"], params.get("calculation_path", ".")),
    )


def extract_series(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    service = VaspService(context)
    return _result(
        "vasp.extract_series",
        service.extract_series(
            params["workspace_id"],
            params.get("calculation_path", "."),
            params["series_name"],
        ),
    )


def compare_calculations(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    service = VaspService(context)
    return _result(
        "vasp.compare_calculations",
        service.compare(
            params["workspace_id"],
            params["calculation_paths"],
            purpose=params.get("purpose", "settings_audit"),
            energy_quantity=params.get("energy_quantity", "free_energy_TOTEN_eV"),
            scan_protocol=params.get("scan_protocol", "uniform_fixed_fractional"),
        ),
    )


def register(registry: CommandRegistry, context: PluginContext) -> None:
    registry.command(
        "vasp.plugin_info", plugin_info, description="Return VASP plugin metadata and implemented capabilities."
    )
    registry.command(
        "vasp.scan_workspace",
        scan_workspace,
        description="Scan a registered workspace for VASP calculation directories.",
    )
    registry.command(
        "vasp.inspect_calculation", inspect_calculation, description="Read P0 VASP files without modifying them."
    )
    registry.command(
        "vasp.check_convergence",
        check_convergence,
        description="Report electronic, ionic, and completion evidence separately.",
    )
    registry.command("vasp.extract_series", extract_series, description="Extract ionic, SCF, or force-summary series.")
    registry.command(
        "vasp.compare_calculations",
        compare_calculations,
        description="Compare VASP calculations under an explicit scientific purpose and report evidence limits.",
    )
    registry.command("vasp.audit_static_terms", audit_static_terms, description="Audit neutral static energy terms before chemistry checks.")
    registry.command("vasp.read_neb", read_neb, description="Read bounded VASP or VTST CI-NEB path images and forces.")
    registry.command("vasp.read_vibrations", read_vibrations, description="Read OUTCAR vibration modes.")
    registry.command("vasp.read_xdatcar", read_xdatcar, description="Read saved XDATCAR configurations.")
    registry.command("vasp.read_ionic_frames", read_ionic_frames, description="Read bounded OUTCAR ionic frames with energies, forces, stress, convergence, and dirty flags.")
    registry.command("vasp.read_bader", read_bader, description="Read a Bader ACF.dat summary.")
    registry.command("vasp.read_structure", read_structure, description="Read one structure and its direct-coordinate constraints.")
    registry.command("vasp.read_electronic_context", read_electronic_context, description="Read bounded VASP electronic calculation context without touching POTCAR.")
    registry.command("vasp.read_doscar", read_doscar, description="Read bounded total DOS or one site's DOSCAR projection.")
    registry.command("vasp.read_eigenval", read_eigenval, description="Read bounded EIGENVAL band-state records and raw occupations.")
    registry.command("vasp.read_procar", read_procar, description="Read bounded dimensionless PROCAR projection weights.")
    registry.command(
        "vasp.check_stage_handoff",
        check_stage_handoff,
        description="Check read-only VASP relaxation-to-static structure, convergence, and setting evidence.",
    )
    context.log("vasp_plugin_loaded")


__all__ = ["CAPABILITIES", "register"]
