"""Modal stage of the bracket example: first natural frequency of the clamped bracket with the sensor as a tip
mass, by finite elements (inverse iteration, consistent mass), with two cross-checks:

* verification: the same solver on the bare beam (no tip mass) against the closed form
  f1 = 1.875104^2 / (2 pi) sqrt(E I / (rho A L^4));
* cross-check: the result with the tip mass against the Rayleigh estimate with an effective beam mass of
  0.2357 m_beam, which is an approximation (about 1.5 % high for a bare beam), hence a 2 % band in the check.

Sources of the closed forms are cited in fe_beam.py (pages not checked).
"""
import fe_beam


def run(inputs: dict) -> dict:
    n, L, E, I = int(inputs["n_elements"]), inputs["L"], inputs["E"], inputs["I"]
    rho, A, m_tip = inputs["rho"], inputs["area"], inputs["m_tip"]
    f1 = fe_beam.first_frequency(n, L, E, I, rho, A, m_tip)
    bare = fe_beam.first_frequency(n, L, E, I, rho, A, 0.0)
    bare_cf = fe_beam.closed_form_f1_bare(L, E, I, rho, A)
    ray = fe_beam.rayleigh_f1_tip_mass(L, E, I, rho, A, m_tip)
    return {"f1": f1, "f1_bare": bare, "bare_error": abs(bare - bare_cf) / bare_cf,
            "rayleigh_error": abs(f1 - ray) / ray}
