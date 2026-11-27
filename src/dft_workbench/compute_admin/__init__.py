"""Trusted local compute administration.

This package owns the user's ``compute.toml`` profiles, the private approval /
submission ledger, and the local Slurm job workflow. It is deliberately not a
model-facing plugin: the ``compute_jobs`` plugin exposes only offline plan
creation and local status reads. Nothing here is registered with the MCP
server, and importing this package never starts a network operation.

The SSH/SFTP adapter lives in :mod:`dft_workbench.compute_admin.slurm` and is
imported lazily so the offline plugin stays importable without it.
"""

__all__: list[str] = []
