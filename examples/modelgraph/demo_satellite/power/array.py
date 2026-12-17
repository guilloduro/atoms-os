"""Solar array"""
from atoms_os.modelgraph import figures

INPUTS = {
    "path_efficiency_eclipse": (0.65, "-", "Efficiency from the array through the battery to the load (eclipse)",
                                ("example value; SMAD Sec. 11.4 gives 0.65 for direct energy transfer "
                                 "(not checked against the book)")),
    "path_efficiency_daylight": (0.85, "-", "Efficiency from the array straight to the load (sunlight)",
                                 ("example value; SMAD Sec. 11.4 gives 0.85 for direct energy transfer "
                                  "(not checked against the book)")),
    "cell_efficiency": (0.28, "-", "Solar cell conversion efficiency at the operating temperature",
                        "example value"),
    "solar_constant_w_m2": (1361.0, "W/m^2", "Total solar irradiance at 1 au",
                            "IAU 2015 Resolution B3 nominal value (Prsa et al. 2016, arXiv:1605.09788, Table 1)"),
}


def array_power_w(load_power_w: float, eclipse_min_per_orbit: float, sunlit_min_per_orbit: float,
                  path_efficiency_eclipse: float, path_efficiency_daylight: float) -> float:
    """Solar array power needed in sunlight [W]
    P_sa = (P_e T_e / X_e + P_d T_d / X_d) / T_d,  with P_e = P_d = P_load
    Textbook array sizing (Wertz and Larson, Space Mission Analysis and Design, 3rd ed., Sec. 11.4; not checked
    against the book): in sunlight the array runs the load and puts back what the battery gave in eclipse."""
    if sunlit_min_per_orbit <= 0:
        raise ValueError("the orbit has no sunlight")
    if not 0 < path_efficiency_eclipse <= 1 or not 0 < path_efficiency_daylight <= 1:
        raise ValueError("path efficiencies must be in (0, 1]")
    return (load_power_w * eclipse_min_per_orbit / path_efficiency_eclipse
            + load_power_w * sunlit_min_per_orbit / path_efficiency_daylight) / sunlit_min_per_orbit


def array_area_m2(array_power_w: float, cell_efficiency: float, solar_constant_w_m2: float) -> float:
    """Solar array area [m^2]
    A = P_sa / (eta_cell S)
    Sun on the array at normal incidence, beginning of life, no packing, temperature or degradation losses;
    a real sizing adds those (SMAD Sec. 11.4), so this is the smallest array that could do the job."""
    if not 0 < cell_efficiency <= 1:
        raise ValueError("cell efficiency must be in (0, 1]")
    return array_power_w / (cell_efficiency * solar_constant_w_m2)


def _results(v):
    """Hand-calculation check of the array chain at 500 km, beta 0, with the example inputs."""
    t_e, t_d = 35.754, 58.863  # min: eclipse and sunlight at 500 km, beta 0 (see the light block)
    power = array_power_w(100.0, t_e, t_d, 0.65, 0.85)
    check = figures.check_rows([
        ("Array power, 100 W load, X_e 0.65, X_d 0.85 (hand calculation)", "211.09", power),
        ("Array area, 28 % cells, 1361 W/m^2 (hand calculation)", "0.5539", array_area_m2(power, 0.28, 1361.0)),
    ])
    return [figures.table("Model vs hand calculation", ["quantity", "reference", "model", "status"], check)]
