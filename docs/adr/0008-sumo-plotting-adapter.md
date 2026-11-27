# ADR 0008: optional built-in Sumo plotting adapter

- Date: 2026-11-10
- Status: accepted for the user-authorized local workflow change

> 阅读范围说明（2026-11-14）：本文保留 2026-11-10 五图基线决定。后续六操作以及 spin/SOC/noncollinear/hybrid 的 typed routing 由 [ADR 0010](0010-sumo-public-operations.md) 扩展/替代相应范围；下方原阶段的拒绝项/未验收措辞不是当前全部能力。接受证据仍只查 [P0_STATUS](../P0_STATUS.md)，本说明不改写旧决定。

Reuse Sumo 3.0.0 rather than reimplement band/DOS plotting or require Origin.
Add a built-in integration plugin with `sumo.plot` and `sumo.validate`, exposing
bounded flat parameters through the existing Runtime and tools.toml contracts.
Origin remains an independent optional OPJU editing backend.

The main environment does not import heavy plotting dependencies. A locally
configured Python executable runs one fixed packaged worker, with a timeout
shorter than the MCP request timeout. Tool callers cannot select executables,
scripts, style files, code or arbitrary absolute input/output paths. This is an
intentional scoped exception to the initial single-process plugin plan: the
already validated isolated Sumo environment avoids coupling its NumPy/Pymatgen
dependency set to the core or Origin Python environment.

Resolve and hash each input through WorkspaceRegistry; stage only whitelisted
files inside a new output run, disable POTCAR discovery, and remove snapshots
on success/failure. No source writes, remote services, arbitrary plugin loading,
ACL changes or automatic dependency installation are introduced.

All energy axes and exported data use the same explicit zero. Default SCF XML
Fermi energy must agree with OUTCAR to printed precision. Preserve real KPOINTS
labels, folded-cell cautions and incomplete PDOS projections. Reject unsupported
spin/SOC/hybrid cases rather than silently drop channels. Output integrity,
scientific warnings and visual review remain separate concepts.

Initial validation is GaAs VASP 6.5.0 ISPIN=1. No claim is made for phonons,
projected bands, host-client acceptance, or new raw DOSCAR/PROCAR/EIGENVAL parsers.
