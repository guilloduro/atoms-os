"""beam_fe 1.1.0: as 1.0.0, but the mesh is refined (doubled, up to 64 elements) until the tip deflection and the
maximum stress change by less than 0.1 % from n to 2 n elements; the 2 n results are reported. JSON on stdin, JSON
on stdout.

Change from 1.0.0: 1.0.0 reported the given mesh even when it was not converged; the coarse mesh under-resolves
the root bending moment from the bracket's own weight (the moment is quadratic, the element moment linear).
"""
import json
import sys

import fe_beam

G0 = 9.80665     # standard gravity, m/s^2
TARGET = 1e-3    # relative change n -> 2n
N_MAX = 64


def solve(inputs: dict, n: int) -> dict:
    P = inputs["m_tip"] * G0 * inputs["n_g"]
    q = inputs["rho"] * inputs["area"] * G0 * inputs["n_g"]
    return fe_beam.static(n, inputs["L"], inputs["E"], inputs["I"], inputs["c"], P, q) | {"P": P, "q": q}


def change(a: dict, b: dict) -> float:
    return max(abs(b["tip_deflection"] - a["tip_deflection"]) / abs(b["tip_deflection"]),
               abs(b["max_stress"] - a["max_stress"]) / abs(b["max_stress"]))


def main() -> None:
    inputs = json.load(sys.stdin)
    n = int(inputs["n_elements"])
    coarse, fine = solve(inputs, n), solve(inputs, 2 * n)
    while change(coarse, fine) > TARGET and 2 * n < N_MAX:
        n *= 2
        coarse, fine = fine, solve(inputs, 2 * n)
    json.dump({"tip_deflection": fine["tip_deflection"] * 1e3, "max_stress": fine["max_stress"] / 1e6,
               "conv_change": change(coarse, fine), "balance_error": fine["balance_error"], "n_used": 2 * n},
              sys.stdout)


if __name__ == "__main__":
    main()
