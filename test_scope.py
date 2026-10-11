"""Scope and secret-hygiene checks for the delivered archive."""

from pathlib import Path
import zipfile

from scripts.package_n8n_repo import package_repository


ROOT = Path(__file__).resolve().parent


def test_packaged_repository_is_quote_only_and_secret_free(tmp_path):
    archive = package_repository(ROOT, tmp_path / "quote-bot.zip")

    with zipfile.ZipFile(archive) as package:
        names = set(package.namelist())
        text_names = [
            name
            for name in names
            if Path(name).suffix
            in {"", ".md", ".py", ".js", ".mjs", ".json", ".yaml", ".yml", ".sh", ".sql", ".txt"}
        ]
        contents = "\n".join(package.read(name).decode("utf-8", "ignore") for name in text_names).lower()

    assert "valorant-quote-bot-n8n/N8N_BUILD.md" in names
    assert "valorant-quote-bot-n8n/n8n/workflows/01-cycle-scheduler.json" in names
    assert "valorant-quote-bot-n8n/orchestrator/bridge.py" in names
    assert not any("knowledge/" in name for name in names)
    assert not any("__pycache__/" in name or name.endswith(".pyc") for name in names)
    assert not any(name.endswith("/.env") or name.endswith(".env") for name in names)
    forbidden = (
        "val-" + "news-worker",
        "polymarket-val-" + "news",
        "community " + "lead",
        "unconfirmed " + "lead",
    )
    assert not any(term in contents for term in forbidden)
