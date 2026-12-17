"""Every run is a recorded experiment, and a defect found in the engine marks the results it touched.

    from atoms_os.experiments import project, plan, record, scan

    proj = project(root=".", engine=("mymodel",))
    plan(card, proj)                 # before anything runs: question, why, who asked, hypotheses, method
    ... run ...
    record(card_with_results, artifacts=[("trials", "runs/trials.csv")], project=proj)
    scan(proj)                       # [(record id, origin, [issue ids])] for every latest record on a bad version

Modules: experiment (plan, record), archive (append-only SQLite store), records (one JSON file per record),
issues (engine-issue register), preregister (plan file + append-only log), gate (pre-commit check), project (config).
"""
from __future__ import annotations

from . import archive, gate, issues, preregister, records
from .archive import Archive
from .experiment import CARD_FIELDS, derive_outcome, loaded_files, plan, record, validate
from .project import Project, project


def scan(proj: Project | None = None):
    """Every latest record of the project's evidence store that an engine issue touches."""
    proj = proj or project()
    if not proj.db.is_file():
        return []
    return issues.scan(proj.db, issues.load(proj.issues_file))


__all__ = ["Archive", "CARD_FIELDS", "Project", "archive", "derive_outcome", "gate", "issues", "loaded_files", "plan",
           "preregister", "project", "record", "records", "scan", "validate"]
