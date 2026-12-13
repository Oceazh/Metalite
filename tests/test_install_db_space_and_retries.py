"""Tests for `install-db`'s disk ceiling, space estimate, download retries and failure messages.

No network and no real filesystem sizes: ``shutil.disk_usage`` is replaced with a fixed disk, and
downloads go through a stub ``_run``.
"""

from __future__ import annotations

from collections import namedtuple

import pytest

from metalite import limits
from metalite.commands import install_db

GB = 1024**3
_Usage = namedtuple("_Usage", "total used free")


@pytest.fixture(autouse=True)
def fixed_disk(monkeypatch):
    """A 1000 GB disk with 400 GB used, and no `--max-*` overrides left from another test."""
    monkeypatch.setattr(
        limits.shutil, "disk_usage", lambda path: _Usage(1000 * GB, 400 * GB, 600 * GB)
    )
    limits.clear_overrides()
    yield
    limits.clear_overrides()


@pytest.fixture
def planning(monkeypatch):
    from metalite import command

    monkeypatch.setattr(command.runner, "dry_run", True)
    monkeypatch.setattr(install_db.shutil, "which", lambda program: "/usr/bin/" + program)


# --- the disk ceiling comes from the config ----------------------------------------------


def test_the_configs_max_disk_fraction_sets_the_ceiling(tmp_path, capsys, planning):
    config = tmp_path / "config.toml"
    config.write_text("[limits]\nmax_disk_fraction = 0.85\n")
    install_db.main(["gunc", "--dir", str(tmp_path / "dbs"), "--config", str(config)])
    assert "ceiling 85%" in capsys.readouterr().out


def test_a_lower_ceiling_in_the_config_is_honoured_too(tmp_path, capsys, planning):
    config = tmp_path / "config.toml"
    config.write_text("[limits]\nmax_disk_fraction = 0.5\n")
    install_db.main(["gunc", "--dir", str(tmp_path / "dbs"), "--config", str(config)])
    assert "ceiling 50%" in capsys.readouterr().out


def test_the_flag_still_beats_the_config(tmp_path, capsys, planning):
    config = tmp_path / "config.toml"
    config.write_text("[limits]\nmax_disk_fraction = 0.85\n")
    limits.set_override("max_disk_fraction", "0.9")
    install_db.main(["gunc", "--dir", str(tmp_path / "dbs"), "--config", str(config)])
    assert "ceiling 90%" in capsys.readouterr().out


def test_without_a_config_the_default_ceiling_applies(tmp_path, capsys, planning, monkeypatch):
    monkeypatch.delenv("METALITE_CONFIG", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    install_db.main(["gunc", "--dir", str(tmp_path / "dbs"), "--config", str(tmp_path / "no")])
    assert "ceiling %.0f%%" % (limits.DEFAULT_DISK_FRACTION * 100) in capsys.readouterr().out


# --- space for an archive that is deleted after unpacking --------------------------------


def test_gunc_needs_its_download_and_its_unpacked_size_at_once():
    """GUNC keeps its .gz until it has unpacked the .dmnd, so both sizes count."""
    db = install_db.DATABASES["gunc"]
    need, note = install_db._space_needed(["gunc"], small=False)
    assert need == pytest.approx(
        install_db._gigabytes(db.download) + install_db._gigabytes(db.on_disk)
    )
    assert note == "%s download + %s unpacked before the archive is removed" % (
        db.download.lstrip("~"),
        db.on_disk.lstrip("~"),
    )
    line = install_db._disk_line("/tmp", need, note=note)
    assert "needed (%s)" % note in line


def test_every_archive_kept_database_counts_its_archive():
    for name, db in install_db.DATABASES.items():
        if not db.archive_removed:
            continue
        need, note = install_db._space_needed([name], small=False)
        assert need == pytest.approx(
            install_db._gigabytes(db.download) + install_db._gigabytes(db.on_disk)
        ), name
        assert "before the archive is removed" in note


def test_a_database_without_a_held_archive_needs_its_on_disk_size_only():
    db = install_db.DATABASES["checkm2"]
    need, note = install_db._space_needed(["checkm2"], small=False)
    assert need == pytest.approx(install_db._gigabytes(db.on_disk))
    assert note == ""


def test_several_databases_name_the_archives_they_hold():
    db = install_db.DATABASES
    expected = sum(
        install_db._gigabytes(db[n].download) + install_db._gigabytes(db[n].on_disk)
        for n in ("gunc",)
    ) + install_db._gigabytes(db["checkm2"].on_disk)
    need, note = install_db._space_needed(["gunc", "checkm2"], small=False)
    assert need == pytest.approx(expected)
    assert note.endswith("of archives kept until they are unpacked: gunc")


def test_a_dry_run_of_gunc_asks_for_twice_its_size(tmp_path, capsys, planning):
    db = install_db.DATABASES["gunc"]
    install_db.main(["gunc", "--dir", str(tmp_path / "dbs"), "--config", str(tmp_path / "c")])
    out = capsys.readouterr().out
    note = "%s download + %s unpacked before the archive is removed" % (
        db.download.lstrip("~"),
        db.on_disk.lstrip("~"),
    )
    assert "needed (%s)" % note in out


def test_a_need_above_the_headroom_is_warned_about():
    # 1000 GB disk, 400 GB used, 70% ceiling and 200 GB kept free: 300 GB below the fraction, but
    # 400 GB before the free space falls to 200 GB, so 400 GB of headroom.
    assert "WARNING" not in install_db._disk_line("/tmp", 220.0)
    assert "WARNING" not in install_db._disk_line("/tmp", 350.0)
    assert "WARNING" in install_db._disk_line("/tmp", 450.0)
