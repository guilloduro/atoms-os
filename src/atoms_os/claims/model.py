"""Claims: one stated value of one quantity under stated conditions, with who owns it and where it came from.

A claim is the smallest unit the checker reasons about. Claims come from two places:

* project needs files (``needs/*.toml``, one ``[[need]]`` table per claim), written by people;
* adapters that translate files a tool already writes (see ``atoms_os.claims.adapters``).

An adapter only translates; it never guesses a value. The kind of a claim comes from its source text: a guide
that calls a value a recommendation yields a recommendation, a value marked as an assumption yields an
assumption. Keeping the kind explicit lets the checker question a soft value that is being used as a hard limit.
"""
from __future__ import annotations

import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path

KINDS = frozenset({'requirement', 'recommendation', 'assumption', 'design_choice'})

# Fields a needs-file entry must state. A missing field is an error, never a default.
REQUIRED = ('id', 'quantity', 'applies_to', 'op', 'value', 'unit', 'kind', 'owner', 'source')


@dataclass(frozen=True)
class Claim:
    """One value of one quantity under stated conditions.

    ``applies_to`` holds the conditions as comma-separated words (for example
    ``"secondary structure, launch, launcher A"``). Two claims are about the same thing only when both the
    quantity and the set of condition words match.
    """
    id: str
    quantity: str
    applies_to: str
    op: str
    value: float
    unit: str
    kind: str
    owner: str
    source: str
    used_as: str | None = None    # how a tool consumes it, e.g. "hard gate in sizer feasibility check"; None if only stated
    origin: str = ''              # file the claim was read from
    binding: bool | None = None   # False: the owner decided it does not bind (``decision`` says which decision)
    decision: str | None = None   # id or summary of the decision that set ``binding``

    def as_dict(self) -> dict:
        return asdict(self)


def kind_from_text(text: str) -> str:
    """Classify a source text. A value is treated as binding unless its own source says otherwise."""
    t = text.lower()
    if 'assumption' in t:
        return 'assumption'
    if 'recommendation' in t or 'recommended' in t:
        return 'recommendation'
    return 'requirement'


def load_needs(path: str | Path, origin: str | None = None) -> list[Claim]:
    """Read a project needs file (TOML, ``[[need]]`` tables).

    Refuses incomplete entries instead of filling gaps: every field in ``REQUIRED`` must be present (an empty
    owner or source is allowed so the checker can report it), ``kind`` must be one of ``KINDS`` and ``value``
    must be a number. Extra keys such as ``statement`` or ``confidence`` are allowed and ignored here.
    ``origin`` overrides the path recorded on each claim (callers pass a project-relative path).
    """
    path = Path(path)
    data = tomllib.loads(path.read_text(encoding='utf-8'))
    out = []
    for i, n in enumerate(data.get('need', [])):
        missing = [k for k in REQUIRED if k not in n]
        if missing:
            raise ValueError('%s need %d (%s) misses %s' % (path.name, i + 1, n.get('id', '?'), ', '.join(missing)))
        if n['kind'] not in KINDS:
            raise ValueError('%s: unknown kind %r (expected one of %s)' % (n['id'], n['kind'], ', '.join(sorted(KINDS))))
        if isinstance(n['value'], bool) or not isinstance(n['value'], (int, float)):
            raise ValueError('%s: value must be a number, got %r' % (n['id'], n['value']))
        if 'binding' in n and not isinstance(n['binding'], bool):
            raise ValueError('%s: binding must be true or false' % n['id'])
        fields = {k: n[k] for k in REQUIRED}
        fields['value'] = float(fields['value'])
        out.append(Claim(**fields, used_as=n.get('used_as'), origin=origin or str(path),
                         binding=n.get('binding'), decision=n.get('decision')))
    return out
