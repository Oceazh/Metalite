"""`config show`/`check_databases` must reject a directory where a database file is required.

`CHECKM2DB` and `GUNC_DB` are DIAMOND `.dmnd` files. Pointing either at a directory that exists
(a common mistake, e.g. the GUNC_db folder rather than the .dmnd inside it) used to be reported as
`[ok]` by `metalite config show`, while `metalite check`/`doctor` correctly called it missing.
"""

from __future__ import annotations

from metalite import config


def _present(**databases: str):
    settings = config.Settings(databases=dict(databases))
    return {key: present for key, _value, present, _used in config.check_databases(settings)}


def _file(tmp_path, name: str = "db.dmnd"):
    path = tmp_path / name
    path.write_text("not really a DIAMOND database, but a file\n")
    return str(path)


def test_a_file_database_is_present(tmp_path):
    assert _present(CHECKM2DB=_file(tmp_path))["CHECKM2DB"] is True


def test_a_directory_is_not_a_file_database(tmp_path):
    folder = tmp_path / "GUNC_db"
    folder.mkdir()
    assert _present(GUNC_DB=str(folder))["GUNC_DB"] is False


def test_an_unset_database_is_not_present():
    assert _present()["CHECKM2DB"] is False
