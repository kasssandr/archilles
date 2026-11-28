"""GPU detection must not import torch when the answer is already known.

The MCP server detects hardware before it answers its first request, and a
client probing for MCP 2026-07-28 waits only about three seconds before it
falls back to a legacy session. Importing torch alone takes longer than that.
"""

import subprocess
import sys
from pathlib import Path

import pytest

from src.archilles import hardware

REPO = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("value, hidden", [
    ("-1", True),
    ("", True),
    (" -1 ", True),
    ("0", False),
    ("0,1", False),
    (None, False),
])
def test_cuda_hidden(monkeypatch, value, hidden):
    if value is None:
        monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    else:
        monkeypatch.setenv("CUDA_VISIBLE_DEVICES", value)
    assert hardware._cuda_hidden() is hidden


def test_hidden_gpu_reports_no_cuda(monkeypatch):
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "-1")
    assert hardware._get_gpu_info() == (False, None, None, False)


@pytest.mark.skipif(sys.platform == "darwin", reason="MPS needs torch on macOS")
def test_detect_hardware_with_hidden_gpu_never_imports_torch():
    # A fresh interpreter: torch may already be loaded in the test process.
    code = (
        "import sys; from src.archilles.hardware import detect_hardware; "
        "detect_hardware(); print('torch' in sys.modules)"
    )
    env = {**__import__("os").environ, "CUDA_VISIBLE_DEVICES": "-1"}
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO, env=env,
        capture_output=True, text=True, timeout=120,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "False"
