"""Metalite installed in one conda root must find its tool envs for any user and any shell.

A shared conda root may hold both the ``metalite`` environment and ``metalite-core`` /
``metalite-nn`` / ``metalite-checkm2``. When another user runs that ``metalite``, their own
conda (on PATH, or their HOME guesses) lists only their envs; the tool envs beside the running
Metalite have to be found anyway. The manager that builds and enters them is the one belonging
to that conda root, not whichever conda is first on PATH.
"""

from __future__ import annotations

import os

from metalite import command, config


def _fake_env(path, tool=None):
    """A directory that looks enough like a conda env to be found."""
    os.makedirs(os.path.join(path, "bin"), exist_ok=True)
    if tool:
        binary = os.path.join(path, "bin", tool)
        with open(binary, "w") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        os.chmod(binary, 0o755)
    return str(path)


def _fake_root(path, envs=()):
    """A conda root with the Metalite env and the named tool envs."""
    path = str(path)
    os.makedirs(os.path.join(path, "envs"), exist_ok=True)
    _fake_env(os.path.join(path, "envs", "metalite"))
    for name in envs:
        _fake_env(os.path.join(path, "envs", name))
    return path


def _fake_program(path):
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    with open(path, "w") as fh:
        fh.write("#!/bin/sh\nexit 0\n")
    os.chmod(path, 0o755)
    return str(path)


def _listing(monkeypatch, paths):
    """Make `conda env list` report *paths* and nothing else."""
    monkeypatch.setattr(config.shutil, "which", lambda name: "/usr/bin/" + name)

    class _Out:
        stdout = "\n".join(["# conda environments:", "#"] + list(paths)) + "\n"

    monkeypatch.setattr(config.subprocess, "run", lambda *a, **k: _Out())


def _shared(tmp_path, monkeypatch):
    """A shared conda root running Metalite, and a second user's own conda root."""
    shared = _fake_root(
        tmp_path / "shared",
        envs=["metalite-core", "metalite-nn", "metalite-checkm2"],
    )
    _fake_env(os.path.join(shared, "envs", "metalite-core"), tool="metabat2")
    other = _fake_root(tmp_path / "bhome" / "miniconda3", envs=["b-env"])
    monkeypatch.setattr(
        config, "_running_conda_env_prefix", lambda: os.path.join(shared, "envs", "metalite")
    )
    return shared, other


# ── discovery follows the running install ─────────────────────────────────────────────────


def test_env_prefix_finds_envs_beside_the_running_metalite_whatever_path_lists(
    tmp_path, monkeypatch
):
    shared, other = _shared(tmp_path, monkeypatch)
    # B's own conda on PATH lists only B's root.
    _listing(monkeypatch, [other, os.path.join(other, "envs", "b-env")])
    assert config.running_conda_root() == shared
    assert config.env_dirs()[0] == os.path.join(shared, "envs")
    assert config.env_prefix("metalite-core") == os.path.join(shared, "envs", "metalite-core")
    assert config.conda_env_exists("metalite-checkm2") is True


def test_an_env_missing_from_the_running_root_is_still_missing(tmp_path, monkeypatch):
    _root, other = _shared(tmp_path, monkeypatch)
    _listing(monkeypatch, [other])
    assert config.env_prefix("metalite-vamb") is None
    assert config.conda_env_exists("metalite-vamb") is False


def test_a_configured_manager_makes_its_envs_discoverable_from_a_plain_venv(tmp_path, monkeypatch):
    """Install Metalite in a plain venv: pointing env_manager at a conda root is enough."""
    shared = _fake_root(tmp_path / "shared", envs=["metalite-core"])
    shared_conda = _fake_program(os.path.join(shared, "bin", "conda"))
    other = _fake_root(tmp_path / "bhome" / "miniconda3")
    _listing(monkeypatch, [other])
    command.set_configured_env_manager(shared_conda)
    assert config.env_prefix("metalite-core") == os.path.join(shared, "envs", "metalite-core")


def test_a_manager_from_MAMBA_EXE_makes_its_envs_discoverable(tmp_path, monkeypatch):
    shared = _fake_root(tmp_path / "shared", envs=["metalite-core"])
    shared_conda = _fake_program(os.path.join(shared, "bin", "conda"))
    monkeypatch.setenv("MAMBA_EXE", shared_conda)
    monkeypatch.setattr(config.shutil, "which", lambda name: None)
    assert config.env_prefix("metalite-core") == os.path.join(shared, "envs", "metalite-core")


