"""Git pre-push hook: every push becomes one event in the ledger (``atoms_os.ledger``), in push order.

Each event keeps what is needed to find and undo a change later: repository, remote, branch, old and new commit,
the commits pushed (sha, time, subject) and the files they changed (with added and deleted line counts). The
summary is one line, for example ``"2 commits: Add bracket drawing"``; everything else is in the event's detail.

    python -m atoms_os.gates.push_trace install <repo> [<repo> ...] [--db PATH]
        writes a pre-push hook into each repository (its worktrees share it). With --db the hook records into that
        ledger; without it the hook follows the one ledger path rule of atoms-os (atoms_os.ledger.default_db):
        ATOMS_LEDGER_DB, else $CLAUDE_PROJECT_DIR/.atoms/ledger.sqlite, else .atoms/ledger.sqlite in the directory
        git runs the hook from (the top of the working tree).
    python -m atoms_os.gates.push_trace backfill <repo> [--db PATH]
        records pushes made before the hook was installed, from the remote-tracking reflogs
    (git runs it as: push_trace.py record <remote> <url>, with "<local ref> <sha> <remote ref> <sha>" lines on stdin)

A push is never blocked: any failure prints "push trace: not recorded (...)" and the push goes on.

What is not stored: e-mail addresses, credentials (user info is stripped from remote URLs) and absolute local paths.
The repository is identified by its folder name (``repo_dir``) and its cleaned remote URL; a remote on the local disk
(a path or ``file://`` URL) is stored as ``local:<folder name>``. Times (event time and commit times) are converted
to UTC. The ``actor`` (which client ran the push) is a heuristic from environment variables and is marked as a guess
in the detail.

Idempotent: the source key is ``push:<repo>:<remote>:<remote ref>:<new sha>``, so a backfill and a hook recording the
same push produce one event.
"""
from __future__ import annotations

import argparse
import datetime
import os
import re
import subprocess
import sys
from pathlib import Path

try:
    from atoms_os import ledger
except ImportError:  # run as a plain script from a clone: put src/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from atoms_os import ledger

ZERO = "0" * 40
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
MARK = "atoms-os push trace (atoms_os.gates.push_trace)"
MAX_COMMITS, MAX_FILES = 200, 500
HOOK_RECORDED_BY = "pre-push hook"
BACKFILL_RECORDED_BY = "backfill from the remote-tracking reflog"


def git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.stdout.strip() if r.returncode == 0 else None


_SCP = re.compile(r"^(?:[^@/\\]+@)?[^@/\\:]{2,}:")  # git@host:org/repo (a one-letter "host" is a drive)


def clean_url(url: str) -> str:
    """A remote URL safe to store: user info (``user:token@``) removed from ``scheme://`` URLs, and a remote on the
    local disk (a path or ``file://`` URL) reduced to ``local:<folder name>`` so no local path is stored. An scp-like
    ``git@host:org/repo`` address is kept as it is (``git`` is a user name, not a secret)."""
    url = (url or "").strip()
    if not url:
        return ""
    if "://" in url and not url.lower().startswith("file://"):
        url = re.split(r"[?#]", url, maxsplit=1)[0]  # query strings and fragments can carry tokens
        return re.sub(r"^([a-zA-Z][a-zA-Z0-9+.-]*://)[^/@]*@", r"\1", url)
    if "://" not in url and _SCP.match(url):
        user, at, rest = url.partition("@")
        return rest if at and ":" in user else url  # "user:secret@host:path" keeps only "host:path"
    name = re.split(r"[/\\]", url.rstrip("/\\"))[-1]
    return "local:" + name


def utc(text: str | None) -> str | None:
    """An ISO 8601 time with an offset, converted to UTC; text that does not parse is returned unchanged."""
    try:
        t = datetime.datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return text
    return t.astimezone(datetime.timezone.utc).isoformat(timespec="seconds") if t.tzinfo else text


