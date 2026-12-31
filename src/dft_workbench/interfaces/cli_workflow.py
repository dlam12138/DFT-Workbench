"""CLI parser and handlers for ``dftw workflow`` deterministic recipes and task board."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from pydantic import ValidationError

from ..core.errors import ErrorCode, WorkbenchError
from ..workflows import (
    DerivedComputeResources,
    DerivedInputsSpec,
    ElectronicBundleSpec,
    JudgmentGate,
    RelaxToStaticSpec,
    ReviewDecision,
    approve_workflow,
    link_compute_run,
    list_workflow_tasks,
    prepare_workflow,
    read_workflow_state,
    reject_workflow,
    review_workflow,
    run_workflow,
    verify_workflow_task,
)


def _add_recipe_options(parser: argparse.ArgumentParser, *, required: bool) -> None:
    parser.add_argument(
        "--recipe",
        choices=("relax_to_static", "electronic_bundle", "derived_inputs"),
        required=required,
        help="Deterministic recipe identifier",
    )
    parser.add_argument("--source-workspace", dest="source_workspace_id", help="Registered source workspace ID")
    parser.add_argument("--require-approval", action="store_true", help="Pause in pending_approval before execution")

    # relax_to_static parameters
    parser.add_argument("--relax-path", help="Relaxation calculation path relative to source workspace")
    parser.add_argument("--static-path", help="Static SCF calculation path relative to source workspace")
    parser.add_argument(
        "--include-structure-relaxation",
        action="store_true",
        help="Also run structure_analysis.relaxation on relax_path",
    )
    parser.add_argument("--periodic-axes", default="abc", help="Periodic lattice axes for structure relaxation")
    parser.add_argument(
        "--constraint-tolerance",
        type=float,
        default=1e-6,
        help="Direct-coordinate tolerance for fixed-component checks",
    )

    # electronic_bundle parameters
    parser.add_argument("--calculation-path", default=".", help="Calculation path relative to source workspace")
    parser.add_argument("--scf-path", help="Compatible static SCF path for scf_fermi")
    parser.add_argument(
        "--energy-reference",
        choices=("file", "calculation_fermi", "scf_fermi"),
        default="calculation_fermi",
        help="Energy zero reference for electronic analysis/export",
    )
    parser.add_argument(
        "--export-dataset",
        dest="export_datasets",
        action="append",
        choices=("dos", "pdos", "bands", "d_band_center_summary"),
        help="Electronic dataset to export (repeatable; defaults to dos)",
    )
    parser.add_argument("--export-format", choices=("csv", "json"), default="csv", help="Export file format")
    parser.add_argument("--include-band-gap", action="store_true", help="Also run electronic_structure.band_gap")
    parser.add_argument(
        "--include-d-band-center",
        action="store_true",
        help="Also run electronic_structure.d_band_center",
    )
    parser.add_argument("--d-band-e-min", type=float, help="Lower integration bound for d-band center")
    parser.add_argument("--d-band-e-max", type=float, help="Upper integration bound for d-band center")
    parser.add_argument("--element", dest="elements", action="append", help="Element selector (repeatable)")
    parser.add_argument("--orbital", dest="orbitals", action="append", help="Orbital selector (repeatable)")
    parser.add_argument(
        "--atom-index",
        dest="atom_indices",
        type=int,
        action="append",
        help="One-based site index selector (repeatable)",
    )
    parser.add_argument("--spin", choices=("channels", "up", "down", "sum"), help="Optional spin selector")
    parser.add_argument(
        "--group-by",
        choices=("selection", "element", "atom", "orbital"),
        help="Optional grouping selector",
    )
    parser.add_argument("--include-sumo-plot", action="store_true", help="Also run a fixed Sumo plotting operation")
    parser.add_argument("--sumo-operation", choices=("dosplot", "bandplot"), help="Fixed Sumo operation")
    parser.add_argument(
        "--sumo-filename",
        dest="sumo_filenames",
        action="append",
        help="Relative input filename for Sumo plotting (repeatable for bandplot)",
    )

    # derived_inputs parameters (ADR 0029, ADR 0035)
    parser.add_argument("--source-path", dest="source_calculation_path", default=".", help="Source structure directory relative to source workspace")
    parser.add_argument("--source-structure", choices=("POSCAR", "CONTCAR"), default=None, help="Source structure filename (defaults to CONTCAR with --source-run-id, else POSCAR)")
    parser.add_argument("--source-run-id", dest="source_run_id", help="Upstream verified local Slurm compute run ID (32 hex chars)")
    parser.add_argument("--allow-unconverged-source", action="store_true", default=False, help="Allow chaining from an unconverged upstream run (emits advisory + diagnosis gate)")
    parser.add_argument("--calc-type", dest="calculation_type", choices=("static", "relax", "cell_relax", "dos", "freq"), default="static", help="Derived calculation template")
    parser.add_argument("--scan-mode", choices=("single", "encut", "kmesh", "lattice"), default="single", help="Derived parameter scan mode")
    parser.add_argument("--potcar-alias", dest="potcar_aliases", action="append", help="Element to site POTCAR alias mapping ELEMENT=ALIAS (repeatable)")
    parser.add_argument("--encut", dest="encut_ev", type=float, help="Plane-wave cutoff ENCUT in eV")
    parser.add_argument("--encut-values", dest="encut_values_raw", help="Comma-separated strictly increasing ENCUT values in eV")
    parser.add_argument("--kmesh", dest="kmesh_raw", help="K-point mesh formatted as N1xN2xN3 or N1,N2,N3")
    parser.add_argument("--kmesh-values", dest="kmesh_values_raw", action="append", help="K-point scan mesh N1xN2xN3 (repeatable)")
    parser.add_argument("--kmesh-scheme", choices=("Gamma", "Monkhorst-Pack"), default="Gamma", help="KPOINTS mesh centering scheme")
    parser.add_argument("--kmesh-shift", dest="kmesh_shift_raw", help="Comma-separated 3-component k-mesh shift")
    parser.add_argument("--lattice-scales", dest="lattice_scales_raw", help="Comma-separated strictly increasing lattice scale factors")
    parser.add_argument("--ediff", type=float, help="Electronic convergence EDIFF in eV")
    parser.add_argument("--ismear", type=int, choices=(-5, -1, 0, 1, 2), help="Brillouin-zone smearing ISMEAR")
    parser.add_argument("--sigma", type=float, help="Smearing width SIGMA in eV")
    parser.add_argument("--ispin", type=int, choices=(1, 2), help="Spin polarization ISPIN")
    parser.add_argument("--magmom", dest="magmom_raw", help="Per-site initial MAGMOM values (comma/space-separated floats or N*val RLE)")
    parser.add_argument("--nupdown", type=float, help="Spin difference NUPDOWN (-1 or non-negative integer)")
    parser.add_argument("--nelm", type=int, help="Maximum SCF iterations NELM")
    parser.add_argument("--prec", choices=("Normal", "Accurate"), help="Precision mode PREC")
    parser.add_argument("--lreal", choices=("False", "Auto"), help="Projection mode LREAL")
    parser.add_argument("--algo", choices=("Normal", "Fast", "All", "Damped"), help="Electronic minimization ALGO")
    parser.add_argument("--gga", choices=("PE", "RP", "PS"), help="Semilocal functional GGA")
    parser.add_argument("--ivdw", type=int, choices=(10, 11, 12, 202), help="Dispersion correction IVDW")
    parser.add_argument("--ldipol", action=argparse.BooleanOptionalAction, default=None, help="Enable/disable electrostatic dipole correction LDIPOL")
    parser.add_argument("--idipol", type=int, choices=(1, 2, 3, 4), help="Dipole correction axis IDIPOL")
    parser.add_argument("--dipol", dest="dipol_raw", help="Comma-separated 3-component fractional DIPOL center")
    parser.add_argument("--nsw", type=int, help="Maximum ionic steps NSW")
    parser.add_argument("--ibrion", type=int, choices=(-1, 1, 2, 5), help="Ionic algorithm IBRION")
    parser.add_argument("--isif", type=int, choices=(2, 3), help="Relaxation degrees of freedom ISIF")
    parser.add_argument("--ediffg", type=float, help="Ionic convergence threshold EDIFFG")
    parser.add_argument("--nfree", type=int, choices=(2, 4), help="Finite-difference displacement count NFREE for freq")
    parser.add_argument("--potim", type=float, help="Finite-difference displacement step POTIM (Angstrom) for freq")
    parser.add_argument("--lorbit", type=int, choices=(10, 11), help="Projection output mode LORBIT")
    parser.add_argument("--nedos", type=int, help="DOS energy grid count NEDOS")
    parser.add_argument("--lwave", action="store_true", default=None, help="Set LWAVE = .TRUE.")
    parser.add_argument("--lcharg", action="store_true", default=None, help="Set LCHARG = .TRUE.")
    parser.add_argument("--ncore", type=int, help="MPI band group factor NCORE")
    parser.add_argument("--compute-profile", dest="compute_profile_id", help="Optional compute.toml profile alias for offline run.sh preview")
    parser.add_argument("--nodes", type=int, help="Slurm preview node count")
    parser.add_argument("--mpi-ranks", type=int, help="Slurm preview total MPI ranks")
    parser.add_argument("--threads-per-rank", type=int, help="Slurm preview OpenMP threads per rank")
    parser.add_argument("--memory-mib-per-node", type=int, help="Slurm preview memory per node in MiB")
    parser.add_argument("--walltime-min", type=int, help="Slurm preview walltime in minutes")
    parser.add_argument("--rationale-note", help="Optional human-readable note stored in input manifests")


def register_workflow_parser(groups: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the trusted local ``dftw workflow`` subcommand group."""
    workflow = groups.add_parser("workflow", help="Trusted local deterministic workflows and task board")
    commands = workflow.add_subparsers(dest="workflow_command", required=True)

    prepare = commands.add_parser("prepare", help="Create a frozen workflow recipe specification")
    prepare.add_argument("workspace_id")
    prepare.add_argument("--task", required=True, dest="task_name")
    _add_recipe_options(prepare, required=True)
    prepare.set_defaults(func=_cmd_workflow_prepare)

    approve = commands.add_parser("approve", help="Approve a workflow paused at pending_approval")
    approve.add_argument("workspace_id")
    approve.add_argument("--task", required=True, dest="task_name")
    approve.add_argument("--spec-sha256", dest="spec_sha256", help="Exact SHA-256 digest of recipe/spec.json")
    approve.add_argument("--reason", help="Optional approval note")
    approve.set_defaults(func=_cmd_workflow_approve)

    reject = commands.add_parser("reject", help="Reject a workflow task")
    reject.add_argument("workspace_id")
    reject.add_argument("--task", required=True, dest="task_name")
    reject.add_argument("--reason", required=True, help="Reason for rejection")
    reject.set_defaults(func=_cmd_workflow_reject)

    run = commands.add_parser("run", help="Run or resume a deterministic workflow recipe")
    run.add_argument("workspace_id")
    run.add_argument("--task", required=True, dest="task_name")
    run.add_argument("--resume", action="store_true", help="Reuse verified completed steps on retry")
    _add_recipe_options(run, required=False)
    run.set_defaults(func=_cmd_workflow_run)

    review = commands.add_parser("review", help="Record a judgment-gate review decision")
    review.add_argument("workspace_id")
    review.add_argument("--task", required=True, dest="task_name")
    review.add_argument("--gate", required=True, choices=("visual_review", "diagnosis", "input_review"))
    review.add_argument(
        "--decision",
        required=True,
        choices=("approved", "approved_with_caveats", "rejected"),
    )
    review.add_argument("--note", required=True, help="Review note recorded on the task board")
    review.add_argument("--manifest-sha256", dest="manifest_sha256", help="Expected recipe manifest SHA-256")
    review.set_defaults(func=_cmd_workflow_review)

    link_run = commands.add_parser("link-run", help="Link an offline-verified Slurm compute run archive")
    link_run.add_argument("workspace_id")
    link_run.add_argument("--task", required=True, dest="task_name")
    link_run.add_argument("--run-id", required=True, dest="run_id")
    link_run.set_defaults(func=_cmd_workflow_link_run)

    status = commands.add_parser("status", help="Show workflow task board state")
    status.add_argument("workspace_id")
    status.add_argument("--task", required=True, dest="task_name")
    status.set_defaults(func=_cmd_workflow_status)

    listing = commands.add_parser("list", help="List workflow tasks under a workspace runs partition")
    listing.add_argument("workspace_id")
    listing.set_defaults(func=_cmd_workflow_list)

    verify = commands.add_parser("verify", help="Independently verify task board hashes and manifests")
    verify.add_argument("workspace_id")
    verify.add_argument("--task", required=True, dest="task_name")
    verify.add_argument(
        "--verify-exports",
        action="store_true",
        help="Also validate recorded data_export and Sumo manifests",
    )
    verify.set_defaults(func=_cmd_workflow_verify)


