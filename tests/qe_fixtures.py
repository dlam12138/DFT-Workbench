"""Small synthetic PWSCF text records in printed order. No external files."""

from __future__ import annotations

BANNER = "     Program PWSCF v.7.3.1 starts on 12Dec2026 at 12:00:00\n"
SETTINGS = """     number of atoms/cell      =  2
     number of atomic types    =  2
     number of electrons       =  8.00
     number of Kohn-Sham states=  6
     kinetic-energy cutoff     =  40.00 Ry
     charge density cutoff     =  320.0 Ry
     scf convergence threshold =  1.0D-08
     number of k points=  8  Gaussian smearing, width (Ry)= 0.0200
"""
HEADER = BANNER + "     Reading input from private-source-do-not-echo\n" + SETTINGS
DONE = "     JOB DONE.\n" + "-=" * 40 + "\n"
BEGIN = """     Self-consistent Calculation
     iteration #  1    ecut=40.00 Ry    beta= 0.70
     total energy              =  -10.000D+00 Ry
     estimated scf accuracy    <  2.0D-03 Ry
     iteration #  2    ecut=40.00 Ry    beta=0.70
"""
END = "     End of self-consistent calculation\n"
YES = "     convergence has been achieved in   2 iterations\n"
NO = "     convergence NOT achieved after 2 iterations: stopping\n"
FORCE = """
     Forces acting on atoms (cartesian axes, Ry/au):

     atom 1 type 1   force = 0.003 0.004 0
     atom 2 type 2   force = 0 0 -1.2D-02
"""
PART = """
     The ionic contribution to forces
     atom 1 type 1   force = 1 2 3
     atom 2 type 2   force = 4 5 6
"""
NORM = "     Total force = 0.013   Total SCF correction = 0.000\n"
STRESS = """
     total   stress  (Ry/bohr**3)                   (kbar)      P=    2.94
     0.00001000  0.00000000  0.00000000     1.47 0.00 0.00
     0.00000000  0.00002000  0.00000000     0.00 2.94 0.00
     0.00000000  0.00000000  0.00003000     0.00 0.00 4.41
"""
OPT = "     BFGS Geometry Optimization\n"
OPT_END = "     End of BFGS Geometry Optimization\n"
OPT_YES = "     bfgs converged in   2 scf cycles and  1 bfgs steps\n"


def cycle(energy=-10.25, *, forces=True, stress=True, verbose=True):
    values = (
        "     the Fermi energy is   5.4336 ev\n"
        f"!    total energy              =  {energy} Ry\n"
        "     estimated scf accuracy    <  1.0E-11 Ry\n"
        "     total magnetization       = -0.2 Bohr mag/cell\n"
        "     absolute magnetization    = 0.9 Bohr mag/cell\n"
    )
    force = FORCE + (PART if verbose else "") + NORM if forces else ""
    return BEGIN + END + values + YES + force + (STRESS if stress else "")


CRITERIA = "     (criteria: energy < 1.0E-04 Ry, force < 2.0E-02Ry/Bohr, cell < 5.0E-01kbar)\n"
FINAL_SCF = "     Final scf calculation at the relaxed structure.\n     unit-cell volume = 7355.2539 (a.u.)^3\n"


def relax(*, final_scf=True, forces=True):
    result = HEADER + cycle() + OPT + cycle(-11) + OPT_YES + CRITERIA + OPT_END + "     Final enthalpy = -10.85 Ry\n"
    if final_scf:
        result += FINAL_SCF + SETTINGS.replace("1.0D-08", "1.0D-10") + cycle(-11.02, forces=forces)
    return result + DONE
