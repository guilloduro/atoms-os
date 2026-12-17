"""Power

Textbook spacecraft power sizing for one constant electrical load: the battery carries the load through each
eclipse, and the solar array carries the load in sunlight while it recharges the battery. Every number that is
not a physical constant is an example value, not a design.
"""

INPUTS = {
    "load_power_w": (100.0, "W", "Constant electrical load, the same in sunlight and in eclipse", "example value"),
}
