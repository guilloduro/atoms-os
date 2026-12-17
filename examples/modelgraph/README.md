# Example: power sizing for one satellite (modelgraph demo)

`demo_satellite/` is a modelgraph model package. It sizes the battery and the solar array a satellite in a
circular orbit needs to run one constant electrical load. Every number that is not a physical constant is an
example value with its unit, not a design.

```
demo_satellite/
  __init__.py          FINAL, METHODS and shared inputs (Earth radius, GM, J2, altitude, Sun angle)
  orbit/geometry.py    orbit radius, period (Kepler's third law)
  orbit/light.py       shadow fraction (method choice: Sun in the orbit plane, or any Sun angle),
                       eclipse and sunlight minutes per orbit
  orbit/plane.py       sun-synchronous inclination from J2, node right ascension (beside the chain)
  power/battery.py     battery energy E = P T_e / (DOD eta_d), battery mass m = E / e_spec
  power/array.py       array power P_sa = (P T_e / X_e + P T_d / X_d) / T_d, area A = P_sa / (eta_cell 1361 W/m^2)
  numeric_check.py     calls a toy external program (tools/sample_shadow.py) that counts the shadow fraction
                       point by point, with a cached run and a receipt
```

The headline outputs are `battery_mass_kg` and `array_area_m2` (`FINAL` names both). The battery and array
equations follow the power-sizing method of Wertz and Larson, *Space Mission Analysis and Design*, 3rd ed.,
Sec. 11.4 (not checked against the book). The solar constant 1361 W/m^2 is the IAU 2015 Resolution B3 nominal
total solar irradiance (Prsa et al. 2016, arXiv:1605.09788, Table 1).

Hand check at 500 km, Sun in the orbit plane, default inputs: eclipse 35.754 min of a 94.616 min orbit; battery
220.70 Wh and 2.2070 kg; array 211.09 W and 0.5539 m^2. The tests and the Power block's Results window
reproduce these numbers.

From the repository root (with `pip install -e ".[modelgraph]"`):

```
python -m atoms_os.modelgraph examples/modelgraph/demo_satellite     # viewer at http://127.0.0.1:8770/
python examples/modelgraph/run_headless.py                         # every value with its unit
python examples/modelgraph/run_headless.py --method shadow_method=with_beta --set beta_deg=40 --set load_power_w=150
python -m atoms_os.modelgraph.sweep examples/modelgraph/demo_satellite --sweep altitude_km=400:1200:200 \
    --min battery_mass_kg --min array_area_m2
```

A misspelled `--set` name is an error that suggests the close name. Tool runs are cached and sweep CSVs are
written under `$ATOMS_HOME` (default `./.atoms`, ignored by git).

Limits: circular orbit, cylindrical Earth shadow, one constant load, one battery, the array at normal incidence at
beginning of life with no packing, temperature or degradation losses. It shows the method, not a spacecraft design.
