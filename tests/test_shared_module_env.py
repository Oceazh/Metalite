"""Two modules, one conda environment.

`binning`, `bin_refinement` and `reassemble_bins` share metalite-core because they need the same aligner
and samtools stack. install-env must resolve a module's yaml from the env it maps to, not the
module name. This file tests that doctor still finds the opt-in envs after consolidation.
"""

from __future__ import annotations

from metalite.config import OPTIONAL_ENVS, Settings


def test_doctor_still_reports_the_opt_in_envs_after_they_were_consolidated(monkeypatch):
    """Each opt-in env has an explicit owning module instead of one parsed from its name.

    `doctor` used `env.split("-")[1]`, which assumed `metalite-<module>-<tool>`. After the three
    nn binners moved to `metalite-nn`, the owner came out empty, every opt-in env was
    filtered out, and the section printed nothing.
    """
    from metalite.commands import doctor
    from metalite.config import OPTIONAL_ENV_OWNERS

    monkeypatch.setattr(doctor, "conda_env_exists", lambda env: False)
    rows = doctor._check_optional_envs(["binning", "bin_refinement"], Settings())
    flags = {row["flag"] for row in rows}
    assert {"semibin2", "vamb", "comebin", "checkm2"} <= flags
    # Every flag resolves to a real env, and every owner to a module doctor knows about.
    assert set(OPTIONAL_ENV_OWNERS) == set(OPTIONAL_ENVS)


def test_doctor_counts_a_missing_checkm2_env_as_a_failure(monkeypatch):
    """CheckM2 is the default bin scorer, so its env is not reported as opt-in."""
    from metalite.commands import doctor

    monkeypatch.setattr(doctor, "conda_env_exists", lambda env: False)
    rows = {
        row["flag"]: row for row in doctor._check_optional_envs(["reassemble_bins"], Settings())
    }
    assert rows["checkm2"]["default"] is True
    assert "install-env checkm2" in rows["checkm2"]["detail"]
    rows = {row["flag"]: row for row in doctor._check_optional_envs(["binning"], Settings())}
    assert rows["semibin2"]["default"] is False
    assert "checkm2" not in rows