def repo_name(repo, url) -> str:
    m = re.search(r"([^/\\:]+?)(?:\.git)?/?$", clean_url(url))
    return m.group(1) if m else Path(git(repo, "rev-parse", "--show-toplevel") or repo).name


def client() -> str:
    """Which client ran the push, guessed from the environment of the push."""
    if os.environ.get("CLAUDECODE"):
        return "Claude Code"
    if any(k.startswith("CODEX_") for k in os.environ):
        return "Codex"
    return "person or other tool"


def known(repo, sha) -> bool:
    return sha != ZERO and git(repo, "cat-file", "-e", sha + "^{commit}") is not None


def commits_and_files(repo, remote, old, new):
    """Commits pushed (newest first) and the files they changed between old and new."""
    if new == ZERO:
        return [], []
    rng = [f"{old}..{new}"] if known(repo, old) else [new, "--not", f"--remotes={remote}"]
    log = git(repo, "log", f"--max-count={MAX_COMMITS}", "--format=%H%x1f%aI%x1f%s", *rng) or ""
    commits = [dict(zip(("sha", "time", "subject"), line.split("\x1f"))) for line in log.splitlines() if line]
    for c in commits:
        c["time"] = utc(c.get("time"))
    if known(repo, old):
        base = old
    elif commits:
        oldest = commits[-1]["sha"]
        base = git(repo, "rev-parse", "--verify", "--quiet", oldest + "^") or EMPTY_TREE
    else:
        return commits, []
    files = []
    for line in (git(repo, "diff", "--numstat", base, new) or "").splitlines()[:MAX_FILES]:
        a, d, path = line.split("\t", 2)
        files.append({"path": path, "added": int(a) if a.isdigit() else 0, "deleted": int(d) if d.isdigit() else 0})
    return commits, files


def _detail(repo, name, remote, url, local_ref, remote_ref, branch, old, new, commits, files, recorded_by):
    return {
        "repo": name, "repo_dir": Path(git(repo, "rev-parse", "--show-toplevel") or Path(repo).resolve()).name,
        "remote": remote,
        "url": clean_url(url), "local_ref": local_ref, "remote_ref": remote_ref, "branch": branch, "old": old,
        "new": new, "commits": commits, "files": files,
        "truncated": len(commits) >= MAX_COMMITS or len(files) >= MAX_FILES,
        "recorded_by": recorded_by, "who_is_a_guess": True,
    }


def event(repo, remote, url, local_ref, new, remote_ref, old, time=None, recorded_by=HOOK_RECORDED_BY, db=None):
    name = repo_name(repo, url)
    branch = re.sub(r"^refs/(heads|tags)/", "", remote_ref)
    commits, files = commits_and_files(repo, remote, old, new)
    if new == ZERO:
        summary = "deleted " + branch
    elif commits:
        summary = f"{len(commits)} commit{'s' if len(commits) != 1 else ''}: {commits[0]['subject']}"
    else:
        summary = "no new commits"
    metrics = {"commits": len(commits), "files": len(files), "added": sum(f["added"] for f in files),
               "deleted": sum(f["deleted"] for f in files)}
    actor = client() if recorded_by == HOOK_RECORDED_BY else "unknown (from reflog)"
    return ledger.emit(actor, "push", f"{name} {branch}", summary, metrics=metrics,
                       detail=_detail(repo, name, remote, url, local_ref, remote_ref, branch, old, new, commits, files,
                                      recorded_by),
                       source_key=f"push:{name}:{remote}:{remote_ref}:{new}", time=time, db=db)


def record(remote, url, lines, repo=None, db=None) -> None:
    repo = Path(repo) if repo else Path.cwd()
    for line in lines:
        parts = line.split()
        if len(parts) == 4:
            local_ref, new, remote_ref, old = parts
            event(repo, remote, url, local_ref, new, remote_ref, old, db=db)


