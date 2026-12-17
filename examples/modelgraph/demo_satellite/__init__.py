"""Demo satellite: power sizing for one satellite in a circular orbit (example model)

A small, complete example of a modelgraph model: orbit geometry gives the eclipse duration per orbit, the
eclipse sets the battery a constant load needs, and the load plus recharging sets the solar array. Every number
that is not a physical constant is an example value chosen to exercise the code; none is a design.

Layout: one Python file = one block in the viewer; a folder = a block that holds blocks. A block's label is
the first line of its file's docstring. Each function is one node: the function name is what it produces,
the parameter names are what it needs. Docstring line 1 is "description [unit]"; the next lines are the
equation and its source.

A quantity with more than one method has one function per method, named <quantity>__<method> and decorated
with @config.when(<key>=<method>) (Hamilton's own mechanism), and is listed in METHODS so the viewer can
offer the choice.
"""

# The numbers the whole graph exists to produce (a string for one, a tuple for several).
FINAL = ("battery_mass_kg", "array_area_m2")

# Methods: setting -> (quantity it changes, {method: label}, default method).
METHODS = {
    "shadow_method": (
        "shadow_fraction",
        {
            "beta_zero": "Sun in the orbit plane (beta = 0)",
            "with_beta": "Any Sun angle (beta input)",
        },
        "beta_zero",
    ),
    "plane": (
        "inclination_deg",
        {
            "sun_synchronous": "Sun-synchronous (J2 sets the inclination)",
            "fixed": "Fixed inclination (input)",
        },
        "sun_synchronous",
    ),
}

# Inputs used across blocks: name -> (default, unit, description, source).
# Only the inputs the chosen methods need appear in the graph. A block may also own its inputs
# (an INPUTS dict in its own file); the viewer draws each input inside the block that uses it.
INPUTS = {
    "altitude_km": (500.0, "km", "Orbit altitude above the equator", "example value"),
    "beta_deg": (30.0, "deg", "Sun angle above the orbit plane", "example value"),
    "earth_radius_km": (6378.137, "km", "Earth equatorial radius",
                        "WGS 84 defining parameter a (NIMA TR8350.2)"),
    "mu_earth_km3_s2": (398600.4418, "km^3/s^2", "Earth gravitational parameter",
                        "WGS 84 GM (NIMA TR8350.2)"),
    "j2_earth": (1.0826267e-3, "-", "Earth oblateness J2",
                 "textbook: Vallado, Fundamentals of Astrodynamics and Applications, 4th ed. (rounded)"),
}
