"""Orbit plane"""
import math

from hamilton.function_modifiers import config

from atoms_os.modelgraph import figures

SECONDS_PER_TROPICAL_YEAR = 365.2422 * 86400  # the Sun's mean motion sets the sun-synchronous node rate

INPUTS = {
    "inclination_set_deg": (53.0, "deg", "Chosen inclination (fixed-plane method)", "example value"),
    "ltan_hours": (6.0, "h", "Local time of the ascending node", "example value: 06:00 is a dawn-dusk orbit"),
    "epoch_jd_utc": (2461771.5, "JD", "Epoch: 2028-01-01 00:00 UTC", "example value"),
}


@config.when(plane="sun_synchronous")
def inclination_deg__sun_synchronous(orbit_radius_km: float, earth_radius_km: float,
                                     mu_earth_km3_s2: float, j2_earth: float) -> float:
    """Inclination that makes the orbit plane turn with the Sun [deg]
    -3/2 J2 n (R/a)^2 cos i = 2 pi / tropical year,  n = sqrt(mu / a^3)
    Secular J2 node rate of a circular orbit (textbook: Vallado, Fundamentals of Astrodynamics and
    Applications, 4th ed., Eq. 9-37)."""
    n = math.sqrt(mu_earth_km3_s2 / orbit_radius_km**3)
    cos_i = -(2 * math.pi / SECONDS_PER_TROPICAL_YEAR) / (1.5 * j2_earth * n * (earth_radius_km / orbit_radius_km) ** 2)
    if not -1 <= cos_i <= 1:
        raise ValueError("no sun-synchronous inclination exists at this altitude")
    return math.degrees(math.acos(cos_i))


@config.when(plane="fixed")
def inclination_deg__fixed(inclination_set_deg: float) -> float:
    """Inclination chosen directly [deg]
    i = chosen value"""
    if not 0 <= inclination_set_deg <= 180:
        raise ValueError("inclination must be between 0 and 180 deg")
    return inclination_set_deg


def sun_right_ascension_deg(epoch_jd_utc: float) -> float:
    """Mean Sun right ascension at the epoch [deg]
    RA_mean_sun = L = 280.460 + 0.9856474 d,  d = JD - 2451545.0
    Mean longitude of the Sun (Astronomical Almanac low-precision formula; page not checked). The mean Sun
    is what local mean solar time, and so the local time of the ascending node, is measured from."""
    d = epoch_jd_utc - 2451545.0
    return (280.460 + 0.9856474 * d) % 360


def raan_deg(sun_right_ascension_deg: float, ltan_hours: float) -> float:
    """Right ascension of the ascending node at the epoch [deg]
    RAAN = RA_mean_sun + 15 deg/h (LTAN - 12 h)
    LTAN 06:00 = dawn-dusk, 12:00 = noon-midnight."""
    return (sun_right_ascension_deg + 15.0 * (ltan_hours - 12.0)) % 360


def _results(v):
    """Sun-synchronous inclination against altitude, and a check against a published orbit."""
    R, mu, j2 = v["earth_radius_km"], v["mu_earth_km3_s2"], v["j2_earth"]
    alts = list(range(300, 1501, 25))
    incl = [inclination_deg__sun_synchronous(R + h, R, mu, j2) for h in alts]
    check = figures.check_rows([
        ("Sun-synchronous inclination at 705 km (Landsat 8, USGS mission page)", "98.2",
         inclination_deg__sun_synchronous(R + 705.0, R, mu, j2)),
    ])
    return [
        figures.plot("Which inclination keeps the plane turning with the Sun?",
                     [{"x": alts, "y": incl, "type": "scatter", "mode": "lines", "name": "circular orbit, J2 only"}],
                     "altitude [km]", "inclination [deg]"),
        figures.table("Model vs published value", ["quantity", "published", "model", "status"], check),
    ]
