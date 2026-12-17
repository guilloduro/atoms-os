"""Where a project's engine and evidence live, and the rules that are configurable per project.

A project has two places:

- ``root``: the git work tree that holds the engine (the model code) and the study scripts. Paths written in an
  experiment card (``using``, run files, tool inputs) are relative to it.
- ``home``: the folder that holds the evidence (default ``<root>/.atoms``):

      evidence.sqlite          the catalogue; rebuildable from records/, never committed
      records/<id[:2]>/<id>.json   one file per record; commit these, git merges them
      objects/<sha256>         content-addressed copies of every attached file
      experiments/<slug>/      readable PLAN.md / EXPERIMENT.md and the card JSON
      issues.json              the engine-issue register
      preregister.log.jsonl    append-only pre-registration stamps

``ATOMS_ROOT`` and ``ATOMS_HOME`` override the defaults (the current directory and ``<root>/.atoms``).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

# The record kinds the evidence store accepts unless a project sets its own.
DEFAULT_KINDS = ("simulation", "study", "research", "test_session", "test_check", "decision")

# Experiment kinds (the "kind" attribute of a card).
EXPERIMENT_KINDS = ("desk-screen", "simulation", "sweep", "optimisation", "bench-test", "research")

# Id patterns for the optional link attributes of a card. A project with another id scheme passes its own.
DEFAULT_ID_PATTERNS = {
    "requirements": r"^REQ-\d{3}$",
    "systems": r"^SYS-[A-Z0-9-]+$",
    "topic": r"^[a-z0-9][a-z0-9-]*$",
}

# Card fields that record() requires (all non-empty). "variant" is optional and not listed.
DEFAULT_REQUIRED = ("slug", "title", "question", "why", "asked_by", "hypothesis", "method", "using", "setup", "runs",
                    "results", "conclusion", "limitations", "checks", "status")

# Card fields that must exist before anything runs.
DEFAULT_PLAN_FIELDS = ("slug", "title", "question", "why", "asked_by", "hypothesis", "method", "using")


@dataclass(frozen=True)
class Project:
    root: Path
    home: Path
    engine: tuple[str, ...] = ()            # top-level module names that count as the engine; () = every .py under root
    libraries: tuple[str, ...] = ()         # installed distributions whose versions are stamped on every record
    kinds: tuple[str, ...] = DEFAULT_KINDS
    experiment_kinds: tuple[str, ...] = EXPERIMENT_KINDS
    id_patterns: dict = field(default_factory=lambda: dict(DEFAULT_ID_PATTERNS))
    required: tuple[str, ...] = DEFAULT_REQUIRED
    plan_fields: tuple[str, ...] = DEFAULT_PLAN_FIELDS
    issue_id: str = r"^EI-\d{3}$"
    require_attributes: bool = True         # plan() needs kind and hypotheses H1..Hn with the number that decides each

    @property
    def db(self) -> Path:
        return self.home / "evidence.sqlite"

    @property
    def records(self) -> Path:
        return self.home / "records"

    @property
    def objects(self) -> Path:
        return self.home / "objects"

    @property
    def experiments(self) -> Path:
        return self.home / "experiments"

    @property
    def issues_file(self) -> Path:
        return self.home / "issues.json"

    @property
    def prereg_log(self) -> Path:
        return self.home / "preregister.log.jsonl"


def project(root=None, home=None, **options) -> Project:
    """A Project from arguments, else ATOMS_ROOT / ATOMS_HOME, else the current directory and <root>/.atoms."""
    r = Path(root or os.environ.get("ATOMS_ROOT") or Path.cwd()).resolve()
    h = Path(home or os.environ.get("ATOMS_HOME") or r / ".atoms").resolve()
    for k in ("engine", "libraries", "kinds", "experiment_kinds", "required", "plan_fields"):
        if k in options:
            options[k] = tuple(options[k])
    return Project(root=r, home=h, **options)
