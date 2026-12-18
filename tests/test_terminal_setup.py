"""Source-only and API invariants for the terminal-only, globally installed CLI."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


def test_browser_ui_assets_are_removed_from_repo_and_packaging():
    assert not (ROOT / "app" / "static").exists()
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "[tool.setuptools.package-data]" not in pyproject
    assert "static/*" not in pyproject and "static/**/*" not in pyproject


def test_removed_browser_routes_return_404_on_both_apps():
    from app.main import app as minimal_app
    from app.main_enhanced import app as enhanced_app

    paths = ("/", "/dashboard", "/life", "/static/index.html", "/static/approvals.js", "/static/live_voice.js")
    for application in (minimal_app, enhanced_app):
        with TestClient(application) as client:
            for path in paths:
                assert client.get(path).status_code == 404, (application.title, path)


def test_global_terminal_installer_source_contract():
    source = (ROOT / "scripts" / "install-aether-terminal.ps1").read_text(encoding="utf-8")
    assert "#Requires -Version 5.1" in source
    assert '$ErrorActionPreference = "Stop"' in source
    assert "[switch]$Remove" in source
    assert "aether.cmd" in source
    assert '"aether"' in source  # POSIX launcher for Git Bash
    assert ".venv\\Scripts\\python.exe" in source
    assert "aether_cli.py" in source
    assert '[Environment]::SetEnvironmentVariable("Path"' in source
    assert "setx " not in source.lower()
    assert "Start-Process" not in source  # install/remove never launches the app
    assert "Remove-Item" in source
    assert "probeExit" in source  # verifies the generated launcher with --help


def test_sign_in_session_launches_terminal_without_backend_or_browser():
    source = (ROOT / "scripts" / "start-aether-session.ps1").read_text(encoding="utf-8")
    assert "start-aether-terminal.ps1" in source
    assert 'Start-Process -FilePath "powershell.exe"' in source
    for forbidden in ("uvicorn", "Invoke-RestMethod", "SkipBrowser", "Start-Process \"http", "start-windows.ps1"):
        assert forbidden not in source


def test_installers_wire_the_global_terminal_command():
    installer = (ROOT / "INSTALL-AETHER.ps1").read_text(encoding="utf-8")
    assert "scripts\\install-aether-terminal.ps1" in installer
    assert "UI: http://127.0.0.1:8000" not in installer
    assert "Global command: aether" in installer
    assert "start-aether-session.ps1" in installer

    setup = (ROOT / "scripts" / "setup-windows.ps1").read_text(encoding="utf-8")
    assert "install-aether-terminal.ps1" in setup
    assert "http://127.0.0.1:8000" not in setup
    assert "global 'aether' terminal command" in setup

    validate = (ROOT / "scripts" / "setup-and-validate.ps1").read_text(encoding="utf-8")
    assert "scripts\\start-aether-terminal.ps1" in validate
    assert "http://127.0.0.1:8000 and test" not in validate

    live_voice = (ROOT / "scripts" / "setup-live-voice.ps1").read_text(encoding="utf-8")
    assert 'scripts\\start-aether-terminal.ps1' in live_voice
    assert 'scripts\\start-windows.ps1' not in live_voice


def test_uninstall_removes_global_launcher_and_path_entry():
    source = (ROOT / "scripts" / "uninstall-aether.ps1").read_text(encoding="utf-8")
    assert "install-aether-terminal.ps1" in source
    assert "-Remove" in source
    assert "SetEnvironmentVariable(\"Path\"" in source


def test_start_windows_is_documented_as_optional_api_backend():
    source = (ROOT / "scripts" / "start-windows.ps1").read_text(encoding="utf-8")
    assert "optional AETHER HTTP API backend" in source
    assert "does not need this backend" in source
    assert "browser UI" not in source
    assert "in your browser" not in source


def test_readme_documents_terminal_only_global_command():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "app/static" not in readme
    assert "install-aether-terminal.ps1" in readme
    assert "Global terminal command" in readme
    assert "GET /` — browser chat UI" not in readme


def test_settings_anchor_relative_env_and_db_paths_to_repo_root(monkeypatch, tmp_path):
    from app.core.config import Settings

    assert Settings.model_config["env_file"] == str(ROOT / ".env")

    monkeypatch.setenv("AETHER_DB_PATH", "data/custom-test.sqlite3")
    assert Path(Settings().aether_db_path) == ROOT / "data" / "custom-test.sqlite3"

    absolute = tmp_path / "absolute.sqlite3"
    monkeypatch.setenv("AETHER_DB_PATH", str(absolute))
    assert Path(Settings().aether_db_path) == absolute

    monkeypatch.setenv("AETHER_DB_PATH", ":memory:")
    assert Settings().aether_db_path == ":memory:"
