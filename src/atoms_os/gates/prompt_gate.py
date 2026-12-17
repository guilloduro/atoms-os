"""Claude Code UserPromptSubmit hook: put the team's operating rules in front of the model on every prompt.

Instructions files are read once and then compete with everything else in a long context. This hook re-injects a
short rules block as ``additionalContext`` on every user prompt, so the rules are present at the moment work starts.

Rules text: the ``--rules PATH`` argument, else ``ATOMS_PROMPT_RULES``, else the bundled ``algorithm.md`` (the five-step
engineering algorithm: question requirements with a named owner, delete, simplify, accelerate, automate).

Long messages also get one extra line asking the model to answer every point, numbered. Length is measured on the
user's own words only: tagged system notes that harnesses attach to a prompt (``<tag ...>...</tag>``, for example a
subagent's hand-back message) are stripped first, so they do not count as a long message.

The hook never fails a prompt. If the rules cannot be read, or anything else goes wrong, it prints nothing and exits 0.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

DEFAULT_RULES = Path(__file__).resolve().parent / "algorithm.md"
LONG_MESSAGE_CHARS = 600
LONG_MESSAGE = "Long message: answer every point it makes, numbered, in the reply."
_NOTE = re.compile(r"<([a-z][a-z-]*)\b[^>]*>.*?</\1>", re.S)


def rules_path(arg: str | None = None) -> Path:
    return Path(arg or os.environ.get("ATOMS_PROMPT_RULES") or DEFAULT_RULES)


def own_words(prompt: str) -> str:
    """The prompt without tagged system notes."""
    return _NOTE.sub("", prompt or "")


def context_for(prompt: str, rules: str) -> str:
    text = rules.strip()
    if len(own_words(prompt).strip()) > LONG_MESSAGE_CHARS:
        text += "\n" + LONG_MESSAGE
    return text


def main(argv: list[str] | None = None) -> None:
    try:
        ap = argparse.ArgumentParser(prog="python -m atoms_os.gates.prompt_gate")
        ap.add_argument("--rules", help="text file injected on every prompt (default: bundled algorithm.md)")
        a = ap.parse_args(argv)
        rules = rules_path(a.rules).read_text(encoding="utf-8")
        try:
            data = json.loads(sys.stdin.read() or "{}")
        except ValueError:
            data = {}
        prompt = data.get("prompt", "") if isinstance(data, dict) else ""
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                 "additionalContext": context_for(str(prompt or ""), rules)}}))
    except BaseException:  # includes SystemExit from argparse: a misconfigured hook must not block the prompt
        pass
    sys.exit(0)


if __name__ == "__main__":
    main()
