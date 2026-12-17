"""Battery"""
from atoms_os.modelgraph import figures

INPUTS = {
    "depth_of_discharge": (0.3, "-", "Share of the battery's capacity used in one eclipse", "example value"),
    "discharge_efficiency": (0.9, "-", "Efficiency from the battery to the load", "example value"),
    "battery_specific_energy_wh_kg": (100.0, "Wh/kg", "Battery energy stored per kilogram", "example value"),
}


def battery_energy_wh(load_power_w: float, eclipse_min_per_orbit: float, depth_of_discharge: float,
                      discharge_efficiency: float) -> float:
    """Battery capacity needed to carry the load through one eclipse [Wh]
    E = P_load t_e / (DOD eta_d),  t_e in hours
    Textbook battery sizing for one eclipse (Wertz and Larson, Space Mission Analysis and Design, 3rd ed.,
    Sec. 11.4, battery capacity equation with one battery; not checked against the book)."""
    if not 0 < depth_of_discharge <= 1 or not 0 < discharge_efficiency <= 1:
        raise ValueError("depth of discharge and discharge efficiency must be in (0, 1]")
    return load_power_w * (eclipse_min_per_orbit / 60.0) / (depth_of_discharge * discharge_efficiency)


def battery_mass_kg(battery_energy_wh: float, battery_specific_energy_wh_kg: float) -> float:
    """Battery mass [kg]
    m = E / e_spec   (cells only: no case, harness or thermal hardware)"""
    if battery_specific_energy_wh_kg <= 0:
        raise ValueError("battery specific energy must be positive")
    return battery_energy_wh / battery_specific_energy_wh_kg


def _results(v):
    """Hand-calculation check of the battery chain at 500 km, beta 0, with the example inputs."""
    t_e = 35.754  # min: 0.37788 shadow fraction x 94.616 min period (see the light block)
    energy = battery_energy_wh(100.0, t_e, 0.3, 0.9)
    check = figures.check_rows([
        ("Battery energy, 100 W through 35.754 min, DOD 0.3, eta 0.9 (hand calculation)", "220.70", energy),
        ("Battery mass at 100 Wh/kg (hand calculation)", "2.2070", battery_mass_kg(energy, 100.0)),
    ])
    return [figures.table("Model vs hand calculation", ["quantity", "reference", "model", "status"], check)]
