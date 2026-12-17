"""Toy external program: count the share of a circular orbit inside a cylindrical Earth shadow.

It stands in for a real external tool (a solver, a propagator, an environment code) so the model can show
the bridge pattern end to end: the model writes an input file, this program reads it, writes an output file,
and the bridge parses it. It uses a different method from the model's closed-form equation (counting sampled
points instead of solving for the shadow arc), so agreement between the two is an independent check.

Usage: python sample_shadow.py <input file> <output file>
Input lines are "key = value": orbit_radius_km, earth_radius_km, beta_deg, samples.
"""
import math
import sys

VERSION = "1.0"


def shadow_fraction(r, R, beta_deg, samples):
    """Share of `samples` equally spaced points (midpoint rule) inside the shadow cylinder behind the Earth."""
    b = math.radians(beta_deg)
    sun = (math.cos(b), 0.0, math.sin(b))  # Sun direction in the orbit frame (e1, e2, orbit normal)
    dark = 0
    for k in range(samples):
        th = 2 * math.pi * (k + 0.5) / samples
        p = (r * math.cos(th), r * math.sin(th), 0.0)
        along = p[0] * sun[0] + p[1] * sun[1] + p[2] * sun[2]
        if along < 0:  # on the night side; in shadow if inside the cylinder of radius R
            perp2 = r * r - along * along
            if perp2 < R * R:
                dark += 1
    return dark / samples


def main(inp, out):
    cfg = {}
    for line in open(inp, encoding="utf-8"):
        if "=" in line:
            k, v = line.split("=", 1)
            cfg[k.strip()] = float(v)
    f = shadow_fraction(cfg["orbit_radius_km"], cfg["earth_radius_km"], cfg["beta_deg"], int(cfg["samples"]))
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(f"# sample_shadow {VERSION}\n")
        fh.write(f"shadow_fraction = {f:.12g}\n")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
