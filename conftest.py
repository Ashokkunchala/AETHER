"""Repository-wide pytest hooks.

Every session gets its own basetemp directory under ``.pytest-tmp/``.

pytest deletes a *given* ``--basetemp`` at session start (``rm_rf`` then
``mkdir``). The shared ``--basetemp=.pytest-tmp`` that used to live in
``addopts`` therefore made concurrent sessions destroy each other's live
``tmp_path`` trees: the losing session failed while creating fixtures with
``PermissionError: [WinError 5]`` / ``FileNotFoundError`` on another session's
files, reported as an ERROR in an otherwise unrelated test. Per-process
directories remove the shared mutable state; stale leftovers from crashed runs
are pruned by age.
"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent
BASETEMP_ROOT = REPO_ROOT / ".pytest-tmp"
# A session is minutes long; anything older than this is a crashed run.
STALE_AFTER_SECONDS = 6 * 60 * 60


def _prune_stale(base: Path) -> None:
    """Best-effort removal of leftover directories from dead sessions."""
    cutoff = time.time() - STALE_AFTER_SECONDS
    try:
        children = list(base.iterdir())
    except OSError:
        return
    for child in children:
        try:
            if child.is_dir() and child.stat().st_mtime < cutoff:
                shutil.rmtree(child, ignore_errors=True)
        except OSError:
            continue


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Give this session a collision-free basetemp before tmpdir reads it.

    Runs before ``_pytest.tmpdir.pytest_configure``, which is where
    ``TempPathFactory.from_config`` snapshots ``config.option.basetemp``.
    An explicit ``--basetemp`` pointing anywhere other than the shared
    ``.pytest-tmp`` is respected untouched.
    """
    given = config.option.basetemp
    if given is not None and Path(given).resolve() != BASETEMP_ROOT.resolve():
        return
    BASETEMP_ROOT.mkdir(parents=True, exist_ok=True)
    _prune_stale(BASETEMP_ROOT)
    config.option.basetemp = str(BASETEMP_ROOT / f"run-{os.getpid()}")
