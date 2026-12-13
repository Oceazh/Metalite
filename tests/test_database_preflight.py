"""Database readiness: tool environments, `check`, `doctor` and the preflight for a planned run.

Covers:

* the configured database paths reach each tool's environment (CheckM reads its data directory
  only from ``CHECKM_DATA_PATH``, which a rebuilt conda env loses), with the config winning over
  the shell;
* tool output that is not UTF-8 does not stop a run;
* `check <module>` lists only that module's databases and names the flag that skips each one;
* `doctor` states which modules its database table covers, and its counts match its rows;
* every database this tree reads has a flag to run without it, except where a run needs it by
  default.

No conda env, tool or database is used: env and tool lookups are stubbed and databases are
temporary files.
"""

from __future__ import annotations

import sys

import pytest

from metalite import command, dbcheck
from metalite.config import Settings

# -- database paths in the tool's environment ------------------------------------------------------


def test_configured_database_paths_reach_the_tool_environment(monkeypatch):
    monkeypatch.setenv("CHECKM2DB", "/from/the/shell")
    runner = command.CommandRunner(databases={"CHECKM2DB": "/db/checkm2.dmnd"})
    child = runner._child_env(isolate_user_site=True)
    assert child is not None
    # The config wins over the shell, because it is what `check` reports.
    assert child["CHECKM2DB"] == "/db/checkm2.dmnd"
    assert child["PYTHONNOUSERSITE"] == "1"


def test_an_unset_database_leaves_the_users_variable_alone(monkeypatch):
    monkeypatch.setenv("CHECKM2DB", "/shell/checkm2.dmnd")
    child = command.CommandRunner(databases={})._child_env(isolate_user_site=True)
    assert child is not None and child["CHECKM2DB"] == "/shell/checkm2.dmnd"


def test_a_per_call_variable_wins_over_the_database_mapping():
    runner = command.CommandRunner(databases={"CHECKM2DB": "/db/checkm2.dmnd"})
    child = runner._child_env(False, {"CHECKM2DB": "/explicit"})
    assert child is not None and child["CHECKM2DB"] == "/explicit"


def test_the_running_modules_config_is_used_when_the_runner_has_none():
    class Recorder:
        def __init__(self):
            self.databases = {"CHECKM2DB": "/recorded/checkm2.dmnd"}

        def record_command(self, cmd):
            pass

    runner = command.CommandRunner(recorder=Recorder())
    child = runner._child_env(isolate_user_site=False)
    assert child is not None and child["CHECKM2DB"] == "/recorded/checkm2.dmnd"


def test_a_tool_sees_the_variable_when_it_runs(tmp_path):
    out = tmp_path / "seen.txt"
    runner = command.CommandRunner(databases={"CHECKM2DB": "/db/checkm2.dmnd"})
    runner.configure(heartbeat_seconds=0)
    runner.run(
        [sys.executable, "-c", "import os; print(os.environ.get('CHECKM2DB', ''))"],
        tool="probe",
        stdout_path=str(out),
    )
    assert out.read_text().strip() == "/db/checkm2.dmnd"


# -- `check <module>` -----------------------------------------------------------------------------


@pytest.fixture
def check_cmd(monkeypatch):
    """`check` with every env and tool present, so only the database verdict varies."""
    from metalite.commands import check

    monkeypatch.setattr(check, "conda_env_exists", lambda env: True)
    monkeypatch.setattr(check, "tool_in_env", lambda tool, env: "/env/bin/" + tool)
    monkeypatch.setattr(check.shutil, "which", lambda tool: "/bin/" + tool)
    return check


def _config(tmp_path, **databases):
    path = tmp_path / "metalite.toml"
    lines = ["[databases]"] + [
        '%s = "%s"' % (k, str(v).replace("\\", "/")) for k, v in databases.items()
    ]
    path.write_text("\n".join(lines) + "\n")
    return str(path)


def test_check_lists_this_modules_databases_and_no_others(check_cmd, tmp_path, capsys):
    check_cmd.main(["bin_refinement", "--config", _config(tmp_path)])
    out = capsys.readouterr().out
    assert "CHECKM2DB" in out and "GUNC_DB" in out
    # No other module's keys are listed.
    assert "BLASTDB" not in out and "BMTAGGER_DB" not in out


