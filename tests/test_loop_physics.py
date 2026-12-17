"""The bracket example's solvers against closed forms (synthetic example values, standard library only)."""
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest

METHODS = Path(__file__).resolve().parents[1] / "examples" / "loop" / "bracket" / "methods"
sys.path.insert(0, str(METHODS))

import fe_beam  # noqa: E402

L, E, RHO = 0.25, 68.9e9, 2700.0
B, H = 0.010, 0.020
A, I, C = B * H, B * H ** 3 / 12, H / 2


@pytest.mark.parametrize("n", [1, 2, 5, 16])
def test_tip_load_deflection_and_stress_match_closed_form_on_any_mesh(n):
    # A point load at the tip: the Hermite element is exact for deflection, and the moment is linear, so exact too.
    P = 100.0
    r = fe_beam.static(n, L, E, I, C, P, 0.0)
    assert r["tip_deflection"] == pytest.approx(P * L ** 3 / (3 * E * I), rel=1e-10)
    assert r["max_stress"] == pytest.approx(P * L * C / I, rel=1e-10)
    assert r["tip_rotation"] == pytest.approx(P * L ** 2 / (2 * E * I), rel=1e-10)


def test_line_load_deflection_is_exact_and_root_stress_converges_as_one_over_n_squared():
    q = 500.0
    exact_d = q * L ** 4 / (8 * E * I)
    exact_s = q * L ** 2 / 2 * C / I
    errs = []
    for n in (2, 4, 8, 16):
        r = fe_beam.static(n, L, E, I, C, 0.0, q)
        assert r["tip_deflection"] == pytest.approx(exact_d, rel=1e-10)        # nodal exactness
        le = L / n
        # the element moment is linear: the root moment is wrong by exactly q le^2 / 12
        assert abs(r["max_stress"] - exact_s) == pytest.approx(q * le ** 2 / 12 * C / I, rel=1e-8)
        errs.append(abs(r["max_stress"] - exact_s) / exact_s)
    for a, b in zip(errs, errs[1:]):
        assert a / b == pytest.approx(4.0, rel=1e-6)


def test_combined_load_matches_superposition_and_balances():
    P, q = 98.0, 300.0
    r = fe_beam.static(64, L, E, I, C, P, q)
    assert r["tip_deflection"] == pytest.approx(fe_beam.closed_form_deflection(L, E, I, P, q), rel=1e-10)
    assert r["max_stress"] == pytest.approx(fe_beam.closed_form_stress(L, I, C, P, q), rel=1e-4)
    assert r["reaction"] == pytest.approx(-(P + q * L), rel=1e-8)   # round-off grows with n
    assert r["balance_error"] < 1e-8


def test_bare_cantilever_frequency_matches_closed_form():
    fe = fe_beam.first_frequency(8, L, E, I, RHO, A)
    cf = fe_beam.LAMBDA1 ** 2 / (2 * math.pi) * math.sqrt(E * I / (RHO * A * L ** 4))
    assert fe == pytest.approx(cf, rel=1e-4)
    assert fe_beam.LAMBDA1 == pytest.approx(1.875104, abs=1e-6)
    assert math.cos(fe_beam.LAMBDA1) * math.cosh(fe_beam.LAMBDA1) == pytest.approx(-1.0, abs=1e-12)


@pytest.mark.parametrize("m_tip", [0.1, 0.5, 2.0])
def test_tip_mass_frequency_close_to_rayleigh_estimate(m_tip):
    fe = fe_beam.first_frequency(8, L, E, I, RHO, A, m_tip)
    ray = fe_beam.rayleigh_f1_tip_mass(L, E, I, RHO, A, m_tip)
    assert abs(fe - ray) / ray < 0.02
    # a massless beam with a tip mass is a spring sqrt(k/m), k = 3 E I / L^3: the FE value lies below it
    assert fe < math.sqrt(3 * E * I / L ** 3 / m_tip) / (2 * math.pi)


def _command(version, **over):
    inputs = {"E": E, "rho": RHO, "L": L, "area": 600e-6, "I": 20e-3 * 30e-3 ** 3 / 12, "c": 0.015, "m_tip": 0.5,
              "n_g": 20.0, "n_elements": 2} | over
    out = subprocess.run([sys.executable, str(METHODS / f"beam_fe_{version}.py")], input=json.dumps(inputs),
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def test_method_1_0_0_reports_an_unconverged_coarse_mesh_and_1_1_0_refines_it():
    old, new = _command("1_0_0"), _command("1_1_0")
    assert old["n_used"] == 4 and old["conv_change"] > 0.005          # heavy section: 2 -> 4 elements not converged
    assert new["n_used"] > 4 and new["conv_change"] <= 1e-3
    a, i = 600e-6, 20e-3 * 30e-3 ** 3 / 12
    exact = fe_beam.closed_form_deflection(L, E, i, 0.5 * 9.80665 * 20.0, RHO * a * 9.80665 * 20.0) * 1e3
    for out in (old, new):                                             # tip deflection exact on both (nodal)
        assert out["tip_deflection"] == pytest.approx(exact, rel=1e-9)
        assert "verif_error" not in out                                # verified by the separate hand_check stage
    light = _command("1_0_0", area=60e-6, I=6e-3 * 10e-3 ** 3 / 12, c=0.005)
    assert light["conv_change"] < 0.005                                # light section: same mesh is fine


# -- review regressions: the checks must be able to fail ------------------------------------------------------------
G0 = 9.80665
M_TIP, N_G = 0.5, 20.0


def _mutant(tmp_path, name, old, new, file="fe_beam.py"):
    """A copy of the methods folder with one deliberate error in ``file``."""
    d = tmp_path / name
    d.mkdir()
    for f in METHODS.glob("*.py"):
        text = f.read_text(encoding="utf-8")
        if f.name == file:
            assert old in text
            text = text.replace(old, new, 1)
        (d / f.name).write_text(text, encoding="utf-8")
    return d


def test_equilibrium_check_sees_a_stiffness_term_that_breaks_rigid_body_rotation(tmp_path):
    d = _mutant(tmp_path, "k11", "[6 * le, 4 * le ** 2, -6 * le, 2 * le ** 2],\n         [-12",
                "[6 * le, 9 * le ** 2, -6 * le, 2 * le ** 2],\n         [-12")
    import importlib.util
    spec = importlib.util.spec_from_file_location("fe_beam_k11", d / "fe_beam.py")
    mut = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mut)
    P, q = M_TIP * G0 * N_G, RHO * A * G0 * N_G
    good, bad = fe_beam.static(2, L, E, I, C, P, q), mut.static(2, L, E, I, C, P, q)
    assert good["balance_error"] < 1e-9
    assert good["root_moment"] == pytest.approx(-(P * L + q * L ** 2 / 2), rel=1e-9)
    assert bad["balance_error"] > 1e-3                                   # the bracket's check is <= 1e-6


