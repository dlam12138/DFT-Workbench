# Sumo 3 operation adapter

Call `sumo.capabilities` first when the installed backend or an operation's input formats are unknown. It reports the six fixed upstream APIs, their parameter coverage, accepted calculator codes, local adapter availability and evidence limits. It does not inspect the user's calculation or establish scientific validity.

Choose the operation from the requested output:

| Request | Tool |
|---|---|
| Electronic bands, projections, or a VASP/CASTEP band plus DOS panel | `sumo.bandplot` |
| Total DOS or selected element, orbital, atom and spin DOS | `sumo.dosplot` |
| Phonopy or CASTEP phonon dispersion, optional DOS and safe overlays | `sumo.phonon_bandplot` |
| Optical absorption, loss, dielectric, or refractive-index response | `sumo.optplot` |
| Band gap and parabolic/nonparabolic effective-mass fits | `sumo.bandstats` |
| New electronic or phonon k-point input files | `sumo.kgen` |

Use only declared fields in `tools.toml`. Read [Agent operation guide](../../../../docs/SUMO_AGENT_GUIDE.md) when choosing reference energy, selectors, optical gap sources or per-mode axis limits. `image_formats` requests multiple output formats. `projection_selection`, DOS selectors, custom paths, matrices, colors and style presets have bounded typed conversions. Never add CLI strings, Python code, arbitrary keyword arguments, absolute paths or file-backed styles. `sumo.validate` accepts both legacy `sumo.plot` and typed-operation manifests.

VASP, CASTEP and Questaal availability depends on the operation and its matching companions. Check `sumo.capabilities`, then supply each input as a registered workspace ID plus relative file path. The service stages only guarded files into a new run. Missing optional companion files appear in the manifest. Questaal band plus DOS is unsupported by Sumo 3.0.0 and returns an error. `bandstats.temperature` is not implemented upstream and is not exposed. `kgen` always disables calculation-file copying.

Typed `bandplot` with `dos_file` puts bands on the left and DOS on the right, on a shared vertical energy axis. Read `plot_data.json` for the distance and density units on their respective panels.

The original `sumo.plot` and its five figure types remain available. It retains the locally accepted VASP 6.5.0 GaAs path and routes spin-polarized, SOC, noncollinear and hybrid cases through the fixed typed operations. Routed figures preserve a shared explicit energy reference and emit a legacy-shaped manifest, with warnings that upstream styling/projection behavior differs and scientific interpretation is unassessed.

For a VASP calculation with a separate XML band path, keep the original labeled reciprocal line-mode `KPOINTS_OPT` or `KPOINTS_OPT.gz` next to the XML and supply the regular `KPOINTS`. The adapter checks every path coordinate and uses the separate eigenvalues for `bandplot` and `bandstats`. To plot orbital weights on this path, supply XML from VASP 6.5.0 or newer with a complete `projected_kpoints_opt` table in site- and orbital-resolved order. If the primary Fermi reference crosses a band along a single independent path, `bandstats` can accept the path XML reference when the occupied-band counts and electron count agree. The analysis records both observed references. A sampled crossing at the applicable reference returns `bandstats_metallic_path`. For hybrid bands in the primary XML datasets, supply the matching explicit reciprocal KPOINTS with the positive-weight mesh followed by at least two zero-weight path points.

Adapter fixture runs cover selected VASP, CASTEP and Questaal inputs; these are not independent scientific acceptance. The real-data and host evidence remains limited to the cases in [P0 status](../../../../docs/P0_STATUS.md). Treat `verified`, `numeric_readback`, `scientific_status`, and `visual_reviewed` as separate results. Scientific warnings are not a file failure. Inspect a figure before claiming visual acceptance.

Raw calculations are read-only. Do not access POTCAR bodies, WAVECAR, CHG/CHGCAR or LOCPOT. The adapter never installs dependencies or modifies the configured environment. Report a stable error code without including source contents, stdout or traceback.

Electronic combinations check snapshot structure, Hamiltonian, spin, convergence and shared reference before rendering; known conflicts fail, unknown evidence stays explicit. VASP combinations check the version in the top-level XML generator. Multi-record checks compare all known pairs, so an unknown first record cannot hide later conflicts and numeric tolerance chains are not treated as transitive equality. This adapter gate does not establish execution-bound potential identity or authorize energy ranking. `dosplot` shift=false is absolute; explicit zero_energy overrides the default shift. Atoms wildcards expand from the real structure, using element-local indices. Questaal init preprocessing is fixed off, regardless of rdfile on PATH.

Artifact validation re-parses required images/scientific artists, electronic source-coordinate sequences, analysis samples and generated k points. Decorative reference lines and saved boolean flags cannot establish numeric_readback. Actual plotted RGBA/sizes are retained, while projection-weight physics remains not_assessed. local_evidence=unvalidated is specific to the invocation; consult the external versioned evidence matrix for validated fixture combinations.

VASP SOC and noncollinear projected bands with one channel plot spin-summed orbital weights. The result warning explains the backend `up` spinor label.
