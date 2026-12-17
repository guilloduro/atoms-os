"""Adapters: translate files that tools already write into claims.

Engineering tools keep their own copies of limits (a sizing script has a minimum frequency, an optimiser has a
mass cap). Those copies are where a requirement silently drifts from its source, so the checker needs to read
them. An adapter is a function ``(path) -> list[Claim]``. It only translates what the file says; it never
guesses a missing value.

Adapters are registered by name so a project can list the tool files it wants checked (see
``conflicts.load_project``) without the checker importing project-specific code. Register in Python, or ship
the adapter in its own package under the entry-point group ``atoms_os.claims.adapters``::

    from atoms_os.claims.adapters import register_adapter

    @register_adapter('my_tool_json')
    def read_my_tool(path):
        ...
        return [Claim(...), ...]

One example adapter ships with the package: ``example_sizer_json``, for the JSON design file written by a
hypothetical bracket-sizing tool. It shows the pattern; real projects register their own.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from .model import Claim, kind_from_text

Adapter = Callable[[Path], list[Claim]]

_ADAPTERS: dict[str, Adapter] = {}


def register_adapter(name: str, func: Adapter | None = None):
    """Register ``func`` under ``name``. Usable directly or as a decorator. Re-registering a name is an error."""
    def add(f: Adapter) -> Adapter:
        if name in _ADAPTERS and _ADAPTERS[name] is not f:
            raise ValueError('adapter %r is already registered' % name)
        _ADAPTERS[name] = f
        return f
    return add(func) if func is not None else add


ENTRY_POINT_GROUP = 'atoms_os.claims.adapters'


def get_adapter(name: str) -> Adapter:
    """Return the adapter registered as ``name``.

    If it is not registered yet, installed packages are searched for an entry point of that name in the group
    ``atoms_os.claims.adapters`` (``[project.entry-points."atoms_os.claims.adapters"]`` in their
    pyproject.toml), so a project can ship its adapters as a separate package.
    """
    if name not in _ADAPTERS:
        from importlib.metadata import entry_points
        for ep in entry_points(group=ENTRY_POINT_GROUP, name=name):
            register_adapter(name, ep.load())
            break
    try:
        return _ADAPTERS[name]
    except KeyError:
        raise KeyError('unknown adapter %r (registered: %s)' % (name, ', '.join(sorted(_ADAPTERS)) or 'none')) from None


def adapter_names() -> list[str]:
    return sorted(_ADAPTERS)


# --- Example adapter -------------------------------------------------------------------------------------------
# The example tool ("bracket sizer", not a real program) writes design.json with a "requirements" table:
#   {"requirements": {"f1_min_Hz": {"value": 35.0, "status": "<where the number came from>", "owner": "<role>"}}}
# The mapping below states, for each key the tool reads, which quantity it is, under which conditions, and how
# the tool uses it. In a real project those facts come from reading the tool's code (which keys gate a design).
EXAMPLE_SIZER_KEYS = {
    'f1_min_Hz': ('first_natural_frequency', 'secondary structure, launch, launcher A', '>=', 'Hz',
                  'hard gate in the sizer feasibility check'),
    'mass_max_kg': ('bracket_mass', 'bracket, flight hardware', '<=', 'kg',
                    'hard gate in the sizer feasibility check'),
}


@register_adapter('example_sizer_json')
def from_example_sizer_design(path: str | Path) -> list[Claim]:
    """Claims from the example sizer's design.json. Keys the tool does not state are skipped, not filled.

    The kind is read from the entry's ``status`` text. ``owner`` is optional in the file; when absent the claim
    has no owner, and the checker reports it.
    """
    path = Path(path)
    req = json.loads(path.read_text(encoding='utf-8')).get('requirements', {})
    out = []
    for key, (quantity, applies_to, op, unit, used_as) in EXAMPLE_SIZER_KEYS.items():
        entry = req.get(key)
        if not isinstance(entry, dict) or 'value' not in entry:
            continue
        status = str(entry.get('status', ''))
        out.append(Claim(id=path.name + ':' + key, quantity=quantity, applies_to=applies_to, op=op,
                         value=float(entry['value']), unit=unit, kind=kind_from_text(status),
                         owner=str(entry.get('owner', '')), source=status, used_as=used_as,
                         origin=str(path)))
    return out