def _parse_potcar_aliases(entries: list[str] | None) -> dict[str, str]:
    if not entries:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "derived_inputs requires at least one --potcar-alias ELEMENT=ALIAS.")
    aliases: dict[str, str] = {}
    for entry in entries:
        if "=" not in entry:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Each --potcar-alias must use ELEMENT=ALIAS format.")
        element, alias = entry.split("=", 1)
        element = element.strip()
        alias = alias.strip()
        if element in aliases:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Duplicate --potcar-alias for element {element}.")
        aliases[element] = alias
    return aliases


def _parse_float_csv(raw: str | None, label: str) -> list[float] | None:
    if raw is None:
        return None
    parts = [item.strip() for item in raw.split(",") if item.strip()]
    if not parts:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"{label} must contain numeric values.")
    try:
        return [float(item) for item in parts]
    except ValueError:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"{label} contains a non-numeric value.") from None


def _parse_magmom_arg(raw: str | None) -> list[float] | None:
    if raw is None:
        return None
    import re

    tokens = [item for item in raw.replace(",", " ").split() if item]
    if not tokens:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "--magmom must contain numeric or N*val entries.")
    expanded: list[float] = []
    for token in tokens:
        if "*" in token:
            parts = token.split("*")
            if len(parts) != 2 or re.fullmatch(r"[0-9]+", parts[0]) is None:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Malformed --magmom RLE token: {token!r}.")
            count = int(parts[0])
            if not 1 <= count <= 4096:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "--magmom RLE count must be within [1, 4096].")
            val_raw = parts[1]
        else:
            count = 1
            val_raw = token
        try:
            val = float(val_raw)
        except ValueError:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"--magmom contains a non-numeric value: {val_raw!r}.") from None
        if len(expanded) + count > 4096:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "--magmom exceeds maximum length of 4096.")
        expanded.extend([val] * count)
    return expanded


