"""Tests for atoms_os.modelgraph: the engine, the demo model's physics, sweeps, tool receipts and the server.

Physics checks compare the demo model with numbers worked out by hand or published elsewhere; the method
checks enforce the rule that a new method reproduces the old one where they overlap.
"""
import http.client
import json
import math
import os
import shutil
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest

pytest.importorskip("hamilton")

from atoms_os.modelgraph import Model, describe, results, run  # noqa: E402
from atoms_os.modelgraph import figures, toolbridge  # noqa: E402
from atoms_os.modelgraph.model import unload  # noqa: E402

DEMO = Path(__file__).resolve().parents[1] / "examples" / "modelgraph" / "demo_satellite"
R_WGS84 = 6378.137


@pytest.fixture(autouse=True)
def atoms_home(tmp_path, monkeypatch):
    """Every test caches tool runs under its own tmp_path, never in the working directory."""
    monkeypatch.setenv("ATOMS_HOME", str(tmp_path / ".atoms"))
    return tmp_path / ".atoms"


@pytest.fixture(scope="module")
def demo():
    return Model(DEMO)


def make_package(root: Path, name: str, files: dict) -> Path:
    """Write a small model package into tmp_path."""
    pkg = root / name
    pkg.mkdir(parents=True)
    for rel, text in files.items():
        f = pkg / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(textwrap.dedent(text), encoding="utf-8")
    unload(name)
    return pkg


# ---------- demo physics against hand calculations and published values ----------

def test_kepler_period_at_500_km_matches_hand_calculation(demo):
    # Hand: r = 6378.137 + 500 = 6878.137 km; r^3 = 3.25396e11 km^3; r^3/mu = 8.16347e5 s^2;
    # sqrt = 903.519 s; T = 2 pi * 903.519 = 5676.98 s = 94.616 min.
    v = run(demo, demo.config(), {"altitude_km": 500.0})["values"]
    assert v["orbital_period_min"] == pytest.approx(94.616, abs=1e-3)


def test_sun_synchronous_inclination_matches_landsat_8(demo):
    # Published: Landsat 8 flies a sun-synchronous orbit at 705 km with 98.2 deg inclination (USGS Landsat 8
    # mission page). The model's circular J2-only orbit must agree to the printed decimal.
    v = run(demo, demo.config({"plane": "sun_synchronous"}), {"altitude_km": 705.0})["values"]
    [(_, _, model_value, status)] = figures.check_rows([("SSO 705 km", "98.2", v["inclination_deg"])])
    assert status == "match", model_value


def test_shadow_fraction_beta_zero_matches_hand_calculation(demo):
    # Hand: R/r = 6378.137 / 6878.137 = 0.927306; asin = 1.18715 rad; / pi = 0.37788.
    v = run(demo, demo.config({"shadow_method": "beta_zero"}), {"altitude_km": 500.0})["values"]
    assert v["shadow_fraction"] == pytest.approx(0.37788, abs=1e-5)
    assert v["eclipse_min_per_orbit"] == pytest.approx(0.37788 * 94.616, abs=1e-2)


def test_with_beta_method_reproduces_beta_zero_method_at_beta_zero(demo):
    for h in (300.0, 500.0, 1200.0):
        old = run(demo, demo.config({"shadow_method": "beta_zero"}), {"altitude_km": h})["values"]
        new = run(demo, demo.config({"shadow_method": "with_beta"}), {"altitude_km": h, "beta_deg": 0.0})["values"]
        assert new["shadow_fraction"] == pytest.approx(old["shadow_fraction"], rel=1e-12)


def test_no_shadow_above_the_critical_beta_angle(demo):
    h = 500.0
    beta_star = math.degrees(math.asin(R_WGS84 / (R_WGS84 + h)))  # 68.0 deg at 500 km
    cfg = demo.config({"shadow_method": "with_beta"})
    assert run(demo, cfg, {"altitude_km": h, "beta_deg": beta_star + 0.5})["values"]["shadow_fraction"] == 0.0
    assert run(demo, cfg, {"altitude_km": h, "beta_deg": beta_star - 0.5})["values"]["shadow_fraction"] > 0.0


