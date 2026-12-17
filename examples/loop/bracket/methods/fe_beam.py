"""A small 1D Euler-Bernoulli beam finite-element solver for a cantilever (synthetic example, standard library only).

Model: a uniform beam of length L clamped at x = 0, split into n two-node elements with cubic Hermite shape functions
(two degrees of freedom per node: deflection w and rotation dw/dx). Loads: a point load P at the tip and a uniform
line load q along the span, both in the +w direction. Masses: the beam's own mass (consistent mass matrix) and an
optional point mass at the tip.

Element matrices (standard results for the Hermite beam element; see any finite-element textbook chapter on beam
elements, for example Logan, "A First Course in the Finite Element Method", beam element chapter; page not checked):

    k = EI / le^3 * [[12, 6 le, -12, 6 le], [6 le, 4 le^2, -6 le, 2 le^2],
                     [-12, -6 le, 12, -6 le], [6 le, 2 le^2, -6 le, 4 le^2]]
    f (uniform q) = q le / 2 * [1, le / 6, 1, -le / 6]
    m = rho A le / 420 * [[156, 22 le, 54, -13 le], [22 le, 4 le^2, 13 le, -3 le^2],
                          [54, 13 le, 156, -22 le], [-13 le, -3 le^2, -22 le, 4 le^2]]

Closed forms used to verify it (standard cantilever results, for example Gere and Goodno, "Mechanics of
Materials", table of beam deflections; page not checked):

    tip deflection  delta = P L^3 / (3 E I) + q L^4 / (8 E I)
    root moment     M = P L + q L^2 / 2,   max bending stress = M c / I
    first frequency of a bare cantilever  f1 = 1.875104^2 / (2 pi) * sqrt(E I / (rho A L^4))
    with a tip mass M_t (Rayleigh, effective beam mass 0.2357 m_beam; for example Blevins, "Formulas for Natural
    Frequency and Mode Shape"; page not checked)   f1 ~ 1 / (2 pi) * sqrt(3 E I / (L^3 (M_t + 0.2357 m_beam)))

Known property used in the tests: with consistent loads, the Hermite element gives exact nodal deflections for a
uniform beam, but the bending moment inside an element is only linear, so the stress recovered at the root from a
coarse mesh under a line load is wrong by q le^2 / 12. That is why a coarse mesh can fail a convergence check on
stress while its tip deflection is exact.

What the equilibrium check can and cannot see: the cantilever is statically determinate, so the root shear and
moment follow from statics alone (V = P + q L, M = P L + q L^2 / 2), whatever the stiffness. The reactions recovered
from the solution, K u - F at the clamped degrees of freedom, equal them only if the assembled stiffness has the
rigid-body modes of a beam (translation and rotation give no force). The shear balance holds for any stiffness with
the translation mode; the moment balance also needs the rotation mode, so it catches a stiffness term that breaks
it. Neither sees a wrong E I or a wrong load: that is the job of an independent closed-form check (``hand_check.py``
in the bracket example).
"""
from __future__ import annotations

import math