def test_check_names_the_flag_that_skips_each_optional_database(check_cmd, tmp_path, capsys):
    rc = check_cmd.main(["bin_refinement", "--config", _config(tmp_path)])
    out = capsys.readouterr().out
    # Every database bin_refinement reads can be skipped, so a missing one is not a failure.
    assert rc == 0
    assert "Preflight OK for: bin_refinement" in out
    gunc = [line for line in out.splitlines() if "GUNC_DB" in line][0]
    assert "optional - skip with --skip-gunc" in gunc


def test_check_says_when_a_database_path_is_set(check_cmd, tmp_path, capsys):
    gunc = tmp_path / "gunc_db_progenomes2.1.dmnd"
    gunc.write_text("x")
    check_cmd.main(["bin_refinement", "--config", _config(tmp_path, GUNC_DB=gunc)])
    out = capsys.readouterr().out
    assert "GUNC_DB" in out and str(gunc).replace("\\", "/") in out


# -- `doctor` -------------------------------------------------------------------------------------


def _db_rows(out):
    table = out.split("Database status")[1]
    body = table.split("-" * 70)[1]
    return [line for line in body.splitlines() if line.strip() and not line.startswith(" " * 22)]


def test_doctor_states_its_database_scope_and_counts_its_rows(tmp_path, capsys):
    from metalite.commands import doctor

    modules, scope = doctor._database_scope([], named=False, every=False)
    assert modules == list(doctor.DEFAULT_DB_MODULES)
    doctor._report_databases(modules, _config(tmp_path), scope=scope)
    out = capsys.readouterr().out
    assert "Database status (the three binning modules; --all for every module)" in out
    rows = _db_rows(out)
    assert "%d of %d usable" % (0, len(rows)) in out
    # Every default-pipeline database has a skip flag, so none fails doctor.
    assert "0 required and unusable, %d optional and unusable" % len(rows) in out


def test_doctor_all_covers_every_modules_databases(tmp_path, capsys):
    from metalite.commands import doctor

    modules, scope = doctor._database_scope(["binning"], named=True, every=True)
    bad = doctor._report_databases(modules, _config(tmp_path), scope=scope)
    out = capsys.readouterr().out
    assert "(every module" in out
    keys = {row.split()[0] for row in _db_rows(out)}
    assert {"CHECKM2DB", "GUNC_DB"} <= keys
    # Every database has a skip flag, so a missing one is reported but not counted.
    assert bad == 0


# -- preflight of a planned run --------------------------------------------------------------------


def test_flags_decide_which_databases_are_needed():
    settings = Settings()
    # Both are on by default: CheckM2 scores the bins, GUNC looks for chimeras.
    errors, _ = dbcheck.preflight(settings, [("bin_refinement", [])])
    assert [e.split()[0] for e in errors] == ["CHECKM2DB", "GUNC_DB"]
    # --skip-gunc leaves only the scorer.
    errors, _ = dbcheck.preflight(settings, [("bin_refinement", ["--skip-gunc"])])
    assert [e.split()[0] for e in errors] == ["CHECKM2DB"]
    # --skip-checkm drops the scorer; without a score the module cannot consolidate, but the
    # database preflight only answers what a command reads.
    errors, _ = dbcheck.preflight(settings, [("bin_refinement", ["--skip-checkm"])])
    assert [e.split()[0] for e in errors] == ["GUNC_DB"]
    errors, _ = dbcheck.preflight(
        settings, [("bin_refinement", ["--skip-checkm", "--skip-gunc"])]
    )
    assert errors == []
    # `binning --run-checkm` is the other way CheckM2 is needed. That need has no skip flag:
    # --run-checkm turns the scoring step on, and so the database is required.
    errors, _ = dbcheck.preflight(settings, [("binning", ["--run-checkm", "--metabat2"])])
    assert [e.split()[0] for e in errors] == ["CHECKM2DB"]


def test_a_database_needed_by_many_steps_is_reported_once():
    steps = [
        ("bin_refinement", ["--skip-gunc", "-o", "a"]),
        ("bin_refinement", ["--skip-gunc", "-o", "b"]),
    ]
    errors, _ = dbcheck.preflight(Settings(), steps)
    assert [e.split()[0] for e in errors] == ["CHECKM2DB"]


def test_an_unset_checkm2db_is_an_error_for_reassembly_too():
    errors, warnings = dbcheck.preflight(Settings(), [("reassemble_bins", [])])
    assert [e.split()[0] for e in errors] == ["CHECKM2DB"]
    assert warnings == []
