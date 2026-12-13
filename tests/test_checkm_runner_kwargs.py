"""`run_checkm` forwards CheckM2 keywords only, and runs CheckM2 in its own environment.

The call sites (`bin_refinement`, `binning`, `reassemble_bins`) still pass CheckM1-era keywords
(`mem_gb`, `reduced_tree`, `checkm2`) and both `env` (the module's core env) and `checkm2_env` (the
`metalite-checkm2` env). Forwarding them unchanged crashed with a TypeError, and using `env` would
have run CheckM2 in the wrong environment.
"""

from __future__ import annotations

from metalite import checkm


def _capture(monkeypatch):
    calls = {}

    def fake_run_checkm2(bins_dir, **kwargs):
        calls["bins_dir"] = bins_dir
        calls.update(kwargs)
        return bins_dir + ".stats"

    monkeypatch.setattr(checkm, "run_checkm2", fake_run_checkm2)
    return calls


def test_checkm1_only_keywords_are_dropped(monkeypatch):
    calls = _capture(monkeypatch)
    out = checkm.run_checkm(
        "/tmp/bins",
        threads=2,
        mem_gb=8,
        env="metalite-core",
        reduced_tree=True,
        checkm2=True,
        ttable=4,
    )
    assert out == "/tmp/bins.stats"
    assert calls == {"bins_dir": "/tmp/bins", "threads": 2, "env": "metalite-core", "ttable": 4}


def test_checkm2_runs_in_the_checkm2_environment(monkeypatch):
    calls = _capture(monkeypatch)
    checkm.run_checkm(
        "/tmp/bins",
        threads=1,
        mem_gb=4,
        env="metalite-core",
        checkm2=True,
        checkm2_env="metalite-checkm2",
    )
    assert calls["env"] == "metalite-checkm2"
    assert "mem_gb" not in calls and "checkm2" not in calls


def test_a_missing_checkm2_env_leaves_the_environment_alone(monkeypatch):
    calls = _capture(monkeypatch)
    checkm.run_checkm("/tmp/bins", threads=1, mem_gb=4, env=None, checkm2=True)
    assert calls == {"bins_dir": "/tmp/bins", "threads": 1, "env": None}