def _parse_kgrid_arg(raw: str, label: str) -> list[int]:
    sep = "x" if "x" in raw.lower() else ","
    parts = [item.strip() for item in raw.lower().split(sep) if item.strip()]
    if len(parts) != 3:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"{label} must be formatted as N1xN2xN3 or N1,N2,N3.")
    try:
        return [int(item) for item in parts]
    except ValueError:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"{label} must contain 3 integers.") from None


def _spec_from_args(args: argparse.Namespace) -> RelaxToStaticSpec | ElectronicBundleSpec | DerivedInputsSpec:
    if args.recipe is None:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "--recipe is required.")
    try:
        if args.recipe == "derived_inputs":
            resource_fields = (
                args.nodes,
                args.mpi_ranks,
                args.threads_per_rank,
                args.memory_mib_per_node,
                args.walltime_min,
            )
            compute_resources = None
            if any(value is not None for value in resource_fields):
                if any(value is None for value in resource_fields):
                    raise WorkbenchError(
                        ErrorCode.ARGUMENT_INVALID,
                        "Slurm preview requires all of --nodes, --mpi-ranks, --threads-per-rank, --memory-mib-per-node, and --walltime-min.",
                    )
                compute_resources = DerivedComputeResources(
                    nodes=args.nodes,
                    mpi_ranks=args.mpi_ranks,
                    threads_per_rank=args.threads_per_rank,
                    memory_mib_per_node=args.memory_mib_per_node,
                    walltime_min=args.walltime_min,
                )
            source_structure = args.source_structure
            if source_structure is None:
                source_structure = "CONTCAR" if args.source_run_id is not None else "POSCAR"
            kwargs: dict[str, Any] = {
                "workspace_id": args.workspace_id,
                "task_name": args.task_name,
                "source_workspace_id": args.source_workspace_id,
                "source_calculation_path": args.source_calculation_path,
                "source_structure": source_structure,
                "source_run_id": args.source_run_id,
                "calculation_type": args.calculation_type,
                "scan_mode": args.scan_mode,
                "potcar_aliases": _parse_potcar_aliases(args.potcar_aliases),
                "encut_ev": args.encut_ev,
                "encut_values_ev": _parse_float_csv(args.encut_values_raw, "--encut-values"),
                "kmesh": _parse_kgrid_arg(args.kmesh_raw, "--kmesh") if args.kmesh_raw is not None else None,
                "kmesh_values": (
                    [_parse_kgrid_arg(item, "--kmesh-values") for item in args.kmesh_values_raw]
                    if args.kmesh_values_raw is not None
                    else None
                ),
                "kmesh_scheme": args.kmesh_scheme,
                "lattice_scales": _parse_float_csv(args.lattice_scales_raw, "--lattice-scales"),
                "compute_profile_id": args.compute_profile_id,
                "compute_resources": compute_resources,
                "rationale_note": args.rationale_note,
            }
            if args.allow_unconverged_source:
                kwargs["require_source_converged"] = False
            if args.kmesh_shift_raw is not None:
                kwargs["kmesh_shift"] = _parse_float_csv(args.kmesh_shift_raw, "--kmesh-shift")
            if args.dipol_raw is not None:
                kwargs["dipol"] = _parse_float_csv(args.dipol_raw, "--dipol")
            if args.magmom_raw is not None:
                kwargs["magmom"] = _parse_magmom_arg(args.magmom_raw)
            for name in (
                "ediff",
                "ismear",
                "sigma",
                "ispin",
                "nupdown",
                "nelm",
                "prec",
                "lreal",
                "algo",
                "gga",
                "ivdw",
                "ldipol",
                "idipol",
                "nsw",
                "ibrion",
                "isif",
                "ediffg",
                "nfree",
                "potim",
                "lorbit",
                "nedos",
                "lwave",
                "lcharg",
                "ncore",
            ):
                val = getattr(args, name)
                if val is not None:
                    kwargs[name] = val
            return DerivedInputsSpec(**kwargs)
        if args.recipe == "relax_to_static":
            if not args.relax_path or not args.static_path:
                raise WorkbenchError(
                    ErrorCode.ARGUMENT_INVALID,
                    "relax_to_static requires --relax-path and --static-path.",
                )
            return RelaxToStaticSpec(
                workspace_id=args.workspace_id,
                task_name=args.task_name,
                source_workspace_id=args.source_workspace_id,
                relax_path=args.relax_path,
                static_path=args.static_path,
                include_structure_relaxation=args.include_structure_relaxation,
                periodic_axes=args.periodic_axes,
                constraint_tolerance=args.constraint_tolerance,
                require_approval=args.require_approval,
            )
        return ElectronicBundleSpec(
            workspace_id=args.workspace_id,
            task_name=args.task_name,
            source_workspace_id=args.source_workspace_id,
            calculation_path=args.calculation_path,
            scf_path=args.scf_path,
            energy_reference=args.energy_reference,
            export_datasets=args.export_datasets or ["dos"],
            export_format=args.export_format,
            include_band_gap=args.include_band_gap,
            include_d_band_center=args.include_d_band_center,
            d_band_e_min=args.d_band_e_min,
            d_band_e_max=args.d_band_e_max,
            elements=args.elements,
            orbitals=args.orbitals,
            atom_indices=args.atom_indices,
            spin=args.spin,
            group_by=args.group_by,
            include_sumo_plot=args.include_sumo_plot,
            sumo_operation=args.sumo_operation,
            sumo_filenames=args.sumo_filenames,
            require_approval=args.require_approval,
        )
    except ValidationError as exc:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Invalid workflow specification: {exc.error_count()} error(s).") from None


