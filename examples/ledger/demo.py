"""Ledger demo: record a few synthetic engineering events, verify the hash chain, show that an edit made behind the
ledger's back is detected, and that a cut tail is detected only against an anchor kept elsewhere.

    python examples/ledger/demo.py            # works in a temporary folder, leaves nothing behind
    python examples/ledger/demo.py --keep DIR # writes DIR/ledger.sqlite and keeps it

All events are made-up examples (a bracket under a static load); no real data.
"""
import argparse
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

try:
    from atoms_os import ledger
except ImportError:  # running from a clone without installing
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
    from atoms_os import ledger


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", help="folder to keep the demo ledger in")
    a = ap.parse_args()
    work = Path(a.keep) if a.keep else Path(tempfile.mkdtemp(prefix="atoms-ledger-demo-"))
    work.mkdir(parents=True, exist_ok=True)
    db = work / "ledger.sqlite"
    try:
        print(f"ledger: {db if a.keep else '<temporary folder>/ledger.sqlite'}")
        ledger.emit("requirements", "decision", "example-bracket", "max deflection 0.5 mm (owner: example design lead)",
                    detail={"reason": "example: mating part tolerance"}, db=db)
        ledger.emit("fea-solver", "run", "example-bracket", "static load case, 200 N at the tip", verdict="PASS",
                    metrics={"max_deflection_mm": 0.31, "max_stress_mpa": 84.0}, source_key="run:example-001", db=db)
        again = ledger.emit("fea-solver", "run", "example-bracket", "same run imported twice", source_key="run:example-001", db=db)
        print(f"re-import of run:example-001 -> {again} (idempotent: nothing written)")
        ledger.emit("reviewer", "check", "example-bracket", "deflection margin checked by hand calculation", verdict="PASS",
                    metrics={"hand_calc_mm": 0.29}, db=db)
        for e in ledger.events(db=db):
            print(f"  #{e['seq']} {e['action']:<8} {e['subject']} | {e['summary']} | {e['verdict'] or ''} | {e['hash'][:12]}")
        ok, n = ledger.verify(db)
        print(f"verify original: {'OK' if ok else 'BROKEN'} ({n} valid events)")

        con = sqlite3.connect(db)
        try:
            con.execute("UPDATE events SET verdict='FAIL' WHERE seq=2")
        except sqlite3.IntegrityError as e:
            print(f"UPDATE through SQL refused: {e}")
        con.close()

        copy = work / "tampered-copy.sqlite"
        shutil.copy(db, copy)
        con = sqlite3.connect(copy)
        con.execute("DROP TRIGGER ledger_no_update")  # someone with file access removes the guard...
        con.execute("UPDATE events SET metrics='{\"max_deflection_mm\": 0.21, \"max_stress_mpa\": 84.0}' WHERE seq=2")
        con.commit()
        con.close()
        report = ledger.audit(copy)
        print(f"verify tampered copy: {'OK' if report['ok'] else 'NOT OK'} ({report['valid']} valid events)")
        for f in report["findings"]:
            print(f"  finding: {f}")

        # Cutting the newest event leaves a chain that still checks out. Only an anchor (count + head hash) kept
        # somewhere the ledger's writers cannot change reveals it. Here the anchor is just a variable.
        anchor = ledger.anchor(db)
        print(f"anchor: {anchor['count']} events, head {anchor['head'][:12]}")
        cut = work / "truncated-copy.sqlite"
        shutil.copy(db, cut)
        con = sqlite3.connect(cut)
        con.execute("DROP TRIGGER ledger_no_delete")
        con.execute("DELETE FROM events WHERE seq=3")
        con.executescript("CREATE TRIGGER ledger_no_delete BEFORE DELETE ON events "
                          "BEGIN SELECT RAISE(ABORT, 'the ledger is append-only'); END;")
        con.close()
        ok, n = ledger.verify(cut)
        print(f"verify truncated copy without the anchor: {'OK' if ok else 'NOT OK'} ({n} valid events)")
        report = ledger.audit(cut, expected_head=anchor["head"], expected_count=anchor["count"])
        print(f"verify truncated copy against the anchor: {'OK' if report['ok'] else 'NOT OK'}")
        for f in report["findings"]:
            print(f"  finding: {f}")
    finally:
        if not a.keep:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
