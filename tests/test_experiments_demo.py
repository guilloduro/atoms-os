"""The heater example runs end to end and prints the expected lifecycle."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

DEMO = Path(__file__).resolve().parents[1] / "examples" / "experiments" / "heater" / "demo.py"


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_demo_transcript(tmp_path):
    out = subprocess.run([sys.executable, str(DEMO), "--workdir", str(tmp_path)], capture_output=True, text=True,
                         check=True).stdout
    assert "outlet = 9575.7 C" in out                                  # v1: rise 1000 x too large
    assert "engine/hand = 1000.0" in out
    assert "suspect: computed with EI-001" in out and "not fixed yet" in out
    assert "re-run on the fixed engine" in out
    assert "outlet = 29.56 C (hand: 29.56 C)" in out                   # 20 C + 2000 W / (0.05 kg/s * 4186 J/(kg K))
    assert "latest result is clean" in out
    assert "SUSPECT (EI-001)" in out
    assert "REFUSED ['r2.json']" in out and "(recorded): passed" in out