def backfill(repo, db=None) -> int:
    """Past pushes from the remote-tracking reflogs: entries git wrote as "update by push", oldest first."""
    n = 0
    for remote in (git(repo, "remote") or "").split():
        url = git(repo, "remote", "get-url", remote) or ""
        for ref in (git(repo, "for-each-ref", "--format=%(refname)", f"refs/remotes/{remote}/") or "").split():
            if ref.endswith("/HEAD"):
                continue
            log = git(repo, "reflog", "show", "--date=iso-strict", "--format=%H%x1f%gd%x1f%gs", ref) or ""
            entries = [line.split("\x1f") for line in log.splitlines() if line.count("\x1f") == 2]
            entries.reverse()  # oldest first
            for i, (sha, selector, message) in enumerate(entries):
                if message != "update by push":
                    continue
                old = entries[i - 1][0] if i > 0 else ZERO
                time = utc(re.search(r"@\{(.+)\}$", selector).group(1))
                branch = ref[len(f"refs/remotes/{remote}/"):]
                remote_ref = "refs/heads/" + branch
                if old == ZERO:  # what came before is not in the reflog: record the push, invent no commits
                    name = repo_name(repo, url)
                    seq = ledger.emit("unknown (from reflog)", "push", f"{name} {branch}",
                                      "first push in the reflog (earlier history not known)",
                                      metrics={"commits": 0, "files": 0, "added": 0, "deleted": 0},
                                      detail=_detail(repo, name, remote, url, "", remote_ref, branch, ZERO, sha, [], [],
                                                     BACKFILL_RECORDED_BY),
                                      source_key=f"push:{name}:{remote}:{remote_ref}:{sha}", time=time, db=db)
                else:
                    seq = event(repo, remote, url, "", sha, remote_ref, old, time=time,
                                recorded_by=BACKFILL_RECORDED_BY, db=db)
                n += seq is not None
    return n


HOOK = """#!/bin/sh
# {mark}: records this push in the ledger. It never blocks the push.
{env}printf '%s\\n' "$(cat)" | "{python}" "{script}" record "$1" "$2" || true
exit 0
"""


def install(repo, db=None):
    """Write the pre-push hook. Refuses (and changes nothing) when core.hooksPath is set or another pre-push hook
    exists that this tool did not write. Re-installing over its own hook is allowed and idempotent."""
    if git(repo, "config", "--get", "core.hooksPath"):
        return False, f"{repo}: core.hooksPath is set; kept as it is, hook not installed"
    common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common:
        return False, f"{repo}: not a git repository"
    hook = Path(common) / "hooks" / "pre-push"
    env = f'ATOMS_LEDGER_DB="{Path(db).resolve().as_posix()}"; export ATOMS_LEDGER_DB\n' if db else ""
    text = HOOK.format(mark=MARK, env=env, python=Path(sys.executable).as_posix(),
                       script=Path(__file__).resolve().as_posix())
    if hook.exists() and MARK not in hook.read_text(encoding="utf-8", errors="replace"):
        return False, f"{hook}: another pre-push hook exists; kept it, not installed"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(text, encoding="utf-8", newline="\n")
    os.chmod(hook, 0o755)
    return True, f"installed {hook}"


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["record"]:
        try:
            record(argv[1], argv[2], sys.stdin.read().splitlines())
        except Exception as e:  # tracing must never stop a push
            print(f"push trace: not recorded ({type(e).__name__}: {e})", file=sys.stderr)
        return 0
    ap = argparse.ArgumentParser(prog="python -m atoms_os.gates.push_trace", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("install", help="write the pre-push hook into one or more repositories")
    i.add_argument("repos", nargs="+")
    i.add_argument("--db", help="ledger file the hook records into")
    b = sub.add_parser("backfill", help="record past pushes from the remote-tracking reflogs")
    b.add_argument("repo")
    b.add_argument("--db", help="ledger file")
    a = ap.parse_args(argv)
    if a.cmd == "install":
        results = [install(Path(r), a.db) for r in a.repos]
        for _, msg in results:
            print(msg)
        return 0 if all(ok for ok, _ in results) else 1
    print(f"{backfill(Path(a.repo), a.db)} pushes added")
    return 0


if __name__ == "__main__":
    sys.exit(main())