# ── which manager is used ────────────────────────────────────────────────────────────────


def test_the_running_installs_manager_is_preferred_over_path(tmp_path, monkeypatch):
    shared, other = _shared(tmp_path, monkeypatch)
    owner_conda = _fake_program(os.path.join(shared, "bin", "conda"))
    other_conda = _fake_program(os.path.join(other, "bin", "conda"))
    monkeypatch.setattr(
        command.shutil, "which", lambda name: other_conda if name == "conda" else None
    )
    command.set_configured_env_manager("")
    assert command.locate_env_manager("mamba") == owner_conda


def test_the_running_installs_manager_is_found_without_any_conda_on_path(tmp_path, monkeypatch):
    shared, _other = _shared(tmp_path, monkeypatch)
    owner_conda = _fake_program(os.path.join(shared, "bin", "conda"))
    monkeypatch.setattr(command.shutil, "which", lambda name: None)
    command.set_configured_env_manager("")
    assert command.locate_env_manager("mamba") == owner_conda


def test_an_explicit_configured_manager_wins(tmp_path, monkeypatch):
    shared, other = _shared(tmp_path, monkeypatch)
    _fake_program(os.path.join(shared, "bin", "conda"))
    other_conda = _fake_program(os.path.join(other, "bin", "conda"))
    command.set_configured_env_manager(other_conda)
    assert command.locate_env_manager("mamba") == other_conda


def test_env_for_accepts_a_shared_root_without_conda_on_path(tmp_path, monkeypatch):
    from metalite.config import Settings
    from metalite.modules import _common

    shared, _other = _shared(tmp_path, monkeypatch)
    _fake_program(os.path.join(shared, "bin", "conda"))
    monkeypatch.setattr(command.shutil, "which", lambda name: None)
    monkeypatch.setattr(command, "ENV_MANAGER_ROOTS", ())
    monkeypatch.setattr(command.runner, "env_manager", "mamba")
    command.set_configured_env_manager("")
    assert _common.env_for("binning", Settings(use_conda_envs=True)) == "metalite-core"


# ── entering an env from another conda root ──────────────────────────────────────────────


def _runner_for(manager):
    runner = command.CommandRunner()
    runner.configure(env_manager=manager, dry_run=False)
    return runner


def test_runner_uses_the_prefix_when_its_manager_belongs_to_another_conda_root(
    tmp_path, monkeypatch
):
    shared, other = _shared(tmp_path, monkeypatch)
    shared_conda = _fake_program(os.path.join(shared, "bin", "conda"))
    other_conda = _fake_program(os.path.join(other, "bin", "conda"))
    prefix = os.path.join(shared, "envs", "metalite-core")
    for var in ("CONDA_PREFIX", "CONDA_ROOT", "MAMBA_ROOT_PREFIX"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(config, "env_prefix", lambda env: prefix)

    # B's own conda on PATH is not the manager of this env: -n would look in B's root.
    argv = _runner_for(other_conda).env_prefix("metalite-core")
    assert argv == [other_conda, "run", "-p", prefix]

    # The manager that belongs to the env's root may use the name.
    argv = _runner_for(shared_conda).env_prefix("metalite-core")
    assert argv == [shared_conda, "run", "-n", "metalite-core"]


def test_runner_uses_the_prefix_when_another_conda_root_is_active(tmp_path, monkeypatch):
    shared, other = _shared(tmp_path, monkeypatch)
    shared_conda = _fake_program(os.path.join(shared, "bin", "conda"))
    other_conda = _fake_program(os.path.join(other, "bin", "conda"))
    prefix = os.path.join(shared, "envs", "metalite-core")
    monkeypatch.setenv("CONDA_PREFIX", os.path.join(other, "envs", "b-env"))
    monkeypatch.setattr(config, "env_prefix", lambda env: prefix)

    argv = _runner_for(shared_conda).env_prefix("metalite-core")
    assert argv == [shared_conda, "run", "-p", prefix]
    argv = _runner_for(other_conda).env_prefix("metalite-core")
    assert argv == [other_conda, "run", "-p", prefix]
