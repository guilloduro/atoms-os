"""Acceptance tests for atoms_os.agents.staffing: a team sheet holds a selection only and the SHA-256 of the original
prompt, which sits byte for byte in its own file; the lead runs first and last; members run in capped batches; every
rule catches its fault."""
import copy
import json
import shutil
from pathlib import Path

import pytest

from atoms_os import agents
from atoms_os.agents import staffing as st

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "agents"
PROMPT = "Check the example bracket test plan.\r\nKeep it   short!  \n\tand cite what you open"
TEAM = [("test-engineer", "owns the test procedure and its acceptance check"),
        ("requirements-engineer", "owns the requirement each test proves"),
        ("reviewer", "checks the plan against the requirements")]


@pytest.fixture
def env(tmp_path):
    shutil.copytree(EXAMPLE / "roster", tmp_path / "roster")
    rules = agents.load_rules(EXAMPLE / "rules.json")
    pf = tmp_path / "prompt.txt"
    pf.write_bytes(PROMPT.encode("utf-8"))
    return tmp_path, agents.roster(tmp_path / "roster"), st.config(rules), pf


def good_sheet(folder):
    """A valid sheet as :func:`staffing.load` returns it, with its prompt copy written in ``folder``."""
    (Path(folder) / "s.prompt.txt").write_bytes(PROMPT.encode("utf-8"))
    return {"prompt_sha256": st.sha(PROMPT), "prompt_file": "s.prompt.txt", "date": "2026-01-01",
            "team": [{"role": r, "why": w, "model": "large"} for r, w in TEAM], "lead": "test-engineer",
            "selected_by": "reviewer", "_path": str(Path(folder) / "s.json")}


def test_good_sheet_passes_and_the_lead_runs_first_and_last(env):
    d, members, cfg, _ = env
    good = lambda: good_sheet(d)  # noqa: E731
    s = good()
    assert st.problems(s, members, cfg) == []
    assert cfg["parallel"] == 2
    assert st.plan(s, 2) == [["test-engineer"], ["requirements-engineer", "reviewer"], ["test-engineer"]]
    assert st.plan(s, 1) == [["test-engineer"], ["requirements-engineer"], ["reviewer"], ["test-engineer"]]
    alone = dict(good(), team=[good()["team"][2]])
    del alone["lead"]
    assert st.problems(alone, members, cfg) == [] and st.lead_of(alone) == "reviewer"
    assert st.plan(alone, 2) == [["reviewer"]], "a one-person team is one run"


def test_every_rule_catches_its_fault(env):
    d, members, cfg, _ = env
    copy_file = d / "s.prompt.txt"
    cases = {
        "changed after it was copied": lambda s: copy_file.write_bytes(PROMPT.replace("short", "long").encode()),
        "prompt: missing (empty)": lambda s: copy_file.write_bytes(b"  \n"),
        "prompt: missing (no prompt_file)": lambda s: s.pop("prompt_file"),
        "only the configured staffer": lambda s: s.update(selected_by="test-engineer"),
        "selects the profiles, the lead": lambda s: s.update(order=["reviewer"]),
        "lead: missing": lambda s: s.pop("lead"),
        "not a member of the team": lambda s: s.update(lead="founder"),
        "not allowed": lambda s: s["team"][0].update(task="write the procedure"),
        "not an agent on the roster": lambda s: s["team"][0].update(role="barista"),
        "team: empty": lambda s: s.update(team=[]),
        "'why' missing": lambda s: s["team"][1].update(why="short"),
        "appears twice": lambda s: s["team"].append(dict(s["team"][0])),
        "model 'huge' must be one of": lambda s: s["team"][2].update(model="huge"),
    }
    for needle, change in cases.items():
        s = copy.deepcopy(good_sheet(d))
        change(s)
        p = st.problems(s, members, cfg)
        assert any(needle in x for x in p), (needle, p)
    human = copy.deepcopy(good_sheet(d))
    human["team"][1]["role"] = "founder"  # a person is not staffed as an agent run
    assert any("not an agent" in x for x in st.problems(human, members, cfg))


def test_pick_writes_only_a_valid_selection_and_keeps_the_prompt_bytes(env):
    d, members, cfg, pf = env
    sheet = d / "teams" / "s.json"
    assert st.pick(sheet, pf, TEAM, None, members, cfg) and not sheet.exists()  # three members, no lead: nothing written
    assert st.pick(sheet, pf, TEAM, "test-engineer", members, cfg, today="2026-01-01") == []
    s = st.load(sheet)
    assert st.prompt_text(s) == PROMPT and "\r\n" in st.prompt_text(s) and s["prompt_sha256"] == st.sha(PROMPT)
    assert set(s) - {"_path"} == st.SHEET_KEYS and s["selected_by"] == "reviewer" and s["date"] == "2026-01-01"
    assert all(m["model"] == "large" for m in s["team"])
    solo = d / "solo.json"
    assert st.pick(solo, pf, [TEAM[0]], None, members, cfg) == [] and st.load(solo)["lead"] == "test-engineer"