def test_eclipse_and_sunlit_minutes_add_up_to_the_period(demo):
    # Hand: T_e = 0.37788 * 94.616 = 35.754 min; T_d = 94.616 - 35.754 = 58.863 min.
    v = run(demo, demo.config(), {"altitude_km": 500.0})["values"]
    assert v["eclipse_min_per_orbit"] == pytest.approx(35.754, abs=1e-3)
    assert v["sunlit_min_per_orbit"] == pytest.approx(58.863, abs=1e-3)
    assert v["eclipse_min_per_orbit"] + v["sunlit_min_per_orbit"] == pytest.approx(v["orbital_period_min"], rel=1e-12)


def test_battery_energy_and_mass_match_hand_calculation(demo):
    # Hand, 500 km, beta 0, example inputs: E = 100 W * (35.754 / 60) h / (0.3 * 0.9)
    #   = 100 * 0.59590 / 0.27 = 59.590 / 0.27 = 220.70 Wh; m = 220.70 / 100 Wh/kg = 2.2070 kg.
    v = run(demo, demo.config(), {"altitude_km": 500.0})["values"]
    assert v["battery_energy_wh"] == pytest.approx(220.70, abs=0.01)
    assert v["battery_mass_kg"] == pytest.approx(2.2070, abs=1e-4)


def test_array_power_and_area_match_hand_calculation(demo):
    # Hand: P_sa = (100 * 35.754 / 0.65 + 100 * 58.863 / 0.85) / 58.863 = (5500.6 + 6925.1) / 58.863 = 211.09 W;
    #       A = 211.09 / (0.28 * 1361) = 211.09 / 381.08 = 0.5539 m^2.
    v = run(demo, demo.config(), {"altitude_km": 500.0})["values"]
    assert v["array_power_w"] == pytest.approx(211.09, abs=0.01)
    assert v["array_area_m2"] == pytest.approx(0.5539, abs=1e-4)


def test_power_chain_scales_with_the_load(demo):
    base = run(demo, demo.config(), {})["values"]
    double = run(demo, demo.config(), {"load_power_w": 200.0})["values"]
    for k in ("battery_energy_wh", "battery_mass_kg", "array_power_w", "array_area_m2"):
        assert double[k] == pytest.approx(2 * base[k], rel=1e-12), k


def test_no_eclipse_needs_no_battery_and_the_array_runs_only_the_load(demo):
    # Above beta* there is no shadow: no battery energy, and P_sa = P_load / X_d = 100 / 0.85 = 117.65 W.
    beta_star = math.degrees(math.asin(R_WGS84 / (R_WGS84 + 500.0)))
    v = run(demo, demo.config({"shadow_method": "with_beta"}), {"altitude_km": 500.0, "beta_deg": beta_star + 1})["values"]
    assert v["eclipse_min_per_orbit"] == 0.0 and v["battery_mass_kg"] == 0.0
    assert v["array_power_w"] == pytest.approx(100 / 0.85, rel=1e-12)
    assert v["array_area_m2"] == pytest.approx(100 / 0.85 / (0.28 * 1361), rel=1e-12)


def test_method_choice_reaches_the_power_sizing(demo):
    # The "any Sun angle" method reproduces beta = 0 there, and a larger beta means a shorter eclipse,
    # so a smaller battery.
    old = run(demo, demo.config({"shadow_method": "beta_zero"}), {})["values"]
    cfg = demo.config({"shadow_method": "with_beta"})
    at_zero = run(demo, cfg, {"beta_deg": 0.0})["values"]
    at_40 = run(demo, cfg, {"beta_deg": 40.0})["values"]
    for k in ("battery_mass_kg", "array_area_m2"):
        assert at_zero[k] == pytest.approx(old[k], rel=1e-12)
    assert at_40["battery_mass_kg"] < at_zero["battery_mass_kg"]


