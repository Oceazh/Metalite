"""Tests for the durable run history (metalite.history) and `metalite history`.

Checks that a failed history write never fails a run, and that a killed run still leaves a row.
"""

from __future__ import annotations

import pytest

from metalite import history
from metalite.commands import history_cmd


@pytest.fixture
def hist(tmp_path, monkeypatch):
    """An isolated history file. Never touch the developer's real ~/.metalite."""
    monkeypatch.delenv("METALITE_HISTORY", raising=False)
    return str(tmp_path / "history.jsonl")


def add(path, module="binning", status=history.STARTED, run_id="r1", **kw):
    history.record(
        module,
        version="2.1.0",
        run_id=run_id,
        command=["metalite", module],
        status=status,
        path=path,
        **kw,
    )


# --- runs(): folding start and finish together ---------------------------------------------


def test_a_killed_run_still_leaves_a_started_row(hist, tmp_path, capsys):
    """A run with no outcome entry still appears, shown as unfinished."""
    add(hist, run_id="killed", status=history.STARTED)
    rows = history.runs(hist)
    assert len(rows) == 1 and rows[0]["status"] == history.STARTED

    # A failed history write must not fail the run.
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    add(str(blocker / "history.jsonl"))  # parent is a file: makedirs/open both fail

    # `metalite history` folds a start and a finish into one row.
    add(hist, module="binning", run_id="r1", status=history.STARTED)
    add(hist, module="binning", run_id="r1", status=history.COMPLETED, duration_seconds=3600)
    assert history_cmd.main(["--path", hist]) == 0
    out = capsys.readouterr().out
    assert "binning" in out and "ok" in out and "60m" in out
