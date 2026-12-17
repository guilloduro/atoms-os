"""Engineering claims and a deterministic conflict checker.

A claim is one stated value of one quantity under stated conditions, with an owner and a source. The checker
reads every claim a project states (needs files written by people, plus the copies of limits that tools keep in
their own files) and reports where they disagree or where a soft value is treated as a hard one.

    from atoms_os.claims import load_needs, check
    findings = check(load_needs('needs/bracket.toml'))

Command line: ``python -m atoms_os.claims.conflicts <project folder>``.
MCP server:   ``python -m atoms_os.claims.mcp_server --project <project folder>``.
"""
from .adapters import adapter_names, get_adapter, register_adapter
from .model import KINDS, Claim, kind_from_text, load_needs

_LAZY = {'check', 'conditions', 'load_project', 'run'}


def __getattr__(name):
    # The checker is imported on first use, so ``python -m atoms_os.claims.conflicts`` runs the module once
    # (an eager import here makes runpy warn that the module was already imported).
    if name in _LAZY:
        from . import conflicts
        return getattr(conflicts, name)
    raise AttributeError('module %r has no attribute %r' % (__name__, name))


__all__ = ['KINDS', 'Claim', 'adapter_names', 'check', 'conditions', 'get_adapter', 'kind_from_text',
           'load_needs', 'load_project', 'register_adapter', 'run']