def test_power_inputs_out_of_range_are_errors_not_numbers(demo):
    for bad in ({"depth_of_discharge": 0.0}, {"cell_efficiency": 1.5}, {"battery_specific_energy_wh_kg": 0.0}):
        assert "error" in run(demo, demo.config(), bad), bad


def test_impossible_sun_synchronous_orbit_is_an_error_not_a_number(demo):
    r = run(demo, demo.config({"plane": "sun_synchronous"}), {"altitude_km": 8000.0})
    assert "error" in r and "sun-synchronous" in r["error"]


# ---------- external tool bridge: deterministic, cached, with a receipt ----------

def test_tool_receipt_cache_miss_then_hit_and_agrees_with_closed_form(demo, atoms_home):
    cfg = demo.config({"shadow_method": "with_beta"})
    first = run(demo, cfg, {"beta_deg": 20.0})
    second = run(demo, cfg, {"beta_deg": 20.0})
    [r1] = [r for r in first["runs"] if r["node"] == "shadow_fraction_sampled"]
    [r2] = [r for r in second["runs"] if r["node"] == "shadow_fraction_sampled"]
    assert r1["runs"][0]["cache"].startswith("miss") and r2["runs"][0]["cache"] == "hit"
    assert r1["runs"][0]["result_sha256"] == r2["runs"][0]["result_sha256"]
    assert first["values"]["shadow_fraction_sampled"] == second["values"]["shadow_fraction_sampled"]
    assert Path(r1["runs"][0]["input_file"]).is_relative_to(atoms_home)
    assert abs(first["values"]["shadow_check_difference"]) < 1e-4  # 36,000 samples


def test_cached_run_failure_raises_and_keeps_stderr(tmp_path):
    with pytest.raises(RuntimeError, match="failed"):
        toolbridge.cached_run("broken", "0", "x = 1\n",
                              argv=lambda i, o: [sys.executable, "-c", "import sys; sys.exit('boom')"],
                              read=lambda o: None, cache_dir=tmp_path)
    [err] = list(tmp_path.glob("broken/*/stderr.txt"))
    assert "boom" in err.read_text()


# ---------- the graph is read from the code ----------

def test_graph_has_every_function_once_with_a_unit(demo):
    g = describe(demo, demo.config())
    names = {n["name"] for n in g["nodes"]}
    assert g["finals"] == ["battery_mass_kg", "array_area_m2"] and set(g["finals"]) <= names
    assert g["final"] == "battery_mass_kg"
    for n in g["nodes"]:
        assert n["unit"], f"{n['name']} has no unit"
        if n["input"]:
            assert n["source"], f"input {n['name']} has no source"
    # every public function of every block is a node (a method suffix __x names one variant of the node)
    import inspect
    for mod in demo.modules:
        for fname, f in inspect.getmembers(mod, inspect.isfunction):
            if f.__module__ == mod.__name__ and not fname.startswith("_"):
                base = fname.split("__")[0]
                assert base in names or "__" in fname, fname
    blocks = {b["id"] for b in g["blocks"]}
    assert {"orbit", "orbit.light", "orbit.plane", "power", "power.battery", "power.array", "numeric_check"} <= blocks
    assert not {"money", "network", "operations"} & blocks


def test_inputs_live_in_the_innermost_block_that_uses_them(demo):
    g = describe(demo, demo.config({"plane": "fixed"}))
    by = {n["name"]: n for n in g["nodes"]}
    assert by["inclination_set_deg"]["block"] == "orbit.plane"
    assert by["earth_radius_km"]["block"] == ""  # used by several top-level blocks
    assert "j2_earth" not in by  # the fixed-plane method does not need J2


def test_results_window_reproduces_its_checks(demo):
    for block in ("orbit", "power"):
        r = results(demo, demo.config(), {}, block)
        tables = [it for sec in r["sections"] for it in sec["items"] if it["type"] == "table"]
        assert tables and all(row[-1] == "match" for t in tables for row in t["rows"]), block