def _emit(payload: dict[str, Any], *, as_json: bool, summary: str) -> None:
    from . import cli

    if as_json:
        print(cli._json_dump(payload))
    else:
        print(summary)


def _cmd_workflow_prepare(args: argparse.Namespace) -> int:
    from . import cli

    result = prepare_workflow(cli._config(args), spec=_spec_from_args(args))
    _emit(
        result,
        as_json=args.as_json,
        summary=(
            f"Prepared workflow {result['task_name']} ({result['recipe_name']} v{result['recipe_version']})\n"
            f"  state: {result['state']}\n"
            f"  spec_sha256: {result['spec_sha256']}"
        ),
    )
    return 0


def _cmd_workflow_approve(args: argparse.Namespace) -> int:
    from . import cli

    config = cli._config(args)
    state = read_workflow_state(config, args.workspace_id, args.task_name)
    expected_sha = args.spec_sha256
    if expected_sha is None:
        print("Workflow approval preview", file=sys.stderr)
        print(f"  workspace_id: {state.workspace_id}", file=sys.stderr)
        print(f"  task_name: {state.task_name}", file=sys.stderr)
        print(f"  recipe: {state.recipe_name} v{state.recipe_version}", file=sys.stderr)
        print(f"  spec_sha256: {state.spec_sha256}", file=sys.stderr)
        if not sys.stdin.isatty():
            raise WorkbenchError(
                ErrorCode.WORKFLOW_APPROVAL_REQUIRED,
                "Non-interactive approval requires --spec-sha256.",
            )
        try:
            entered = input("Type exact task name to approve: ").strip()
        except EOFError:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_APPROVAL_REQUIRED,
                "Approval input ended before confirmation.",
            ) from None
        if entered != state.task_name:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_APPROVAL_REQUIRED,
                "Approval confirmation did not match task name.",
            )
        expected_sha = state.spec_sha256
    result = approve_workflow(
        config,
        workspace_id=args.workspace_id,
        task_name=args.task_name,
        expected_spec_sha256=expected_sha,
        reason=args.reason,
    )
    _emit(
        result,
        as_json=args.as_json,
        summary=f"Approved workflow {result['task_name']} (state: {result['state']})",
    )
    return 0


