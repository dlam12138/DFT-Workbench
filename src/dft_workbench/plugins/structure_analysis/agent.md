# Structure analysis

Enable `vasp` and `structure_analysis`. Static geometry uses `vasp.read_structure`
for the requested POSCAR or CONTCAR. Trajectories use `vasp.read_xdatcar`.
Both require reliable element labels. Site numbers follow file order, starting at 1.

- `structure_analysis.distance` measures the shortest separation from site A to
  site B unless you request a specific integer image of B. Use a nonzero image
  to measure a periodic repeat of the same site.
- `structure_analysis.neighbors` counts all images within a caller-chosen radius
  in angstrom, including periodic repeats of the center. Only the center at
  image zero is excluded. The count describes a geometric shell. It cannot
  establish chemical bond order. Review the cutoff and nearest distance.
- `structure_analysis.relaxation` compares POSCAR to CONTCAR in the same
  calculation. Check the site order, especially for exchanges of like atoms.
  Displacements remove homogeneous cell deformation and use the final lattice.
  Selective dynamics flags apply to direct coordinates. Review `constraints`,
  including violated components and changed flags. This endpoint comparison
  cannot establish a trajectory or scientific convergence.
  Set `check_site_order=true` to compare the minimum-RMS assignment of like
  elements. Inspect `site_order_check.outcome` and `geometric_final_site`.
  Tied elements have no assigned site numbers. A smaller RMS can also reflect
  real motion. Keep the file-order displacements and constraints and inspect
  saved frames before interpreting a possible exchange.

- `structure_analysis.trajectory` measures saved-frame steps after removing uniform strain.
  Optionally specify `pair` for two site indices to track their separation. Check file order,
  frame spacing and boundary crossings. Minimum images may miss large steps. Unwrapped
  mean squared displacement stops at the first cell change or tied step direction.
  For explicit restarts, pass 2–16 distinct `segment_paths` (cannot combine with non-root
  `calculation_path`); segments are checked for identical full ordered species and linked as
  `trajectory-2`, with optional `seam_overlap_tolerance_a` (default `0.0001` A) and
  `deduplicate_overlap=true` (drops only verified `overlap_duplicate` boundary frames).
  Set `check_site_exchange=true` to compare every consecutive saved step and endpoints with
  exact like-element assignment (`site_exchange_check`).
  No time step, diffusion coefficient or convergence is inferred.

- Use `structure_analysis.bader_sites` only if the source structure, length unit
  and density kind are known independently. It consumes `vasp.read_bader` and
  `vasp.read_structure` for files in the same folder. Check `blocking_reasons`
  before reporting site or element integrals. No charge transfer, oxidation state,
  density provenance or grid accuracy is established.

Choose `periodic_axes` from `abc` (default), `ab`, `ac`, `bc`, `a`, `b`, `c`,
or `none` according to the lattice, slab and vacuum directions. For pages,
repeat the selection with `offset=next_offset` and `expected_id=dataset_id`.
A changed identity requires starting over. Keep source hashes with the result.
