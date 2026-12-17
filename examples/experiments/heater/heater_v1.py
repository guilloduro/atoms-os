"""SYNTHETIC EXAMPLE ENGINE, version 1 (contains a deliberate physics bug).

Outlet temperature of a flow-through electric water heater from a steady energy balance:

    P = m_dot * cp * (T_out - T_in)   ->   T_out = T_in + P / (m_dot * cp)

The bug: the specific heat is written in kJ/(kg K) while the power is in W, so the temperature rise comes out
1000 times too large. It exists only to show how atoms_os.experiments handles an engine defect.
"""

CP_WATER = 4.186          # specific heat of liquid water near 20 C, kJ/(kg K)  <- wrong unit for this formula


def outlet_temperature(power_w: float, flow_kg_s: float, inlet_c: float) -> float:
    """Outlet temperature in C for a heater power in W, a mass flow in kg/s and an inlet temperature in C."""
    return inlet_c + power_w / (flow_kg_s * CP_WATER)