def test_final_may_name_one_output_or_several(tmp_path):
    one = make_package(tmp_path, "mg_final_one", {
        "__init__.py": '"""One"""\nFINAL = "b"\nINPUTS = {"a": (1.0, "m", "a", "example value")}\n'
                       'def b(a: float) -> float:\n    """B [m]"""\n    return a\n'
                       'def c(a: float) -> float:\n    """C [m]"""\n    return a\n'})
    g = describe(Model(one), {})
    assert g["final"] == "b" and g["finals"] == ["b"]
    two = make_package(tmp_path, "mg_final_two", {
        "__init__.py": '"""Two"""\nFINAL = ("b", "c")\nINPUTS = {"a": (1.0, "m", "a", "example value")}\n'
                       'def b(a: float) -> float:\n    """B [m]"""\n    return a\n'
                       'def c(a: float) -> float:\n    """C [m]"""\n    return a\n'})
    g = describe(Model(two), {})
    assert g["final"] == "b" and g["finals"] == ["b", "c"]


def test_input_declared_twice_is_refused(tmp_path):
    pkg = make_package(tmp_path, "mg_dup_model", {
        "__init__.py": '"""Dup"""\nINPUTS = {"a": (1.0, "m", "a", "example value")}\n',
        "b.py": '"""B"""\nINPUTS = {"a": (2.0, "m", "a", "example value")}\n'
                'def c(a: float) -> float:\n    """C [m]"""\n    return a\n',
    })
    with pytest.raises(ValueError, match="declared twice"):
        Model(pkg)


# ---------- sweeps and Pareto fronts ----------

def brute_force_front(rows, objectives):
    """Designs no other design is at least as good as on every objective and better on one."""
    def key(row):
        return [(-row[o] if s == "max" else row[o]) for o, s in objectives.items()]
    F = [key(r) for r in rows]
    front = []
    for i, a in enumerate(F):
        if not any(all(b[k] <= a[k] for k in range(len(a))) and any(b[k] < a[k] for k in range(len(a)))
                   for j, b in enumerate(F) if j != i):
            front.append(i)
    return front


def test_grid_values_include_stop_without_drift():
    from atoms_os.modelgraph.sweep import grid_values
    assert grid_values(0.0, 1.0, 0.1) == [round(i / 10, 12) for i in range(11)]
    assert grid_values(0.0, 1.05, 0.1)[-1] == 1.0
    with pytest.raises(ValueError):
        grid_values(1.0, 0.0, 0.1)


def test_sweep_pareto_matches_brute_force_three_objectives(tmp_path):
    pytest.importorskip("pymoo")
    from atoms_os.modelgraph.sweep import run_sweep
    pkg = make_package(tmp_path, "mg_pareto_model", {
        "__init__.py": '"""Pareto test model"""\n'
                       'INPUTS = {"x": (0.5, "-", "x", "example value"), "y": (0.5, "-", "y", "example value")}\n',
        "f.py": '''\
            """Objectives"""
            import math
            def f1(x: float) -> float:
                """first [-]"""
                return x
            def f2(x: float, y: float) -> float:
                """second [-]"""
                return (1 - x) ** 2 + y
            def f3(x: float, y: float) -> float:
                """third [-]"""
                return math.sin(5 * y) + x * y
            ''',
    })
    m = Model(pkg)
    objectives = {"f1": "min", "f2": "min", "f3": "max"}
    res = run_sweep(m, m.config(), {}, {"x": (0, 1, 0.05), "y": (0, 1, 0.05)}, objectives)
    assert res["designs"] == 441 and len(res["rows"]) == 441 and not res["failed"]
    assert res["pareto"] == brute_force_front(res["rows"], objectives)
    assert all(res["rank"][i] == 0 for i in res["pareto"])


