"""Packaging invariants, not execution on the owner's machine."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_reviewed_installer_pinned_fresh_folder_and_no_automatic_launch():
    source = (ROOT / 'scripts/install-aether-reviewed.ps1').read_text(encoding='utf-8')
    assert "'__AETHER_BUILD_COMMIT__'" in source
    assert "'^[0-9a-f]{40}$'" in source
    assert 'archive/$commit.zip' in source
    assert 'DOWNLOAD AETHER' in source and 'INSTALL REVIEWED PACKAGES' in source
    assert "-cne 'DOWNLOAD AETHER'" in source and "-cne 'INSTALL REVIEWED PACKAGES'" in source
    assert 'Destination already exists. No overwrite allowed.' in source
    assert '-NoApiKeyPrompt' in source
    assert 'NewGuid()' in source
    for forbidden in ('Register-ScheduledTask', 'Set-NetFirewall', 'Start-Process', 'start-windows.ps1', 'install-aether-startup.ps1', 'git reset', 'git clean', 'Uninstall'):
        assert forbidden not in source
    assert source.count('Remove-Item') == 1
    assert 'Remove-Item -LiteralPath $tempRoot' in source


def test_ci_builds_and_uploads_exact_windows_payload_without_running_it():
    workflow = (ROOT / '.github/workflows/tests.yml').read_text(encoding='utf-8')
    assert "Replace('__AETHER_BUILD_COMMIT__', $env:GITHUB_SHA)" in workflow
    assert '-InstallerPath' in workflow and '-SelfTest' in workflow
    assert 'dist/AETHER-Setup.exe' in workflow and 'dist/AETHER-Source.zip' in workflow
    assert 'name: aether-windows-setup' in workflow
    assert 'name: aether-android-debug-apk' in workflow
    assert 'SHA256SUMS.txt' in workflow and 'SOURCE-COMMIT.txt' in workflow
    assert 'retention-days: 14' in workflow
    assert '& .\\dist\\AETHER-Setup.exe' not in workflow
    assert 'git archive --format=zip --output=dist/AETHER-Source.zip HEAD' in workflow


def test_binary_guide_is_honest_about_setup_vs_standalone():
    guide = (ROOT / 'docs/INSTALLABLE-FILES.md').read_text(encoding='utf-8')
    assert 'not a standalone' in guide and 'unsigned' in guide
    assert 'do not bypass unexplained' in guide
    assert 'not an offline installer' in guide and '14 days' in guide
    assert 'same successful run' in guide


def test_stop_script_targets_only_aether_own_processes():
    ps1 = (ROOT / 'scripts/stop-aether.ps1').read_text(encoding='utf-8')
    bat = (ROOT / 'STOP-AETHER.bat').read_text(encoding='utf-8')
    assert 'SupportsShouldProcess' in ps1 and '-RemoveAutoStart' in ps1
    assert 'AETHER Personal AI' in ps1 and 'app\\.main_enhanced' in ps1 and 'aether_cli' in ps1
    # Identity is always a full path: this install's own interpreter, or its own start script.
    assert '.venv\\Scripts\\python.exe' in ps1 and '.venv\\Scripts\\pythonw.exe' in ps1
    assert 'start-aether-terminal.ps1' in ps1 and 'start-aether-session.ps1' in ps1
    assert '[System.StringComparison]::OrdinalIgnoreCase' in ps1
    # Never an image-name kill and never a process-tree kill: both reach unrelated programs.
    for forbidden in ('taskkill', '/IM ', 'Stop-Process -Name', '/T '):
        assert forbidden not in ps1
    # A process that cannot be proven to be AETHER's is printed and left running.
    assert 'left running' in ps1 and 'Not stopped' in ps1
    # Stops processes only. It must not delete install files.
    assert 'Remove-Item -Recurse' not in ps1
    assert 'stop-aether.ps1' in bat and '-RemoveAutoStart' in bat
    assert 'EnableDelayedExpansion' in bat