def _cmd_workflow_reject(args: argparse.Namespace) -> int:
    from . import cli

    result = reject_workflow(
        cli._config(args),
        workspace_id=args.workspace_id,
        task_name=args.task_name,
        reason=args.reason,
    )
    _emit(
        result,
        as_json=args.as_json,
        summary=f"Rejected workflow {result['task_name']} (state: {result['state']})",
    )
    return 0


def _cmd_workflow_run(args: argparse.Namespace) -> int:
    from . import cli

    spec = _spec_from_args(args) if args.recipe is not None else None
    result = run_workflow(
        cli._config(args),
        workspace_id=args.workspace_id,
        task_name=args.task_name,
        spec=spec,
        resume=args.resume,
    )
    gates = ", ".join(result["pending_gates"]) or "none"
    _emit(
        result,
        as_json=args.as_json,
        summary=(
            f"Workflow {result['task_name']}: state={result['state']}, "
            f"execution_status={result['execution_status']}, pending_gates={gates}"
        ),
    )
    return 0 if result["ok"] else 1


def _cmd_workflow_review(args: argparse.Namespace) -> int:
    from . import cli

    result = review_workflow(
        cli._config(args),
        workspace_id=args.workspace_id,
        task_name=args.task_name,
        gate=JudgmentGate(args.gate),
        decision=ReviewDecision(args.decision),
        note=args.note,
        expected_manifest_sha256=args.manifest_sha256,
    )
    gates = ", ".join(result["pending_gates"]) or "none"
    _emit(
        result,
        as_json=args.as_json,
        summary=(
            f"Reviewed {args.gate} for {result['task_name']}: "
            f"state={result['state']}, visual_reviewed={result['visual_reviewed']}, pending_gates={gates}"
        ),
    )
    return 0


