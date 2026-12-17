"""Numerical check (external tool)

A box that calls an external program, the way a model calls a solver or an environment code it does not
contain. The bridge is deterministic and cached: the cache key is the SHA-256 of the tool's version plus the
exact input file, so the same inputs return the same number without running the program again, and the
receipt (program, input and output files, data hash, seconds, cache hit or miss) travels with the value.

The toy program here is Python itself running tools/sample_shadow.py. A real bridge has the same shape:
replace the command, the input text and the output parser.
"""
import hashlib
import sys
from pathlib import Path

from hamilton.function_modifiers import tag

from atoms_os.modelgraph import toolbridge

INPUTS = {
    "shadow_samples": (36000.0, "-", "Points the toy tool samples around the orbit", "example value"),
}

_TOOL = Path(__file__).resolve().parent / "tools" / "sample_shadow.py"


def _tool_version():
    """The tool's version string plus a hash of its source, so editing the program invalidates the cache."""
    return "1.0+" + hashlib.sha256(_TOOL.read_bytes()).hexdigest()[:12]


def _read(path):
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.startswith("shadow_fraction"):
            return float(line.split("=", 1)[1])
    raise ValueError(f"no shadow_fraction in {path}")


@tag(kind="tool", tool="sample_shadow 1.0 (toy external program, run with this Python)")
def shadow_fraction_sampled(orbit_radius_km: float, earth_radius_km: float, sun_beta_deg: float,
                            shadow_samples: float) -> float:
    """Share of each orbit in shadow, counted point by point by an external program [-]
    f ~ (points inside the shadow cylinder) / (points sampled)
    Same cylindrical shadow as the model, different method (sampling instead of a closed form)."""
    text = (f"orbit_radius_km = {orbit_radius_km!r}\nearth_radius_km = {earth_radius_km!r}\n"
            f"beta_deg = {sun_beta_deg!r}\nsamples = {int(shadow_samples)}\n")
    value, receipt = toolbridge.cached_run(
        "sample_shadow", _tool_version(), text,
        argv=lambda inp, out: [sys.executable, "-I", str(_TOOL), str(inp), str(out)],
        read=_read)
    toolbridge.record("shadow_fraction_sampled", kind="tool", runs=[receipt])
    return value


def shadow_check_difference(shadow_fraction_sampled: float, shadow_fraction: float) -> float:
    """Sampled minus closed-form shadow fraction [-]
    delta = f_sampled - f   (about 1 / samples or less when both are right)"""
    return shadow_fraction_sampled - shadow_fraction
