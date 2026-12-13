"""`install-env` runs on conda or mamba, and never installs an environment manager itself.

A conda-only machine must work: mamba is only a faster solver, not a requirement, and Metalite no
longer bootstraps mamba into the base environment behind the user's back.
"""

from __future__ import annotations

import pytest

from metalite.commands import install_env as ie


@pytest.fixture
def manager(monkeypatch):
    """Pin the manager this run would use, without looking at the host."""

    def _set(name: str) -> None:
        monkeypatch.setattr(ie, "_ACTIVE_MANAGER", name)

    return _set


def test_conda_env_create_has_no_yes_flag(manager):
    """`conda env create` has no -y (it never prompts); mamba's does."""
    manager("conda")
    assert ie._env_create_steps("metalite-core", "core.yaml", None, force=False) == [
        ["conda", "env", "create", "-f", "core.yaml"]
    ]


def test_mamba_env_create_keeps_its_yes_flag(manager):
    manager("mamba")
    assert ie._env_create_steps("metalite-core", "core.yaml", None, force=False) == [
        ["mamba", "env", "create", "-y", "-f", "core.yaml"]
    ]


def test_a_lockfile_is_created_with_create(manager):
    manager("conda")
    assert ie._env_create_steps("metalite-core", "core.yaml", "core.lock", force=False) == [
        ["conda", "create", "-y", "-n", "metalite-core", "--file", "core.lock"]
    ]


def test_a_forced_rebuild_removes_the_env_first(manager):
    manager("conda")
    steps = ie._env_create_steps("metalite-core", "core.yaml", None, force=True)
    assert steps[0] == ["conda", "env", "remove", "-y", "-n", "metalite-core"]
    assert "create" in steps[1]


def test_a_dry_run_prints_the_commands_of_the_manager_in_use(monkeypatch, capsys):
    from metalite import command

    monkeypatch.setattr(command.runner, "dry_run", True)
    monkeypatch.setattr(ie, "ensure_env_manager", lambda: "conda")
    monkeypatch.setattr(ie, "conda_env_exists", lambda env: False)

    assert ie.main(["core", "--no-test"]) == 0
    out = capsys.readouterr().out
    assert "[dry-run] conda env create -f" in out and "core.yaml" in out
    assert "[dry-run] mamba" not in out


def test_conda_is_accepted_when_mamba_is_not_installed(monkeypatch):
    from metalite import command

    monkeypatch.setattr(
        command.shutil, "which", lambda name: "/usr/bin/conda" if name == "conda" else None
    )
    monkeypatch.setattr(command, "ENV_MANAGER_ROOTS", ())
    monkeypatch.setattr(command, "_configured_env_manager", "")
    assert command.locate_env_manager("mamba") == "conda"


def test_no_manager_is_reported_and_nothing_is_installed(monkeypatch, capsys):
    """Without conda or mamba, say what to install; do not run a bootstrap install.

    The old code ran `conda install mamba` here. `ensure_env_manager` only looks, so the guard
    below is that no subprocess is started at all.
    """
    from metalite import command

    monkeypatch.setattr(command, "locate_env_manager", lambda name: None)
    monkeypatch.setattr(
        ie.subprocess,
        "call",
        lambda *a, **k: pytest.fail("nothing may be installed automatically: %r" % (a,)),
    )
    monkeypatch.setattr(
        ie.subprocess,
        "run",
        lambda *a, **k: pytest.fail("nothing may be installed automatically: %r" % (a,)),
    )

    assert ie.ensure_env_manager() is None
    out = capsys.readouterr().out
    assert "No conda, mamba or micromamba was found on PATH" in out
    assert "Nothing is installed" in out


def test_main_stops_when_no_manager_is_available(monkeypatch, capsys):
    monkeypatch.setattr(ie, "ensure_env_manager", lambda: None)
    assert ie.main(["core", "--no-test"]) == 1
