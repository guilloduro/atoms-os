"""Geometry"""
import math


def orbit_radius_km(altitude_km: float, earth_radius_km: float) -> float:
    """Distance from Earth's centre [km]
    r = R + h"""
    return earth_radius_km + altitude_km


def orbital_period_min(orbit_radius_km: float, mu_earth_km3_s2: float) -> float:
    """Time for one orbit [min]
    T = 2 pi sqrt(r^3 / mu)   (Kepler's third law, circular orbit, no J2)"""
    return 2 * math.pi * math.sqrt(orbit_radius_km**3 / mu_earth_km3_s2) / 60
