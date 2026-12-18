"""Parallel `install-env`: the first environment is built alone, and failures are retried serially."""

import os
import threading

import pytest

from metalite.commands import install_env as ie

ENVS = ("core", "nn", "checkm2")
MODULES = ("core", "nn", "checkm2")


@pytest.fixture
def queued(tmp_path, monkeypatch):
    """Three envs that reach the build step, with _create_one replaced by a recorder."""
    target = tmp_path / "envs"
    (target / "locks").mkdir(parents=True)
    monkeypatch.setenv("METALITE_ENVS_DIR", str(target))
    for name in ENVS:
        # `metalite-nn` is built from nn-cpu.yaml or nn-cuda.yaml, so the fixture asks the module
        # for the spec rather than assuming <name>.yaml.
        spec = ie._env_spec("metalite-%s" % name)
        (target / ("%s.yaml" % spec)).write_text(
            "name: metalite-%s\ndependencies:\n  - samtools\n" % name
        )
    monkeypatch.setattr(ie, "ensure_env_manager", lambda: "mamba")
    monkeypatch.setattr(ie, "conda_env_exists", lambda env: False)
    monkeypatch.setattr(ie, "env_prefix", lambda env: None)
    state = {
        "calls": [],
        "running": 0,
        "first_alone": None,
        "fail_once": set(),
        "fail_always": set(),
    }
    lock = threading.Lock()

    def fake_create(module, env, yaml, force, log_dir, lock_file=None):
        with lock:
            state["running"] += 1
            if not state["calls"]:
                state["first_alone"] = state["running"] == 1
            state["calls"].append((env, force))
            fail = env in state["fail_always"] or (
                env in state["fail_once"] and [c[0] for c in state["calls"]].count(env) == 1
            )
        with lock:
            state["running"] -= 1
        return module, not fail, os.path.join(log_dir, "x.log")

    monkeypatch.setattr(ie, "_create_one", fake_create)
    return state


def test_the_first_environment_is_built_before_the_others_start(queued):
    assert ie.main(list(MODULES) + ["--no-test", "-t", "4"]) == 0
    assert queued["first_alone"] is True
    assert sorted(c[0] for c in queued["calls"]) == sorted("metalite-%s" % e for e in ENVS)


def test_a_failed_parallel_build_is_retried_on_its_own(queued, capsys):
    queued["fail_once"].add("metalite-core")
    assert ie.main(list(MODULES) + ["--no-test", "-t", "4"]) == 0
    assert [c[0] for c in queued["calls"]].count("metalite-core") == 2
    assert "Retrying 1 environment(s) one at a time" in capsys.readouterr().out


def test_an_environment_that_fails_twice_fails_the_command(queued):
    queued["fail_always"].add("metalite-checkm2")
    assert ie.main(list(MODULES) + ["--no-test", "-t", "4"]) == 1


def test_a_serial_build_is_not_retried(queued):
    queued["fail_once"].add("metalite-core")
    assert ie.main(list(MODULES) + ["--no-test", "-t", "1"]) == 1
    assert [c[0] for c in queued["calls"]].count("metalite-core") == 1


def test_the_envs_still_building_are_listed_after_each_finishes(queued, monkeypatch, capsys):
    """After an env finishes, the ones still building are named; the last finish prints none."""
    listed = threading.Event()
    real_line = ie.still_building_line

    def line(building, total):
        text = real_line(building, total)
        if text:
            listed.set()
        return text

    # Stagger the parallel pair: the quick env finishes while the slow one is still building,
    # so the "still building" line is deterministic. Two equal sleeps could finish together and
    # correctly print no line at all (CI hit that race once).
    delays = {"metalite-core": 0.05, "metalite-nn": 0.5, "metalite-checkm2": 0.05}

    def slow_create(module, env, yaml, force, log_dir, lock_file=None):
        threading.Event().wait(delays.get(env, 0.3))
        return module, True, os.path.join(log_dir, "x.log")

    monkeypatch.setattr(ie, "still_building_line", line)
    monkeypatch.setattr(ie, "_create_one", slow_create)
    assert ie.main(list(MODULES) + ["--no-test", "-t", "2"]) == 0
    assert listed.is_set(), "no line named the environments that were still building"
    lines = [ln for ln in capsys.readouterr().out.splitlines() if "still building" in ln]
    assert lines and all("of 3" in ln for ln in lines)


def test_the_still_building_line():
    assert ie.still_building_line([], 3) == ""
    assert (
        ie.still_building_line(["metalite-nn", "metalite-checkm2"], 12)
        == "  still building: checkm2, nn (2 of 12)"
    )
