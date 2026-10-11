#!/usr/bin/env python3
"""Create the reviewed, secret-free standalone n8n quote-bot archive."""

from __future__ import annotations

import argparse
from pathlib import Path, PurePosixPath
import stat
import zipfile


PACKAGE_ROOT = "valorant-quote-bot-n8n"
SKIP_TOP_LEVEL = {
    ".git",
    ".next",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "knowledge",
    "node_modules",
}
SKIP_PARTS = {"__pycache__", ".mypy_cache"}
SKIP_SUFFIXES = {".db", ".log", ".pyc", ".sqlite", ".sqlite3", ".tgz", ".zip"}
FORBIDDEN_TEXT = (
    "val-" + "news-worker",
    "polymarket-val-" + "news",
    "community " + "lead",
    "unconfirmed " + "lead",
)
TEXT_SUFFIXES = {
    "",
    ".css",
    ".html",
    ".js",
    ".json",
    ".jsx",
    ".md",
    ".mjs",
    ".py",
    ".sh",
    ".sql",
    ".toml",
    ".ts",
    ".tsx",
    ".txt",
    ".yaml",
    ".yml",
}


def _is_secret_env(path: Path) -> bool:
    name = path.name
    return name == ".env" or (name.startswith(".env.") and name != ".env.example")


def _included_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if not relative.parts:
            continue
        if relative.parts[0] in SKIP_TOP_LEVEL:
            continue
        if any(part in SKIP_PARTS for part in relative.parts):
            continue
        if path.is_symlink() or not path.is_file():
            continue
        if _is_secret_env(path) or path.suffix.lower() in SKIP_SUFFIXES:
            continue
        if path.name == ".DS_Store":
            continue
        files.append(path)
    return sorted(files, key=lambda value: value.relative_to(root).as_posix())


def _validate_scope(root: Path, files: list[Path]) -> None:
    required = {
        "N8N_BUILD.md",
        "docker-compose.yml",
        "n8n/bootstrap.mjs",
        "n8n/generate_workflows.py",
        "n8n/workflows/01-cycle-scheduler.json",
        "orchestrator/bridge.py",
        "worker/live_watch.py",
    }
    present = {path.relative_to(root).as_posix() for path in files}
    missing = sorted(required - present)
    if missing:
        raise RuntimeError(f"package is missing required files: {', '.join(missing)}")

    for path in files:
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore").lower()
        for forbidden in FORBIDDEN_TEXT:
            if forbidden in text:
                relative = path.relative_to(root).as_posix()
                raise RuntimeError(f"unrelated product material in {relative}: {forbidden}")


def package_repository(root: Path, output: Path) -> Path:
    """Build a deterministic ZIP from the reviewed source tree."""

    root = root.resolve()
    output = output.resolve()
    files = _included_files(root)
    _validate_scope(root, files)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.unlink(missing_ok=True)

    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in files:
            relative = PurePosixPath(PACKAGE_ROOT) / path.relative_to(root).as_posix()
            info = zipfile.ZipInfo(relative.as_posix(), date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            mode = stat.S_IMODE(path.stat().st_mode)
            info.external_attr = (mode & 0xFFFF) << 16
            archive.writestr(info, path.read_bytes())
    return output


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    archive = package_repository(args.root, args.output)
    print(archive)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
