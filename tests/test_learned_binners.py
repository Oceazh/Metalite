"""Which learned binners the nn environment holds, and how install-env builds that spec.

The learned binners are opt-in: the CPU build defaults to SemiBin2 only (VAMB and COMEBin are
extra), the CUDA build defaults to all three. COMEBin is the expensive one because its conda
package depends on checkm-genome, whose post-link downloads ~1.4 GB of CheckM1 data.
"""

from __future__ import annotations

import os

import pytest

from metalite import config
from metalite.commands import doctor, install_env
from metalite.modules import binning


def _settings(**kwargs):
    return config.Settings(**kwargs)


# --- the selection --------------------------------------------------------------------------


def test_the_cpu_default_is_semibin_only():
    settings = _settings(neural_backend="cpu")
    assert config.neural_binners(settings) == ["semibin"]
    assert config.optional_env_tools("nn", settings) == ["SemiBin2"]
    assert config.neural_deps(settings) == ["semibin >=2.6"]


def test_the_cuda_default_is_all_three():
    settings = _settings(neural_backend="cuda")
    assert config.neural_binners(settings) == ["semibin", "vamb", "comebin"]
    tools = config.optional_env_tools("nn", settings)
    assert {"SemiBin2", "vamb", "run_comebin.sh"} <= set(tools)


def test_a_config_selection_is_honoured():
    settings = _settings(neural_backend="cpu", neural_binners=["semibin", "comebin"])
    assert config.neural_binners(settings) == ["semibin", "comebin"]
    assert "comebin >=1.1.0" in config.neural_deps(settings)


def test_an_unknown_binner_in_the_config_is_refused():
    problems, _notes = config.check_config({"install": {"neural_binners": ["semibinner"]}})
    assert any("unknown" in problem and "semibinner" in problem for problem in problems)


def test_complain_about_a_bad_type():
    problems, _notes = config.check_config({"install": {"neural_binners": "semibin"}})
    assert any("list of names" in problem for problem in problems)


# --- the generated spec ---------------------------------------------------------------------


@pytest.fixture
def specs_in(tmp_path, monkeypatch):
    monkeypatch.setattr(install_env.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(config, "machine_gpus", lambda: 0)
    return tmp_path


def _spec(settings, specs_in):
    path = install_env._nn_spec_path(settings)
    assert os.path.isfile(path)
    assert str(specs_in) in path
    return open(path).read()


def test_the_cpu_spec_carries_semibin_only(specs_in):
    text = _spec(_settings(neural_backend="cpu"), specs_in)
    assert "name: metalite-nn" in text
    assert "semibin >=2.6" in text
    assert "vamb" not in text and "comebin" not in text and "checkm" not in text


def test_selecting_vamb_and_comebin_adds_their_dependencies(specs_in):
    settings = _settings(neural_backend="cpu", neural_binners=["semibin", "vamb", "comebin"])
    text = _spec(settings, specs_in)
    assert "semibin >=2.6" in text and "vamb >=4.1" in text and "comebin >=1.1.0" in text


def test_the_cuda_spec_keeps_the_pytorch_channels(specs_in):
    text = _spec(_settings(neural_backend="cuda"), specs_in)
    assert "pytorch-cuda" in text and "nvidia" in text


def test_install_env_binners_flag_builds_that_set(specs_in, monkeypatch, tmp_path):
    built = {}

    def fake_create(module, env, yaml, force, log_dir, lock=None):
        with open(yaml) as fh:
            built[env] = fh.read()
        return module, True, os.path.join(log_dir, "x.log")

    monkeypatch.setattr(install_env, "ensure_env_manager", lambda: "mamba")
    monkeypatch.setattr(install_env, "conda_env_exists", lambda env: False)
    monkeypatch.setattr(install_env, "_create_one", fake_create)

    assert install_env.main(["nn", "--binners", "semibin,vamb", "--no-test"]) == 0
    text = built["metalite-nn"]
    assert "vamb >=4.1" in text and "comebin" not in text


def test_install_env_refuses_an_unknown_binner(monkeypatch, capsys):
    monkeypatch.setattr(install_env, "ensure_env_manager", lambda: "mamba")
    assert install_env.main(["nn", "--binners", "semibinner", "--no-test"]) == 1
    assert "Unknown learned binner" in capsys.readouterr().out


# --- runtime preflight in binning -----------------------------------------------------------


def _env_with(tmp_path, tool=None):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if tool:
        script = bin_dir / tool
        script.write_text("#!/bin/sh\n")
        script.chmod(0o755)
    return str(tmp_path)


def test_a_present_learned_binner_is_accepted(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "env_prefix", lambda env: _env_with(tmp_path, "run_comebin.sh"))
    monkeypatch.setattr(binning, "dry_run", lambda: False)
    binning._require_learned_binner("comebin", "metawrap2-nn")  # does not raise


def test_a_missing_learned_binner_names_the_install_command(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(config, "env_prefix", lambda env: _env_with(tmp_path))
    monkeypatch.setattr(binning, "dry_run", lambda: False)
    with pytest.raises(SystemExit):
        binning._require_learned_binner("comebin", "metawrap2-nn")
    captured = capsys.readouterr()
    said = " ".join((captured.out + captured.err).split())
    assert "install-env nn --binners" in said
    assert "comebin" in said and "CheckM1" in said


def test_a_dry_run_only_warns(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "env_prefix", lambda env: _env_with(tmp_path))
    monkeypatch.setattr(binning, "dry_run", lambda: True)
    binning._require_learned_binner("vamb", "metawrap2-nn")  # no SystemExit


# --- doctor ---------------------------------------------------------------------------------


def test_doctor_marks_unselected_binners_as_opt_in(monkeypatch):
    monkeypatch.setattr(doctor, "conda_env_exists", lambda env: True)
    monkeypatch.setattr(doctor, "_probe_tool", lambda env, tool: (doctor.OK, "runs"))
    rows = {
        row["flag"]: row
        for row in doctor._check_optional_envs(["binning"], _settings(neural_backend="cpu"))
    }
    assert rows["semibin2"]["tools"], "SemiBin2 is installed by default"
    for flag in ("vamb", "comebin"):
        assert rows[flag]["status"] == doctor.OK
        assert "opt-in" in rows[flag]["detail"]