def test_briefs_hand_the_prompt_untouched_and_differ_by_run(env):
    d, members, cfg, pf = env
    sheet_path = d / "teams" / "s.json"
    st.pick(sheet_path, pf, TEAM, "test-engineer", members, cfg)
    s = st.load(sheet_path)
    folder = d / "teams" / "s"
    member = st.brief(s, "reviewer", members, cfg, d / "roster")
    assert member == st.brief(s, "reviewer", members, cfg, d / "roster"), "same inputs, same brief"
    assert "<<<\n" + PROMPT + "\n>>>" in member, "the prompt must appear byte for byte"
    assert str(d / "roster" / "reviewer.md") in member and str(folder / "test-engineer.md") in member
    assert str(folder / "reviewer.md") in member and "- test-engineer (LEAD):" in member
    start = st.brief(s, "test-engineer", members, cfg, d / "roster")
    assert "LEAD of this team" in start and "give each member its part" in start and "<<<\n" + PROMPT + "\n>>>" in start
    close = st.brief(s, "test-engineer", members, cfg, d / "roster", close=True)
    assert "closing run" in close and "'Answer'" in close and "<<<\n" + PROMPT + "\n>>>" in close
    with pytest.raises(ValueError, match="only the lead closes"):
        st.brief(s, "reviewer", members, cfg, close=True)
    with pytest.raises(ValueError, match="not on this team"):
        st.brief(s, "founder", members, cfg)
    (d / "teams" / s["prompt_file"]).write_bytes((PROMPT + " (edited)").encode("utf-8"))
    with pytest.raises(ValueError, match="SHA-256"):
        st.brief(s, "reviewer", members, cfg)


def test_cli_pick_check_plan_brief(env, capsys):
    d, _, _, pf = env
    sheet = d / "teams" / "s.json"
    common = ["--roster", str(d / "roster"), "--rules", str(EXAMPLE / "rules.json")]
    assert st.main(["pick", str(sheet), "--prompt-file", str(pf), "--role", "barista", "--why",
                    "makes the coffee for the team"] + common) == 1
    assert "not an agent" in capsys.readouterr().out and not sheet.exists()
    args = ["pick", str(sheet), "--prompt-file", str(pf)]
    for role, why in TEAM:
        args += ["--role", role, "--why", why]
    assert st.main(args + ["--lead", "test-engineer", "--model", "small"] + common) == 0
    assert "OK" in capsys.readouterr().out
    assert json.loads(sheet.read_text(encoding="utf-8"))["team"][2]["model"] == "small"  # --model belongs to the last --role
    assert st.main(["check", str(sheet)] + common) == 0 and "passes" in capsys.readouterr().out
    assert st.main(["plan", str(sheet)] + common) == 0
    out = capsys.readouterr().out
    assert "run 1: test-engineer [large]" in out and "run 2: requirements-engineer [large] + reviewer [small]" in out
    assert st.main(["brief", str(sheet), "reviewer"] + common) == 0
    assert PROMPT.replace("\r\n", "\n").split("\n")[0] in capsys.readouterr().out


# ---------------------------------------------------------------- review regressions

def test_prompt_lives_in_its_own_file_and_check_rehashes_it(env):
    d, members, cfg, pf = env
    sheet_path = d / "teams" / "s.json"
    assert st.pick(sheet_path, pf, TEAM, "test-engineer", members, cfg) == []
    raw = json.loads(sheet_path.read_text(encoding="utf-8"))
    assert "prompt" not in raw and raw["prompt_sha256"] == st.sha(PROMPT)  # the hash is not stored next to the text
    copy_path = sheet_path.parent / raw["prompt_file"]
    assert copy_path.read_bytes() == PROMPT.encode("utf-8")
    s = st.load(sheet_path)
    assert st.problems(s, members, cfg) == [] and "<<<\n" + PROMPT + "\n>>>" in st.brief(s, "reviewer", members, cfg)
    copy_path.write_bytes(PROMPT.replace("short", "long").encode("utf-8"))  # an edit to the stored prompt ...
    assert any("SHA-256" in x for x in st.problems(st.load(sheet_path), members, cfg))  # ... is caught on check
    with pytest.raises(ValueError, match="SHA-256"):
        st.brief(st.load(sheet_path), "reviewer", members, cfg)
    copy_path.unlink()
    assert any("prompt" in x and "missing" in x for x in st.problems(st.load(sheet_path), members, cfg))


def test_only_the_configured_staffer_selects(env):
    d, members, cfg, pf = env
    sheet_path = d / "teams" / "s.json"
    p = st.pick(sheet_path, pf, TEAM, "test-engineer", members, cfg, by="test-engineer")
    assert any("selected_by" in x for x in p) and not sheet_path.exists()
    assert st.pick(sheet_path, pf, TEAM, "test-engineer", members, cfg) == []
    raw = json.loads(sheet_path.read_text(encoding="utf-8"))
    raw["selected_by"] = "test-engineer"
    sheet_path.write_text(json.dumps(raw), encoding="utf-8")
    assert any("selected_by" in x for x in st.problems(st.load(sheet_path), members, cfg))
    assert any("staffer" in x for x in st.problems(st.load(sheet_path), members, dict(cfg, staffer=None)))
