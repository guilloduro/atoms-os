"""SYNTHETIC EXAMPLE ENGINE, version 2 (the unit bug of version 1 fixed).

Outlet temperature of a flow-through electric water heater from a steady energy balance:

    P = m_dot * cp * (T_out - T_in)   ->   T_out = T_in + P / (m_dot * cp)
"""

CP_WATER = 4186.0         # specific heat of liquid water near 20 C, J/(kg K)


def outlet_temperature(power_w: float, flow_kg_s: float, inlet_c: float) -> float:
    """Outlet temperature in C for a heater power in W, a mass flow in kg/s and an inlet temperature in C."""
    return inlet_c + power_w / (flow_kg_s * CP_WATER)
