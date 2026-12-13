"""Tests for `install-db`: archive extraction, the size table, the dry-run plan, and the
tool-managed databases.

Nothing here uses the network. Tool-managed installers are tested by replacing ``_env_run``.
"""

import io
import tarfile

import pytest

from metalite.commands import install_db
from metalite.config import DB_KEYS, MODULE_ENVS, OPTIONAL_ENVS

#: Databases downloaded by their tool's own installer, with the config key each module reads.
TOOL_MANAGED = (("checkm2", "CHECKM2DB"),)


@pytest.fixture
def mamba_present(monkeypatch):
    """Pretend a conda-family manager is on PATH, so results do not depend on the host.

    `main` refuses up front when a tool-managed database is requested and no manager is found.
    """
    monkeypatch.setattr(install_db.shutil, "which", lambda program: "/usr/bin/" + program)


@pytest.fixture
def envs_present(monkeypatch):
    """Pretend the conda env that owns each downloader exists.

    `_run_downloader` checks the env before shelling out, so without this the results would
    depend on which envs are built on the host.
    """
    monkeypatch.setattr(install_db, "env_prefix", lambda env: "/fake/envs/" + env)


def test_an_escaping_member_is_still_refused(tmp_path):
    """`_extract` still refuses `..` and absolute members; archives are untrusted input."""
    archive = tmp_path / "db.tar"
    with tarfile.open(archive, "w") as tf:
        for name in ("../escaped.dmp", "/absolute.dmp", "./names.dmp"):
            member = tarfile.TarInfo(name)
            member.size = 2
            tf.addfile(member, io.BytesIO(b"ok"))
    into = tmp_path / "db"

    assert install_db._extract(str(archive), str(into)) is True
    assert (into / "names.dmp").is_file()
    assert not (tmp_path / "escaped.dmp").exists()
    assert not (into / "absolute.dmp").exists()


def test_every_database_reports_a_download_and_an_on_disk_size(capsys):
    """Every `--list` row has a download size and an on-disk size, and both columns total.

    The list used to have one mixed "full size" column; GUNC showed "6.7 GB download" for about
    13 GB on disk.
    """
    for name, db in install_db.DATABASES.items():
        download = install_db._gigabytes(db.download)
        on_disk = install_db._gigabytes(db.on_disk)
        assert download > 0, name
        assert on_disk > 0, name
        # Unpacking and indexing do not shrink a database.
        assert on_disk >= download, name
        assert install_db._gigabytes(db.small_size or db.download) > 0, name

    install_db._print_list()
    out = capsys.readouterr().out

    assert "download" in out and "on disk" in out
    assert "6.7 GB" in out and "~13 GB" in out  # gunc, both numbers
    for name in install_db.DATABASES:
        assert name in out
    totals = [line for line in out.splitlines() if line.strip().startswith("total")]
    assert len(totals) == 1
    assert len(totals[0].split()) == 1 + 3 * 2  # "total" plus three "~N GB" figures


# --- the global --dry-run flag -----------------------------------------------------------


@pytest.fixture
def planning(monkeypatch):
    """Put this command under the global ``--dry-run``, the way ``cli`` does.

    Set on the runner instance with monkeypatch, not through ``command.set_dry_run``, so it is
    undone when the test ends. A leaked dry-run flag would make later tests pass without running.
    """
    from metalite import command

    monkeypatch.setattr(command.runner, "dry_run", True)


@pytest.fixture
def no_subprocess(monkeypatch):
    """Make any attempt to run a child process fail the test."""

    def boom(*args, **kwargs):
        raise AssertionError("a dry run must not run anything, but ran %r" % (args,))

    monkeypatch.setattr(install_db, "_run", boom)
    monkeypatch.setattr(install_db.subprocess, "call", boom)
    monkeypatch.setattr(install_db.subprocess, "Popen", boom)


def test_a_dry_run_runs_nothing_and_writes_nothing(
    tmp_path, monkeypatch, capsys, planning, no_subprocess
):
    """`metalite --dry-run install-db` runs no subprocess and writes no files.

    `_run` used to ignore command.runner, so a dry run of `checkm2` downloaded its database.
    """
    config = tmp_path / "config.toml"
    databases = tmp_path / "dbs"
    names = [name for name, _ in TOOL_MANAGED] + ["gunc"]

    code = install_db.main(names + ["--dir", str(databases), "--config", str(config)])
    out = capsys.readouterr().out

    assert code == 0
    assert not config.exists()  # no config write
    assert not databases.exists()  # not even an empty install directory
    for name in names:
        assert "=== %s" % name in out


def test_a_dry_run_plans_even_when_the_conda_env_is_missing(
    tmp_path, monkeypatch, capsys, planning, no_subprocess
):
    """A dry run still prints a plan when no manager or env is on the machine."""
    monkeypatch.setattr(install_db.shutil, "which", lambda program: None)

    code = install_db.main(["checkm2", "--dir", str(tmp_path / "dbs"), "--config", "/dev/null"])
    out = capsys.readouterr().out

    assert code == 0
    assert "no conda, mamba or micromamba on PATH" in out
    assert "install-env --all" in out
    assert "checkm2" in out


def test_a_missing_env_names_install_env_rather_than_the_managers_prefix(tmp_path, monkeypatch, capsys):
    """A missing env is reported with the `install-env` command, before the downloader runs.

    `quickstart` builds only the default envs, so opt-in envs are missing on a fresh machine.
    the manager's own message ("The given prefix does not exist") does not name the fix.
    """
    monkeypatch.setattr(install_db, "env_prefix", lambda env: None)
    ran = []
    monkeypatch.setattr(install_db, "_env_run", lambda env, cmd: ran.append(cmd) or 0)

    assert install_db._run_downloader("checkm2", str(tmp_path), False) == 1
    out = capsys.readouterr().out
    assert ran == [], "the downloader must not be started in an env that does not exist"
    assert "metalite install-env checkm2" in out
    assert "metalite-checkm2" in out


def test_a_present_env_still_runs_the_downloader(tmp_path, monkeypatch):
    """The env check lets the downloader run when the env exists."""
    monkeypatch.setattr(install_db, "env_prefix", lambda env: "/fake/envs/" + env)
    ran = []
    monkeypatch.setattr(install_db, "_env_run", lambda env, cmd: ran.append((env, cmd)) or 0)
    assert install_db._run_downloader("checkm2", str(tmp_path), False) == 0
    assert ran and ran[0][0] == OPTIONAL_ENVS["checkm2"]


def test_every_database_has_a_plan():
    """Every registered database has a dry-run plan with a URL or conda env step."""
    for name in install_db.DATABASES:
        steps = install_db._plan_steps(name, "/nonexistent/%s" % name.upper(), False, False)
        assert steps, name
        assert steps != ["install %s" % name], name
        assert any("http" in step or "conda env" in step for step in steps), name
