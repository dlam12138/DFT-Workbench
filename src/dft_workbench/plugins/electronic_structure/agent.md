# VASP electronic-structure analysis

Enable `vasp` and `electronic_structure` to analyze DOS, PDOS, line-mode bands,
sampled-path band edges, or a d-band center. Analysis uses only the public
`vasp.read_electronic_context`, `vasp.read_doscar`, `vasp.read_eigenval`, and
`vasp.read_procar` commands. It does not open source files directly or write
outputs.

Use `energy_reference=calculation_fermi` by default. `scf_fermi` requires an
explicit compatible, electronically converged, static regular-grid SCF path.
An execution source (OUTCAR or vasprun.xml) must report a self-consistent
ICHARG mode (0, 1, or 2); an INCAR request alone is not execution evidence.
Missing execution evidence stays unknown, ICHARG values ≥10 and
input/execution conflicts are rejected.
Unknown references remain unknown; do not substitute a directory name or a
caller-provided constant. `band_gap` describes extrema along the sampled path
and does not establish extrema over the full Brillouin zone.

`dos` returns total DOS. Set `kind=pdos` to select elements, one-based sites,
orbital channels, and a grouping. Element and site selections intersect. Parent
`p`/`d` selectors expand to available channels; overlapping parent and child
selectors are invalid. `spin=channels` preserves the source convention and
`spin=sum` adds collinear channels without changing the sign of the down-spin
DOS.

`dos` accepts up to 1,024 rows per page, with a default of 64. The response
budget may reduce the page length. Use the returned `next_offset` and pass
`dataset_id` as `expected_id` when continuing.

`bands` accepts reciprocal line-mode KPOINTS mapped in file order to EIGENVAL.
It retains endpoint duplicates and labels. PROCAR is read only with
`with_projections=true`, and then its state coordinates, energies, occupations,
and weights must align. EIGENVAL uses `[0,1]` full occupation in every channel;
only verified non-spin PROCAR `[0,2]` occupations are divided by two during
alignment. Projection weights are dimensionless.

`band_gap` reports occupancy-classification and thermal-tail counts plus
ISMEAR/SIGMA evidence. It requires consistent occupied-band counts and band
ordering at every k point in each spin channel, plus a current Fermi level that
supports the same full/empty split. Missing or conflicting evidence leaves the
gap and directness unknown. A continuous Fermi crossing remains a path-metal
diagnostic when the sampled states prove it. Electronic convergence that is
`not_converged` or `unknown`, and MD-predicted eigenvalues (`IBRION=0` with
ionic steps), block trusted gap and d-band-center results; raw read-only pages
remain available. Per-k occupied-band counts are summarized with bounded
samples and a `truncated` flag; the complete scalar response is limited to
192 KiB.

`d_band_center` requires a finite, closed energy window inside the sampled DOS
range. The method is `piecewise_linear_moments_v1`; a zero integral, missing d
channels, or negative density returns a null center with a fixed reason. Run
`data_export.export_electronic` to publish selected result tables with an
independent manifest/read-back check.
