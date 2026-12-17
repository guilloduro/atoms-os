# Model graph: the model is the code, and the picture is read from the code

## The idea

A system model of a piece of hardware is a chain of physical quantities: an orbit radius gives a period, the
period and the Sun angle give the eclipse duration, the eclipse duration sizes the battery and the solar array,
and so on. In most
teams that chain lives twice: once in a script and once in a diagram on a slide. The two drift apart. Here the
model is written once, as plain Python, with one function per quantity: the function name is what it produces, the
parameter names are what it needs, and the docstring gives the description, the unit, the equation and the source.
[Apache Hamilton](https://github.com/apache/hamilton) turns those functions into a directed acyclic graph. This
module is built on Hamilton and adds the conventions, the viewer and the sweeps.

The model is the code and the picture is read from the code, so they never drift. The viewer asks the running model
for its graph on every change and draws it, with a value on every node. Where a quantity can be computed in more
than one way (Sun always in the orbit plane, or any Sun angle), each method is its own function, chosen with
Hamilton's `@config.when`, and the viewer offers the choice. A new method must reproduce the old one where they
overlap, and a test says so. A box that calls an external program records a receipt (program, version, input file,
output hash, cache hit or miss), so every number can be traced to what produced it.

## What is built and tested

`src/atoms_os/modelgraph/` (needs the optional extra `modelgraph`: `sf-hamilton`, `numpy`, `pymoo`; SciPy is not
needed):

| part | what it does |
|---|---|
| `model.py` | `Model(path or module)` loads a package of blocks (one file = one block, a folder = a block of blocks); merges `INPUTS = {name: (default, unit, description, source)}` from every block (a name declared twice is an error); `METHODS = {key: (quantity, {method: label}, default)}`; `FINAL` names one headline output or a tuple of them (`describe()` returns `final`, the first, and `finals`, all); `describe()` returns every node with deps, depth, unit, equation, code, block and method; `run()` executes the graph and returns values plus receipts, and refuses an input name the model does not declare (a typo such as `altitud_km`) with an error that names close matches; `results()` builds a block's Results window from its `_results(v)` |
| `toolbridge.py` | the run log (`start`, `record`, `finish`) and `cached_run()`: write the exact input file, key a cache folder by SHA-256 of (tool version + input text), run the program only on a miss, return the parsed result and a receipt; cache under `$ATOMS_HOME/cache/modelgraph` (default `./.atoms`) |
| `sweep.py` | grid sweeps (float ranges without drift, stop included on the grid, limit 100,000 designs), failed designs listed with their error, Pareto front and ranks from pymoo non-dominated sorting; unknown input names (fixed or swept) are refused with close matches, and sweeping an input the chosen methods do not use is refused; the CLI writes its CSV to `--out` or, by default, `$ATOMS_HOME/sweeps/sweep-<UTC time>.csv` (default `./.atoms/sweeps/`), never loose in the working folder |
| `figures.py` | `plot()`, `table()`, `check_rows()` (model vs a published value; the printed decimals set the tolerance) |
| `server.py`, `static/` | localhost viewer: graph with ELK layout, values on every node, every `FINAL` output highlighted, method pickers, editable inputs with their sources, details panel with equation, code and receipts, Results windows (Plotly), Sweep tab (parallel coordinates, scatter, Pareto table) |
| `check_layout.js` | layout acceptance check with Node.js: no two cards overlap and no line crosses a card |

Server security: binds to 127.0.0.1 only; refuses a foreign `Host` header (DNS rebinding) and a foreign `Origin`
(cross-site requests) before anything runs; POSTs must be `application/json` and declare a `Content-Length` from 0
to 1 MB, checked before the body is read (negative or garbled: 400; larger: 413); `HEAD` is refused; only three
page files are served. There is no authentication: any program on the same machine can call the server. The page loads two libraries from a pinned CDN URL with Subresource Integrity hashes, and nothing
else from outside: elkjs 0.12.0 (`cdn.jsdelivr.net/npm/elkjs@0.12.0/lib/elk.bundled.js`) and plotly.js 4.1.1
(`cdn.jsdelivr.net/npm/plotly.js-dist-min@4.1.1/plotly.min.js`). The viewer therefore needs a network connection the
first time a browser loads it.

Tests: `tests/test_modelgraph.py`, 35 tests (34 run by default; the layout check runs when `node` is installed and
`ELKJS_PATH` points at elkjs 0.12.0 `lib/elk.bundled.js`):

- Kepler period at 500 km = 94.616 min (hand calculation); shadow fraction at 500 km, beta 0 = 0.37788 (hand
  calculation); eclipse 35.754 min and sunlight 58.863 min per orbit, summing to the period; sun-synchronous
  inclination at 705 km matches the published 98.2 deg of Landsat 8 (USGS mission page) to the printed decimal; no
  shadow above the critical beta angle; an impossible sun-synchronous orbit is an error, not a number.
- Power chain by hand at 500 km, beta 0, example inputs: battery 220.70 Wh and 2.2070 kg; array 211.09 W and
  0.5539 m^2. Every power output doubles when the load doubles. With no eclipse the battery is 0 kg and the array
  carries only the load (P / X_d). Out-of-range efficiencies or specific energy are errors.
- The "any Sun angle" method reproduces the "beta = 0" method at beta = 0, all the way to battery mass and array
  area; a larger beta gives a shorter eclipse and a lighter battery.
- A misspelled input is refused by `run()`, by the sweep and over HTTP, with the close name suggested; a declared
  input the chosen methods do not use is accepted and ignored. `FINAL` may name one output or several.
- The server answers a negative, garbled or over-1 MB `Content-Length` with 400 / 413 without waiting for a body.
- The sweep CLI writes under `ATOMS_HOME`, not the working folder, unless `--out` is given.
- External tool: cache miss then hit, same data hash, cache inside `ATOMS_HOME`; sampled shadow fraction agrees with
  the closed form within 1e-4; a failing tool raises and keeps its stderr.
- The graph holds every public function once, every node has a unit, every input a source; inputs sit in the
  innermost block that uses them; a duplicated input is refused; the Results checks all read "match".
- Pareto front from pymoo equals a brute-force dominance check (441 designs, three objectives; and on the demo).
- Server: the graph over HTTP lists every node with its unit and value; foreign Host and Origin get 403;
  non-JSON POST 415; HEAD 405; unlisted files 404; the sweep endpoint works.

    python -m pytest tests/test_modelgraph.py -q -p no:cacheprovider

## Run the example

`examples/modelgraph/demo_satellite/` is a model package that sizes the power system of one satellite in a
circular orbit for a constant example load. The chain is textbook:

| block | quantity | equation | source |
|---|---|---|---|
| orbit / geometry | orbit radius, period | r = R + h; T = 2 pi sqrt(r^3 / mu) | Kepler's third law; WGS 84 R and GM |
| orbit / light and shadow | shadow fraction (method choice) | beta = 0: f = asin(R/r) / pi; any beta: f = acos(sqrt(1 - (R/r)^2) / cos beta) / pi, 0 above beta* = asin(R/r) | cylindrical shadow, derived in the code |
| orbit / light and shadow | eclipse and sunlight per orbit | T_e = f T; T_d = T - T_e | |
| power / battery | battery energy | E = P_load T_e / (DOD eta_d) | Wertz and Larson, *Space Mission Analysis and Design* (SMAD), 3rd ed., Sec. 11.4 (not checked against the book) |
| power / battery | battery mass | m = E / e_spec | cells only |
| power / solar array | array power in sunlight | P_sa = (P T_e / X_e + P T_d / X_d) / T_d | SMAD 3rd ed., Sec. 11.4 (not checked against the book) |
| power / solar array | array area | A = P_sa / (eta_cell S), S = 1361 W/m^2 | IAU 2015 Resolution B3 nominal total solar irradiance (Prsa et al. 2016, arXiv:1605.09788, Table 1; opened) |

`FINAL = ("battery_mass_kg", "array_area_m2")`: both are highlighted in the viewer and marked in the headless
output. The load (100 W), depth of discharge (0.3), discharge efficiency (0.9), specific energy (100 Wh/kg), path
efficiencies (0.65 eclipse, 0.85 daylight; SMAD's direct-energy-transfer values, not checked against the book) and cell
efficiency (0.28) are example values with units, not a design. The orbit-plane block (sun-synchronous inclination
from J2, node right ascension from the local time of the ascending node) and a numerical-check block that calls a
toy external program (`tools/sample_shadow.py`, run with the same Python) to count the shadow fraction point by
point, an independent method from the closed-form equation, sit beside the chain.

    python -m atoms_os.modelgraph examples/modelgraph/demo_satellite      # then open http://127.0.0.1:8770/
    python examples/modelgraph/run_headless.py                          # prints every value with its unit
    python examples/modelgraph/run_headless.py --method shadow_method=with_beta --set altitude_km=700
    python -m atoms_os.modelgraph.sweep examples/modelgraph/demo_satellite --sweep altitude_km=400:1200:200 \
        --sweep beta_deg=0:60:30 --method shadow_method=with_beta --min battery_mass_kg --min array_area_m2
        # CSV -> ./.atoms/sweeps/sweep-<UTC time>.csv unless --out is given

`--port 0` picks a free port; `--open` opens the browser; the server reloads the model when a file in its folder
changes, unless `--no-watch` is given.

Writing a model: put `FINAL` (one output name, or a tuple of names), `METHODS` and shared `INPUTS` in the package
`__init__.py`; give each block file a
docstring whose first line is its label; write each quantity as a typed function whose docstring starts with
`Description [unit]`; prefix helpers with `_`; raise `ValueError` outside the range where the physics or the data
holds (a sweep records it as a failed design). Coupled equations are solved inside one function tagged
`@tag(kind="loop")`, so the outer graph stays acyclic.

Bridging a real external tool follows the same shape as the toy block: build the exact input file text from the
node's inputs, call `toolbridge.cached_run(tool, version, text, argv=..., read=...)` with the program's real version
string (a new version must miss the cache), parse only what the node returns, and `toolbridge.record()` the receipt.
Keep the tool in a deterministic mode; a random mode would make the cache hide real differences between runs. Point
to the tool's install folder with an environment variable, never a path written in the code.

## Limitations

- Nodes shown in the viewer must return numbers; a node that returns a dict is computed but shown as empty.
- The sweep is a full grid run in one process; no sampling designs (Latin hypercube, Sobol), no parallel workers.
- `cached_run` runs one tool at a time and has no cache eviction; the cache folder grows until you delete it.
- The model reload on file change re-imports the package in the same process; a block that keeps global state or
  imports native libraries that cannot be re-imported may need a server restart.
- The viewer needs a browser with network access to the CDN the first time it loads.
- An input that a block declares in `INPUTS` but the chosen methods do not use is accepted by `run()` and ignored
  (so switching a method keeps earlier values valid); only names declared nowhere are refused. The viewer drops
  such stale names from its memory once (for example after an input is renamed in the code) and runs again.
- The Sweep tab starts with every `FINAL` output as an objective to minimise; change the sense when a headline
  output should be maximised.
- The demo's physics is deliberately simple: circular orbits, a cylindrical shadow, J2 secular rates only, no
  atmosphere; one constant load, one battery, the array at normal incidence at beginning of life with no packing,
  temperature or degradation losses, so the array area is the smallest that could do the job. The SMAD equations are
  cited by section; their page numbers were not checked. It is there to show the method, not to design a spacecraft.

## Next

- A run store: every run and sweep saved with a content hash of the model code and inputs, so a picture of a result
  can always be regenerated (connects to `atoms_os.experiments`).
- Named scenarios against a baseline, kept apart until merged.
- Sensitivity studies (Morris, Sobol) and sampled designs next to the full grid.
- Blocks that wrap real solvers (orbit propagation, finite elements) behind the same receipt pattern.