def test_sweep_of_demo_model_pareto_and_failed_designs(demo):
    pytest.importorskip("pymoo")
    from atoms_os.modelgraph.sweep import run_sweep
    cfg = demo.config({"shadow_method": "with_beta"})
    objectives = {"battery_mass_kg": "min", "array_area_m2": "min", "orbital_period_min": "max"}
    res = run_sweep(demo, cfg, {}, {"altitude_km": (400, 1200, 200), "beta_deg": (0, 60, 30)}, objectives)
    assert len(res["rows"]) == 15
    assert res["pareto"] == brute_force_front(res["rows"], objectives)
    bad = run_sweep(demo, demo.config(), {}, {"altitude_km": (5000, 8000, 1000)}, {})
    assert len(bad["failed"]) >= 1 and all("sun-synchronous" in f["error"] for f in bad["failed"])
    with pytest.raises(ValueError, match="Unknown input: no_such_input"):
        run_sweep(demo, cfg, {}, {"no_such_input": (0, 1, 1)}, {})
    with pytest.raises(ValueError, match="changes nothing"):   # declared, but beta_zero does not use it
        run_sweep(demo, demo.config({"shadow_method": "beta_zero"}), {}, {"beta_deg": (0, 10, 10)}, {})


# ---------- server: graph over HTTP, Host and Origin checks ----------

@pytest.fixture(scope="module")
def server():
    from atoms_os.modelgraph.server import make_server
    srv, app = make_server(DEMO, port=0, load_now=True)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv.server_address[1], app
    srv.shutdown()
    srv.server_close()


