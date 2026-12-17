"""The bracket example: stages, pipeline and goal. Synthetic, textbook, all values are example values.

Size a solid rectangular aluminium cantilever bracket (width b, height h, length L) that carries a sensor at its
tip under a quasi-static load factor. Minimize the bracket mass.

    geometry   (callable)  b, h, L, rho          -> area, I, c, mass
    beam_fe    (command)   E, rho, L, area, I, c,  -> tip_deflection, max_stress (+ convergence and equilibrium
                           m_tip, n_g, n_elements    checks)
    modal      (callable)  E, rho, L, area, I,     -> f1 (+ verification against the bare-beam closed form and
                           m_tip, n_elements         a cross-check against the Rayleigh estimate)
    hand_check (callable)  b, h, L, E, rho, m_tip, -> closed-form deflection and root stress, computed by a separate
                           n_g, beam_fe results      code path (own section properties and loads); verification
                                                     checks on both
"""
from __future__ import annotations

import sys
from pathlib import Path

METHODS = Path(__file__).resolve().parent / "methods"
if str(METHODS) not in sys.path:
    sys.path.insert(0, str(METHODS))

import geometry  # noqa: E402
import hand_check  # noqa: E402
import modal  # noqa: E402

from atoms_os.loop import Check, Constraint, DesignInput, Goal, Pipeline, Stage, Var, Wire  # noqa: E402

BEAM_FE = {"1.0.0": METHODS / "beam_fe_1_0_0.py", "1.1.0": METHODS / "beam_fe_1_1_0.py"}


def stages(beam_fe_version: str = "1.0.0") -> list[Stage]:
    geo = Stage("geometry", "rect_section", "1.0.0", fn=geometry.run,
                inputs={"b": Var("b", "mm"), "h": Var("h", "mm"), "L": Var("L", "m"), "rho": Var("rho", "kg/m^3")},
                outputs={"area": "m^2", "I": "m^4", "c": "m", "mass": "kg"},
                checks=[Check("positive_mass", "mass > 0", kind="sanity")])
    fe = Stage("beam_fe", "beam_fe", beam_fe_version, command=[sys.executable, str(BEAM_FE[beam_fe_version])],
               sources=[METHODS / "fe_beam.py"],
               inputs={"E": Var("E", "Pa"), "rho": Var("rho", "kg/m^3"), "L": Var("L", "m"),
                       "area": Wire("geometry.area", "m^2"), "I": Wire("geometry.I", "m^4"),
                       "c": Wire("geometry.c", "m"), "m_tip": Var("m_tip", "kg"), "n_g": Var("n_g", "1"),
                       "n_elements": 2},
               outputs={"tip_deflection": "mm", "max_stress": "MPa", "conv_change": "1", "balance_error": "1",
                        "n_used": "1"},
               checks=[Check("converged", "conv_change <= 0.005", kind="convergence"),
                       Check("equilibrium", "balance_error <= 1e-6", kind="balance")],
               high_fidelity={"n_elements": 16})
    mod = Stage("modal", "beam_modal", "1.0.0", fn=modal.run, sources=[METHODS / "fe_beam.py"],
                inputs={"E": Var("E", "Pa"), "rho": Var("rho", "kg/m^3"), "L": Var("L", "m"),
                        "area": Wire("geometry.area", "m^2"), "I": Wire("geometry.I", "m^4"),
                        "m_tip": Var("m_tip", "kg"), "n_elements": 8},
                outputs={"f1": "Hz", "f1_bare": "Hz", "bare_error": "1", "rayleigh_error": "1"},
                checks=[Check("closed_form", "bare_error <= 0.01", kind="verification"),
                        Check("rayleigh", "rayleigh_error <= 0.02", kind="cross-check")])
    hand = Stage("hand_check", "cantilever_closed_form", "1.0.0", fn=hand_check.run,
                 inputs={"b": Var("b", "mm"), "h": Var("h", "mm"), "L": Var("L", "m"), "E": Var("E", "Pa"),
                         "rho": Var("rho", "kg/m^3"), "m_tip": Var("m_tip", "kg"), "n_g": Var("n_g", "1"),
                         "fe_deflection": Wire("beam_fe.tip_deflection", "mm"),
                         "fe_stress": Wire("beam_fe.max_stress", "MPa")},
                 outputs={"deflection_cf": "mm", "stress_cf": "MPa", "defl_error": "1", "stress_error": "1"},
                 checks=[Check("deflection", "defl_error <= 0.01", kind="verification"),
                         Check("stress", "stress_error <= 0.01", kind="verification")])
    return [geo, fe, mod, hand]


def pipeline(beam_fe_version: str = "1.0.0") -> Pipeline:
    return Pipeline(stages(beam_fe_version))


YIELD_MPA, SAFETY_FACTOR = 276.0, 1.5     # example material data, example factor


def goal(name: str = "bracket-mass", budget: int = 24, seed: int = 7) -> Goal:
    return Goal(
        name=name, objective="geometry.mass", sense="minimize", budget=budget, seed=seed,
        statement="Lightest bracket that holds the sensor steady under the quasi-static load (example).",
        applies_to="sensor bracket, quasi-static load case",
        design_inputs=(DesignInput("b", 6.0, 20.0, "mm"), DesignInput("h", 8.0, 30.0, "mm")),
        fixed={"L": [0.25, "m"], "E": [68.9e9, "Pa"], "rho": [2700.0, "kg/m^3"], "m_tip": [0.5, "kg"],
               "n_g": [20.0, "1"]},
        constraints=(
            Constraint("beam_fe.max_stress", "<=", round(YIELD_MPA / SAFETY_FACTOR, 3), "MPa",
                       owner="structures-engineer",
                       reason=f"yield {YIELD_MPA:g} MPa divided by a safety factor of {SAFETY_FACTOR:g}",
                       source="example material data"),
            Constraint("beam_fe.tip_deflection", "<=", 1.5, "mm", owner="lead-engineer",
                       reason="alignment of a mounted sensor (example)", source="sensor alignment budget (example)"),
            Constraint("modal.f1", ">=", 35.0, "Hz", owner="structures-engineer",
                       reason="stay clear of the launcher's low-frequency excitation (example)",
                       source="Launcher A user guide (example)", kind="recommendation"),
        ))


LIMITS = [
    "Euler-Bernoulli beam: shear deformation is neglected (slender bracket, L/h >= 8 in the design box).",
    "Linear elastic, small deflections; the clamp is ideal (rigid root, no bolt or joint compliance).",
    "Quasi-static load factor in one direction only; no dynamic response, random vibration or shock.",
    "Lateral-torsional buckling and weak-axis bending are not modelled; the best design is a thin, tall section "
    "at the lower bound of b, which is exactly where they matter.",
    "No fatigue, no stress concentration at the root, no thermal load. Material values are example values.",
    "The sensor is a point mass at the tip: its rotary inertia and any offset of its centre of mass are not "
    "modelled, which overestimates f1 a little.",
]