def _cmd_workflow_link_run(args: argparse.Namespace) -> int:
    from . import cli

    result = link_compute_run(
        cli._config(args),
        workspace_id=args.workspace_id,
        task_name=args.task_name,
        run_id=args.run_id,
    )
    _emit(
        result,
        as_json=args.as_json,
        summary=f"Linked compute run {args.run_id} to workflow {result['task_name']} (state: {result['state']})",
    )
    return 0


def _cmd_workflow_status(args: argparse.Namespace) -> int:
    from . import cli

    state = read_workflow_state(cli._config(args), args.workspace_id, args.task_name)
    payload = state.model_dump(mode="json")
    payload["ok"] = True
    gates = ", ".join(payload["pending_gates"]) or "none"
    _emit(
        payload,
        as_json=args.as_json,
        summary=(
            f"Workflow {payload['task_name']} ({payload['recipe_name']} v{payload['recipe_version']})\n"
            f"  state: {payload['state']}\n"
            f"  execution_status: {payload['execution_status']}\n"
            f"  visual_reviewed: {payload['visual_reviewed']}\n"
            f"  pending_gates: {gates}"
        ),
    )
    return 0


def _cmd_workflow_list(args: argparse.Namespace) -> int:
    from . import cli

    result = list_workflow_tasks(cli._config(args), args.workspace_id)
    if args.as_json:
        print(cli._json_dump(result))
    else:
        for item in result["tasks"]:
            gates = ",".join(item["pending_gates"]) or "none"
            print(
                f"{item['task_name']:<24} {item['recipe_name']:<20} {item['state']:<18} "
                f"status={item['execution_status']} gates={gates}"
            )
    return 0


def _cmd_workflow_verify(args: argparse.Namespace) -> int:
    from . import cli

    result = verify_workflow_task(
        cli._config(args),
        args.workspace_id,
        args.task_name,
        verify_exports=args.verify_exports,
    )
    _emit(
        result,
        as_json=args.as_json,
        summary=(
            f"Verified workflow {result['task_name']}: state={result['state']}, "
            f"events={result['events_verified']}, steps={result['steps_verified']}, "
            f"manifest_files={result['manifest_files_verified']}"
        ),
    )
    return 0