def request(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    h = {"Host": f"127.0.0.1:{port}"}
    if body is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    c.request(method, path, body=data, headers=h)
    r = c.getresponse()
    out = r.status, r.read()
    c.close()
    return out


def test_server_graph_lists_every_node_with_unit_and_value(server):
    port, app = server
    status, raw = request(port, "POST", "/api/run", {"inputs": {"altitude_km": 500}, "config": {}})
    assert status == 200
    r = json.loads(raw)
    names = {n["name"] for n in r["graph"]["nodes"]}
    expected = {n["name"] for n in describe(app.model, app.model.config())["nodes"]}
    assert names == expected
    assert all(n["unit"] for n in r["graph"]["nodes"])
    assert set(r["values"]) == names
    assert r["values"]["orbital_period_min"] == pytest.approx(94.616, abs=1e-3)


def test_server_refuses_foreign_host_and_origin(server):
    port, _ = server
    body = {"inputs": {}, "config": {}}
    assert request(port, "POST", "/api/run", body, {"Host": f"attacker.example:{port}"})[0] == 403
    assert request(port, "GET", "/", headers={"Host": "attacker.example"})[0] == 403
    assert request(port, "POST", "/api/run", body, {"Origin": "http://attacker.example"})[0] == 403
    assert request(port, "POST", "/api/run", body, {"Origin": f"http://localhost:{port}"})[0] == 200


def test_server_refuses_non_json_head_and_unlisted_files(server):
    port, _ = server
    assert request(port, "POST", "/api/run", b"{}", {"Content-Type": "text/plain"})[0] == 415
    assert request(port, "HEAD", "/")[0] == 405
    for path in ("/server.py", "/../model.py", "/check_layout.js", "/api/unknown"):
        assert request(port, "GET", path)[0] == 404, path
    status, page = request(port, "GET", "/")
    assert status == 200 and b"integrity=\"sha384-" in page and b"vendor/" not in page


def test_server_sweep_endpoint(server):
    pytest.importorskip("pymoo")
    port, _ = server
    status, raw = request(port, "POST", "/api/sweep", {
        "inputs": {}, "config": {}, "ranges": {"altitude_km": [400, 800, 200]},
        "objectives": {"battery_mass_kg": "min"}})
    r = json.loads(raw)
    assert status == 200 and len(r["rows"]) == 3 and len(r["pareto"]) == 1


# ---------- layout acceptance check (needs Node.js and elkjs) ----------

def test_layout_has_no_overlaps_or_lines_through_cards(demo, tmp_path):
    node = shutil.which("node")
    elk = os.environ.get("ELKJS_PATH")
    if not node or not elk:
        pytest.skip("needs node and ELKJS_PATH pointing at elkjs 0.12.0 lib/elk.bundled.js")
    script = Path(__file__).resolve().parents[1] / "src" / "atoms_os" / "modelgraph" / "check_layout.js"
    for cfg in (demo.config(), demo.config({"shadow_method": "with_beta", "plane": "fixed"})):
        g = tmp_path / "graph.json"
        g.write_text(json.dumps(describe(demo, cfg)))
        out = subprocess.run([node, str(script), str(g), elk], capture_output=True, text=True, timeout=120).stdout
        assert out.startswith("OK"), out


# ---------- review findings: refuse what would otherwise be silently wrong ----------

def test_run_refuses_a_misspelled_input_and_suggests_the_close_name(demo):
    r = run(demo, demo.config(), {"altitud_km": 700.0})
    assert "error" in r and "altitud_km" in r["error"] and "altitude_km" in r["error"]
    assert r["unknown_inputs"] == ["altitud_km"]


def test_run_accepts_a_declared_input_the_chosen_methods_do_not_use(demo):
    # beta_deg is declared but the beta_zero method does not need it: accepted, not an error
    r = run(demo, demo.config({"shadow_method": "beta_zero"}), {"beta_deg": 10.0})
    assert "values" in r and "beta_deg" not in r["values"]


def test_sweep_refuses_a_misspelled_fixed_input_with_close_matches(demo):
    from atoms_os.modelgraph.sweep import run_sweep
    with pytest.raises(ValueError, match="altitude_km"):
        run_sweep(demo, demo.config(), {"altitud_km": 700.0}, {"altitude_km": (400, 600, 100)}, {})
    with pytest.raises(ValueError, match="altitude_km"):
        run_sweep(demo, demo.config(), {}, {"altitud_km": (400, 600, 100)}, {})


def test_sweep_cli_writes_its_csv_under_atoms_home_not_the_working_folder(tmp_path, monkeypatch, atoms_home):
    pytest.importorskip("pymoo")
    from atoms_os.modelgraph import sweep
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    out = sweep.main([str(DEMO), "--sweep", "altitude_km=400:600:100"])
    assert Path(out).is_relative_to(atoms_home / "sweeps") and Path(out).suffix == ".csv"
    assert list(work.iterdir()) == []
    assert len(Path(out).read_text(encoding="utf-8").splitlines()) == 4   # header + 3 designs
    chosen = tmp_path / "elsewhere" / "s.csv"
    assert Path(sweep.main([str(DEMO), "--sweep", "altitude_km=400:600:100", "--out", str(chosen)])) == chosen
    assert chosen.is_file()


def raw_post(port, content_length, timeout=5):
    """POST with a hand-written Content-Length and no body; returns the status code (None on timeout)."""
    import socket
    s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    try:
        s.sendall((f"POST /api/run HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Type: application/json\r\n"
                   f"Content-Length: {content_length}\r\n\r\n").encode())
        data = s.recv(200)
    except TimeoutError:
        return None
    finally:
        s.close()
    return int(data.split()[1]) if data else None


def test_server_refuses_negative_oversized_or_garbled_content_length(server):
    port, _ = server
    assert raw_post(port, -1) == 400
    assert raw_post(port, 1_000_001) == 413
    assert raw_post(port, "abc") == 400


def test_toolbridge_doc_describes_the_pattern_without_provenance():
    assert "production bridge" not in (toolbridge.__doc__ or "")


def test_server_reports_a_misspelled_input_instead_of_ignoring_it(server):
    port, _ = server
    status, raw = request(port, "POST", "/api/run", {"inputs": {"altitud_km": 700}, "config": {}})
    r = json.loads(raw)
    assert status == 200 and r["unknown_inputs"] == ["altitud_km"] and "altitude_km" in r["error"]
