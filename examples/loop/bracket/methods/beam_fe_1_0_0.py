"""beam_fe 1.0.0: static Euler-Bernoulli FE of the bracket on a fixed mesh (JSON on stdin, JSON on stdout).

This is the "glue" pattern: a stage that runs as its own program. Loads: the sensor at the tip and the bracket's
own mass, both under a quasi-static load factor n_g. The solve is done on the n_elements given (coarse by default)
and on 2 n elements; the 2 n results are reported (n_used = 2 n), and their change from n to 2 n is reported as
conv_change so the convergence check can judge them. The root stress error of the 2 n mesh is a third of that change
(the error falls as 1 / n^2), so the 0.5 % gate bounds it to about 0.17 %.

The deflection is not verified here: a closed form fed the loads this program computed would repeat its own errors.
The bracket's hand_check stage recomputes the loads and the closed forms by a separate code path.
"""
import json
import sys

import fe_beam

G0 = 9.80665  # standard gravity, m/s^2


def solve(inputs: dict, n: int) -> dict:
    P = inputs["m_tip"] * G0 * inputs["n_g"]
    q = inputs["rho"] * inputs["area"] * G0 * inputs["n_g"]
    return fe_beam.static(n, inputs["L"], inputs["E"], inputs["I"], inputs["c"], P, q) | {"P": P, "q": q}


def main() -> None:
    inputs = json.load(sys.stdin)
    n = int(inputs["n_elements"])
    coarse, fine = solve(inputs, n), solve(inputs, 2 * n)
    change = max(abs(fine["tip_deflection"] - coarse["tip_deflection"]) / abs(fine["tip_deflection"]),
                 abs(fine["max_stress"] - coarse["max_stress"]) / abs(fine["max_stress"]))
    json.dump({"tip_deflection": fine["tip_deflection"] * 1e3, "max_stress": fine["max_stress"] / 1e6,
               "conv_change": change, "balance_error": fine["balance_error"], "n_used": 2 * n}, sys.stdout)


if __name__ == "__main__":
    main()
