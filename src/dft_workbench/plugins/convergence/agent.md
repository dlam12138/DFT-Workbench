# Convergence scan analysis

`convergence.analyze` reads only registered workspace calculation paths through
`vasp.compare_calculations`. It accepts ENCUT, unshifted regular Gamma-centered k-mesh,
and lattice-volume samples. The report preserves requested rows and only makes
conditional statements for fully covered, conflict-free comparison groups with
matching convergence evidence and a common positive atom count. A damaged final
record or an unbound selected value leaves the scan energy and difference empty.

ENCUT and k-mesh assessments compare sampled tails of at least three points.
K-meshes must form a component-wise refinement chain. Lattice analysis reports
the sampled minimum and whether adjacent volumes bracket it. Threshold results
are conditional on the underlying comparison evidence and the chosen energy
definition, and apply within the submitted range. Upstream warnings are
summarized by count.

For `scan_type="lattice"`, callers may set `fit_lattice=true` to request a
five-point local quadratic fit around a unique sampled minimum. The fit is
reported only when the existing comparison gates pass, the minimum has two
sampled volumes on either side, curvature is positive, the vertex lies between
the adjacent samples, and the maximum residual is within the requested energy
tolerance. The result describes only those submitted samples; it is not an EOS
fit or a claim of global physical equilibrium. The default is false, and the
option is invalid for ENCUT and k-mesh scans.
