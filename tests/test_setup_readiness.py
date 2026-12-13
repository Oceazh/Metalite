"""`check --for "<module command>"` and `install-db --for`.

Both read which databases a command needs from MODULE_DB_NEEDS and the flags given. No conda env,
tool, network or database is used: env lookups and installers are stubbed, and databases are
temporary files.
"""

from __future__ import annotations

import pytest

from metalite import command, dbcheck
from metalite.commands import check, install_db


def _config(tmp_path, **databases):
    path = tmp_path / "metalite.toml"
    lines = ["[databases]"] + [
        '%s = "%s"' % (k, str(v).replace("\\", "/")) for k, v in databases.items()
    ]
    path.write_text("\n".join(lines) + "\n")
    return str(path)


# -- reading the command line ---------------------------------------------------------------------


def test_the_program_name_and_global_flags_are_dropped():
    module, argv = dbcheck.split_command(
        "metalite --dry-run --max-threads 4 --max-gpus=1 bin_refinement "
        "--skip-gunc -b 'my bins' -o OUT"
    )
    assert module == "bin_refinement"
    assert argv == ["--skip-gunc", "-b", "my bins", "-o", "OUT"]


def test_an_unknown_module_is_named_with_a_suggestion():
    with pytest.raises(ValueError, match="'binnig' is not a module. Did you mean 'binning'"):
        dbcheck.split_command("binnig -a A")
    with pytest.raises(ValueError, match="names no module"):
        dbcheck.split_command("metalite --dry-run")
    with pytest.raises(ValueError, match="cannot split"):
        dbcheck.split_command("binning -a 'unclosed")


# -- check --for ----------------------------------------------------------------------------------


@pytest.fixture
def envs(monkeypatch):
    """Every env exists unless its name is added to the returned set."""
    absent: set = set()
    monkeypatch.setattr(check, "conda_env_exists", lambda env: env not in absent)
    return absent


def _databases(tmp_path):
    """Both databases bin_refinement needs by default, as files the checker accepts."""
    checkm2 = tmp_path / "uniref100.KO.1.dmnd"
    gunc = tmp_path / "gunc_db_progenomes2.1.dmnd"
    checkm2.write_text("x")
    gunc.write_text("x")
    return {"CHECKM2DB": checkm2, "GUNC_DB": gunc}


def test_check_for_lists_only_what_the_command_needs(envs, tmp_path, capsys):
    dbs = _databases(tmp_path)
    gunc = dbs["GUNC_DB"]
    rc = check.main(
        ["--config", _config(tmp_path, **dbs), "--for", "bin_refinement -b B -o OUT"]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "GUNC_DB" in out and str(gunc).replace("\\", "/") in out
    # CheckM2 is the other scorer and can be skipped; no second module's database is listed.
    assert "CHECKM2DB" in out
    assert "BLASTDB" not in out and "TAXDUMP" not in out


def test_check_for_is_ready_when_everything_is_present(envs, tmp_path, capsys):
    config = _config(tmp_path, **_databases(tmp_path))
    assert check.main(["--config", config, "--for", "bin_refinement -b B -o OUT"]) == 0
    assert capsys.readouterr().out.rstrip().splitlines()[-1] == "ready: yes"


def test_check_for_counts_a_missing_env(envs, tmp_path, capsys):
    envs.add("metalite-core")
    config = _config(tmp_path, **_databases(tmp_path))
    assert check.main(["--config", config, "--for", "bin_refinement -b B -o OUT"]) == 1
    out = capsys.readouterr().out
    assert "metalite-core" in out and "-> metalite install-env" in out
    assert out.rstrip().splitlines()[-1] == "ready: no (1 missing)"


def test_checkm2_env_follows_the_scorer_flags():
    assert "metalite-checkm2" in check.envs_for_command("bin_refinement", [])
    assert "metalite-checkm2" not in check.envs_for_command("bin_refinement", ["--skip-checkm"])


def test_skip_checkm_drops_the_scorer_and_its_database(envs, tmp_path, capsys):
    """With --skip-checkm, CheckM2DB and its env are not needed; GUNC still is."""
    gunc = tmp_path / "gunc_db_progenomes2.1.dmnd"
    gunc.write_text("x")
    config = _config(tmp_path, GUNC_DB=gunc)
    cmd = "bin_refinement --skip-checkm -b B -o OUT"
    assert check.main(["--config", config, "--for", cmd]) == 0
    out = capsys.readouterr().out
    assert "CHECKM2DB" not in out and "metalite-checkm2" not in out
    assert "ready: yes" in out


def test_check_for_rejects_an_unknown_module(envs, capsys):
    assert check.main(["--for", "binnig -a A"]) == 1
    assert "Did you mean 'binning'" in capsys.readouterr().out


# -- install-db --for ------------------------------------------------------------------------------


@pytest.fixture
def installing(monkeypatch):
    """Record the databases install-db would install, without installing anything."""
    installed: list = []

    def fake(name, target, small, jobs):
        installed.append(name)
        return True, []

    monkeypatch.setattr(install_db, "_install_capturing", fake)
    monkeypatch.setattr(install_db.shutil, "which", lambda program: "/usr/bin/" + program)
    monkeypatch.setattr(install_db._interrupt, "install_handlers", lambda: None)
    return installed


def test_install_for_a_module_installs_what_it_needs(installing, tmp_path, capsys):
    config = _config(tmp_path)
    args = ["--config", config, "--dir", str(tmp_path / "dbs"), "--no-config-update"]
    assert install_db.main(args + ["--for", "bin_refinement"]) == 0
    # CheckM2 scores the bins and GUNC checks them for chimerism; both are used by default.
    assert sorted(installing) == ["checkm2", "gunc"]
    out = capsys.readouterr().out
    assert "Databases needed by bin_refinement:" in out
    assert "total" in out


def test_install_for_skips_a_database_already_set_up(installing, tmp_path, capsys):
    checkm2 = tmp_path / "uniref100.KO.1.dmnd"
    checkm2.write_text("x")
    gunc = tmp_path / "gunc_db_progenomes2.1.dmnd"
    gunc.write_text("x")
    config = _config(tmp_path, CHECKM2DB=checkm2, GUNC_DB=gunc)
    args = ["--config", config, "--dir", str(tmp_path / "dbs"), "--no-config-update"]
    assert install_db.main(args + ["--for", "bin_refinement"]) == 0
    out = capsys.readouterr().out
    for key, path in (("CHECKM2DB", checkm2), ("GUNC_DB", gunc)):
        assert "%s: already set up at %s" % (key, str(path).replace("\\", "/")) in out, key
    assert installing == []
    assert "Nothing to install" in out


def test_install_for_an_unknown_module_fails(installing, tmp_path, capsys):
    assert install_db.main(["--config", _config(tmp_path), "--for", "binnig"]) == 1
    assert "Did you mean 'binning'" in capsys.readouterr().out


def test_check_for_binning_follows_the_preset():
    """With no binner named, the preset decides the envs: default and deep include SemiBin2."""
    nn = "metalite-nn"
    assert nn in check.envs_for_command("binning", ["-a", "asm.fa", "-o", "out"])
    assert nn in check.envs_for_command("binning", ["--preset", "deep", "-o", "out"])
    assert nn in check.envs_for_command("binning", ["--preset=gpu"])
    assert nn not in check.envs_for_command("binning", ["--preset", "very-fast"])
    assert nn not in check.envs_for_command("binning", ["--metabat2", "--maxbin2"])
    # QuickBin runs in the binning env, so it asks for no extra one.
    assert check.envs_for_command("binning", ["--quickbin", "-o", "out"]) == ["metalite-core"]