def _hand(fe_out, b_mm=10.0, h_mm=20.0):
    import hand_check
    return hand_check.run({"b": b_mm, "h": h_mm, "L": L, "E": E, "rho": RHO, "m_tip": M_TIP, "n_g": N_G,
                           "fe_deflection": fe_out["tip_deflection"], "fe_stress": fe_out["max_stress"]})


def test_independent_hand_check_catches_a_load_error_inside_the_fe_method(tmp_path):
    d = _mutant(tmp_path, "g0", "G0 = 9.80665", "G0 = 0.980665", file="beam_fe_1_0_0.py")
    inputs = {"E": E, "rho": RHO, "L": L, "area": A, "I": I, "c": C, "m_tip": M_TIP, "n_g": N_G, "n_elements": 2}
    run = lambda folder: json.loads(subprocess.run(  # noqa: E731
        [sys.executable, str(folder / "beam_fe_1_0_0.py")], input=json.dumps(inputs), capture_output=True,
        text=True, check=True).stdout)
    good, bad = _hand(run(METHODS)), _hand(run(d))
    assert good["defl_error"] < 1e-9 and good["stress_error"] < 0.005
    assert bad["defl_error"] > 0.5 and bad["stress_error"] > 0.5


def test_bracket_pipeline_verifies_stress_and_deflection_by_a_separate_stage():
    sys.path.insert(0, str(METHODS.parent))
    import bracket
    p = bracket.pipeline()
    hc = p.by_name["hand_check"]
    assert {c.name for c in hc.checks} == {"deflection", "stress"}
    assert all(c.kind == "verification" for c in hc.checks)
    assert [f.name for f in hc.source_files()] == ["hand_check.py"]   # does not import the FE code
    assert "verif_error" not in p.by_name["beam_fe"].outputs
    assert any("rotary inertia" in x for x in bracket.LIMITS)


@pytest.mark.parametrize("b_mm,h_mm", [(9.51, 20.31), (18.47, 17.12), (16.14, 23.80)])
def test_reported_stress_is_the_finer_solve_so_the_convergence_gate_bounds_its_error(b_mm, h_mm):
    a, i, c = b_mm * h_mm * 1e-6, b_mm * h_mm ** 3 * 1e-12 / 12, h_mm / 2e3
    out = _command("1_0_0", area=a, I=i, c=c)
    exact = fe_beam.closed_form_stress(L, i, c, M_TIP * G0 * N_G, RHO * a * G0 * N_G) / 1e6
    err = (exact - out["max_stress"]) / exact
    assert 0 <= err <= out["conv_change"] / 2


def test_inverse_iteration_that_does_not_converge_raises():
    with pytest.raises(RuntimeError, match="did not converge"):
        fe_beam.first_frequency(8, L, E, I, RHO, A, 0.5, tol=0.0, max_iter=3)


def test_lightest_feasible_bracket_by_closed_forms_matches_the_doc():
    # the doc states the grid optimum of the closed forms: b = 6 mm (lower bound), h = 21.93 mm, 0.0888 kg,
    # deflection 1.50 mm (active)
    P = M_TIP * G0 * N_G

    def props(b, h):                                   # mm -> m: area, second moment, outer fibre
        return b * h * 1e-6, b * h ** 3 * 1e-12 / 12, h / 2e3

    def defl(b, h):
        a, i, _ = props(b, h)
        return fe_beam.closed_form_deflection(L, E, i, P, RHO * a * G0 * N_G) * 1e3

    best = None
    for k in range(1401):
        b = 6.0 + k * 0.01
        lo, hi = 8.0, 30.0
        if defl(b, hi) > 1.5:
            continue
        for _ in range(60):                            # lightest h with deflection <= 1.5 mm, by bisection
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if defl(b, mid) > 1.5 else (lo, mid)
        a, i, c = props(b, hi)
        stress = fe_beam.closed_form_stress(L, i, c, P, RHO * a * G0 * N_G) / 1e6
        f1 = fe_beam.rayleigh_f1_tip_mass(L, E, i, RHO, a, M_TIP)
        mass = RHO * a * L
        if stress <= 276 / 1.5 and f1 >= 35 and (best is None or mass < best[0]):
            best = (mass, b, hi)
    mass, b, h = best
    assert b == pytest.approx(6.0) and h == pytest.approx(21.93, abs=0.005) and mass == pytest.approx(0.0888, abs=5e-5)
