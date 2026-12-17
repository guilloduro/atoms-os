"""Hand check of the bracket example: the closed forms, computed from the design inputs by a separate code path, and
compared with the finite-element results.

It does not import the FE code or the geometry stage: it recomputes the section properties (A = b h, I = b h^3 / 12,
c = h / 2) and the loads (P = m_tip g n_g at the tip, q = rho A g n_g along the span) itself, so an error in either
(a wrong unit factor, a wrong load) shows up as a mismatch. Closed forms (standard cantilever results, cited in
fe_beam.py; pages not checked):

    tip deflection    delta = P L^3 / (3 E I) + q L^4 / (8 E I)
    root stress       sigma = (P L + q L^2 / 2) c / I
"""

STANDARD_GRAVITY = 9.80665  # m/s^2


def run(inputs: dict) -> dict:
    b, h = inputs["b"] / 1000.0, inputs["h"] / 1000.0          # mm -> m
    L, E, rho = inputs["L"], inputs["E"], inputs["rho"]
    area, inertia, fibre = b * h, b * h ** 3 / 12.0, h / 2.0
    tip = inputs["m_tip"] * STANDARD_GRAVITY * inputs["n_g"]
    line = rho * area * STANDARD_GRAVITY * inputs["n_g"]
    deflection = (tip * L ** 3 / (3 * E * inertia) + line * L ** 4 / (8 * E * inertia)) * 1e3     # mm
    stress = (tip * L + line * L ** 2 / 2) * fibre / inertia / 1e6                               # MPa
    return {"deflection_cf": deflection, "stress_cf": stress,
            "defl_error": abs(inputs["fe_deflection"] - deflection) / deflection,
            "stress_error": abs(inputs["fe_stress"] - stress) / stress}
