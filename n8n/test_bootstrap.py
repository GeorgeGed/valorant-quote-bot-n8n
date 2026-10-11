"""Behavioral tests for the n8n credential/workflow bootstrap."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import stat
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = ROOT / "n8n" / "bootstrap.mjs"
NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="node is required")
def test_bootstrap_removes_temporary_credentials_when_n8n_import_fails(
    tmp_path: Path,
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_n8n = bin_dir / "n8n"
    fake_n8n.write_text("#!/bin/sh\nexit 23\n", encoding="utf-8")
    fake_n8n.chmod(fake_n8n.stat().st_mode | stat.S_IXUSR)

    temp_root = tmp_path / "tmp"
    temp_root.mkdir()
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
            "TMPDIR": str(temp_root),
            "QUOTE_CORE_TOKEN": "c" * 48,
            "N8N_OPERATOR_TOKEN": "o" * 48,
        }
    )

    result = subprocess.run(
        [NODE, str(BOOTSTRAP)],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 23
    assert list(temp_root.glob("vqd-bootstrap-*")) == []