LAMBDA1 = 1.875104068711961  # first root of cos(x) cosh(x) = -1 (cantilever), to 16 digits


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting on copies of ``a`` and ``b``."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) == 0.0:
            raise ZeroDivisionError("singular stiffness matrix")
        m[col], m[piv] = m[piv], m[col]
        for r in range(col + 1, n):
            f = m[r][col] / m[col][col]
            if f:
                for c in range(col, n + 1):
                    m[r][c] -= f * m[col][c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (m[r][n] - sum(m[r][c] * x[c] for c in range(r + 1, n))) / m[r][r]
    return x


def _assemble(n: int, L: float, EI: float, q: float, rho_a: float, tip_mass: float):
    """Global stiffness, load (without the tip load) and mass matrices, all 2(n+1) degrees of freedom."""
    le = L / n
    size = 2 * (n + 1)
    K = [[0.0] * size for _ in range(size)]
    M = [[0.0] * size for _ in range(size)]
    F = [0.0] * size
    k = [[12, 6 * le, -12, 6 * le], [6 * le, 4 * le ** 2, -6 * le, 2 * le ** 2],
         [-12, -6 * le, 12, -6 * le], [6 * le, 2 * le ** 2, -6 * le, 4 * le ** 2]]
    m = [[156, 22 * le, 54, -13 * le], [22 * le, 4 * le ** 2, 13 * le, -3 * le ** 2],
         [54, 13 * le, 156, -22 * le], [-13 * le, -3 * le ** 2, -22 * le, 4 * le ** 2]]
    f = [1.0, le / 6.0, 1.0, -le / 6.0]
    ck, cm, cf = EI / le ** 3, rho_a * le / 420.0, q * le / 2.0
    for e in range(n):
        dofs = [2 * e, 2 * e + 1, 2 * e + 2, 2 * e + 3]
        for i, gi in enumerate(dofs):
            F[gi] += cf * f[i]
            for j, gj in enumerate(dofs):
                K[gi][gj] += ck * k[i][j]
                M[gi][gj] += cm * m[i][j]
    M[size - 2][size - 2] += tip_mass
    return K, F, M


def static(n: int, L: float, E: float, I: float, c: float, P: float, q: float) -> dict:
    """Static solve with n elements. Returns tip deflection, rotation, max bending stress (from element-end
    curvatures), the root shear reaction and moment reaction, and the equilibrium error: the larger relative
    mismatch of the shear and the moment reaction against statics."""
    if n < 1:
        raise ValueError("n must be at least 1")
    EI = E * I
    K, F, _ = _assemble(n, L, EI, q, 0.0, 0.0)
    F[-2] += P
    free = list(range(2, len(F)))                    # clamp node 0: w = 0, dw/dx = 0
    u_free = _solve([[K[i][j] for j in free] for i in free], [F[i] for i in free])
    u = [0.0, 0.0] + u_free
    le = L / n
    stress = 0.0
    for e in range(n):
        w1, t1, w2, t2 = u[2 * e:2 * e + 4]
        for s in (0.0, 1.0):                          # curvature at both element ends
            curv = ((-6 + 12 * s) * w1 / le ** 2 + (-4 + 6 * s) * t1 / le
                    + (6 - 12 * s) * w2 / le ** 2 + (-2 + 6 * s) * t2 / le)
            stress = max(stress, abs(E * curv * c))
    reaction = sum(K[0][j] * u[j] for j in range(len(u))) - F[0]
    moment = sum(K[1][j] * u[j] for j in range(len(u))) - F[1]
    total, total_m = P + q * L, P * L + q * L ** 2 / 2
    err_v = abs(reaction + total) / abs(total) if total else abs(reaction)
    err_m = abs(moment + total_m) / abs(total_m) if total_m else abs(moment)
    return {"tip_deflection": u[-2], "tip_rotation": u[-1], "max_stress": stress, "reaction": reaction,
            "root_moment": moment, "balance_error": max(err_v, err_m)}


def first_frequency(n: int, L: float, E: float, I: float, rho: float, A: float, tip_mass: float = 0.0,
                    tol: float = 1e-12, max_iter: int = 200) -> float:
    """Lowest natural frequency [Hz] of the clamped beam, by inverse iteration on K x = lambda M x. Raises
    RuntimeError when the eigenvalue has not converged to ``tol`` within ``max_iter`` iterations."""
    K, _, M = _assemble(n, L, E * I, 0.0, rho * A, tip_mass)
    free = list(range(2, len(K)))
    Kr = [[K[i][j] for j in free] for i in free]
    Mr = [[M[i][j] for j in free] for i in free]
    x = [1.0 if k % 2 == 0 else 0.0 for k in range(len(free))]
    lam_old = None
    for _ in range(max_iter):
        y = _solve(Kr, [sum(Mr[i][j] * x[j] for j in range(len(x))) for i in range(len(x))])
        norm = math.sqrt(sum(v * v for v in y))
        x = [v / norm for v in y]
        kx = sum(x[i] * sum(Kr[i][j] * x[j] for j in range(len(x))) for i in range(len(x)))
        mx = sum(x[i] * sum(Mr[i][j] * x[j] for j in range(len(x))) for i in range(len(x)))
        lam = kx / mx
        if lam_old is not None and abs(lam - lam_old) <= tol * lam:
            return math.sqrt(lam) / (2 * math.pi)
        lam_old = lam
    raise RuntimeError(f"inverse iteration did not converge to {tol:g} in {max_iter} iterations")


def closed_form_deflection(L, E, I, P, q):
    return P * L ** 3 / (3 * E * I) + q * L ** 4 / (8 * E * I)


def closed_form_stress(L, I, c, P, q):
    return (P * L + q * L ** 2 / 2) * c / I


def closed_form_f1_bare(L, E, I, rho, A):
    return LAMBDA1 ** 2 / (2 * math.pi) * math.sqrt(E * I / (rho * A * L ** 4))


def rayleigh_f1_tip_mass(L, E, I, rho, A, tip_mass):
    return math.sqrt(3 * E * I / (L ** 3 * (tip_mass + 0.2357 * rho * A * L))) / (2 * math.pi)
