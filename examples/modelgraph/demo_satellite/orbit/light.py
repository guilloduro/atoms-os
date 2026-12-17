"""Light and shadow"""
import math

from hamilton.function_modifiers import config

from atoms_os.modelgraph import figures


@config.when(shadow_method="beta_zero")
def shadow_fraction__beta_zero(orbit_radius_km: float, earth_radius_km: float) -> float:
    """Share of each orbit in Earth's shadow [-]
    f = asin(R / r) / pi
    Cylindrical shadow, Sun in the orbit plane (beta = 0)."""
    return math.asin(earth_radius_km / orbit_radius_km) / math.pi


@config.when(shadow_method="with_beta")
def shadow_fraction__with_beta(orbit_radius_km: float, earth_radius_km: float, beta_deg: float) -> float:
    """Share of each orbit in Earth's shadow [-]
    f = acos( sqrt(1 - (R/r)^2) / cos(beta) ) / pi   if |beta| < beta*
    f = 0                                            if |beta| >= beta*
    beta* = asin(R / r). Cylindrical shadow, any Sun angle. Reduces to asin(R/r)/pi at beta = 0
    (a test checks that the two methods agree there)."""
    beta = math.radians(beta_deg)
    x = math.sqrt(1 - (earth_radius_km / orbit_radius_km) ** 2) / math.cos(beta)
    return 0.0 if x >= 1 else math.acos(x) / math.pi


@config.when(shadow_method="beta_zero")
def sun_beta_deg__beta_zero() -> float:
    """Sun angle the shadow method assumes [deg]
    beta = 0"""
    return 0.0


@config.when(shadow_method="with_beta")
def sun_beta_deg__with_beta(beta_deg: float) -> float:
    """Sun angle the shadow method assumes [deg]
    beta = input"""
    return beta_deg


def eclipse_min_per_orbit(shadow_fraction: float, orbital_period_min: float) -> float:
    """Eclipse duration each orbit [min]
    T_e = f T   (whichever shadow method is chosen sets f)"""
    return shadow_fraction * orbital_period_min


def sunlit_min_per_orbit(orbital_period_min: float, eclipse_min_per_orbit: float) -> float:
    """Time in sunlight each orbit [min]
    T_d = T - T_e"""
    return orbital_period_min - eclipse_min_per_orbit


def _results(v):
    """Shadow fraction against the Sun angle at the current altitude, and a hand-calculation check."""
    r, R = v["orbit_radius_km"], v["earth_radius_km"]
    betas = [b * 0.5 for b in range(0, 181)]
    f = [shadow_fraction__with_beta(r, R, b) for b in betas]
    check = figures.check_rows([
        ("Shadow fraction, 500 km, beta 0 (hand calculation)", "0.3779",
         shadow_fraction__beta_zero(R + 500.0, R)),
    ])
    return [
        figures.plot("How much of each orbit is in shadow?",
                     [{"x": betas, "y": f, "type": "scatter", "mode": "lines", "name": "cylindrical shadow"}],
                     "Sun angle beta [deg]", "shadow fraction [-]",
                     note=f"Altitude {v['altitude_km']:g} km. Above beta* = asin(R/r) the orbit is in full sun."),
        figures.table("Model vs hand calculation", ["quantity", "reference", "model", "status"], check),
    ]
