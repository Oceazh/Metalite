"""The binner registry contract.

`binning.BINNER_SPECS` is the single source of truth for the binners: one record is one flag, one
output directory and one runner. These tests fail when a record is added without the pieces the
rest of the code derives from it, which is the mistake a contributor makes most easily.
"""

from __future__ import annotations

import os

import pytest

from metalite import config
from metalite.modules import binning

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_every_record_resolves_to_a_callable_runner():
    for spec in binning.BINNER_SPECS:
        runner = getattr(binning, spec.runner, None)
        assert callable(runner), "%s names %r, which is not a function here" % (
            spec.name,
            spec.runner,
        )
        assert binning._runner_for(spec) is runner


def test_names_are_unique_and_the_derived_tuples_agree():
    names = [spec.name for spec in binning.BINNER_SPECS]
    assert len(names) == len(set(names)), "two records share a name"
    assert binning.BINNERS == tuple(names)
    assert binning.BIN_DIRS == tuple(name + "_bins" for name in names)
    assert set(binning.BAM_BINNERS) == {s.name for s in binning.BINNER_SPECS if s.needs_bams}
    assert set(binning.LEARNED_BINNERS) == {s.name for s in binning.BINNER_SPECS if s.learned}


def test_every_record_is_a_command_line_flag():
    base = ["-a", "assembly.fa", "-o", "out", "r_1.fastq"]
    plain = binning._parse_args(base)
    for spec in binning.BINNER_SPECS:
        assert getattr(plain, spec.name) is False, "%s is on by default" % spec.name
    chosen = binning._parse_args(base + ["--" + s.name for s in binning.BINNER_SPECS])
    for spec in binning.BINNER_SPECS:
        assert getattr(chosen, spec.name) is True, "%s has no working flag" % spec.name


def test_every_record_has_help_text_that_names_an_environment():
    for spec in binning.BINNER_SPECS:
        assert spec.help and spec.help.strip(), "%s has no -h text" % spec.name
        if spec.learned or spec.name == "quickbin":
            # These run outside the module's own env, which is the thing users get wrong.
            assert "install-env" in spec.help, spec.name


def test_a_learned_binner_has_an_env_to_run_in():
    for spec in binning.BINNER_SPECS:
        if not spec.learned:
            continue
        assert spec.name in config.OPTIONAL_ENVS, (
            "%s is learned but has no OPTIONAL_ENVS entry; the runner looks up its env by name"
            % spec.name
        )
        assert spec.name in config.OPTIONAL_ENV_TOOLS, (
            "doctor has no tool entry for %s, so a partly built env would report as healthy"
            % spec.name
        )


def test_presets_only_name_registered_binners():
    for preset, names in binning.PRESETS.items():
        unknown = [name for name in names if name not in binning.BINNERS]
        assert not unknown, "preset %r names unregistered binners: %s" % (preset, unknown)
        assert names, "preset %r is empty" % preset


def test_batch_can_run_every_bam_binner():
    """`batch` passes alignments, so its set is exactly the BAM-reading binners."""
    from metalite.commands import batch

    assert set(batch.BATCH_BINNERS) == set(binning.BAM_BINNERS)


@pytest.mark.parametrize("spec", binning.BINNER_SPECS, ids=lambda s: s.name)
def test_the_docs_table_lists_the_binner(spec):
    with open(os.path.join(ROOT, "docs", "modules.md"), encoding="utf-8") as fh:
        modules = fh.read()
    assert "`--%s`" % spec.name in modules or "`%s`" % spec.name in modules, (
        "%s is not mentioned in docs/modules.md; the binning table is the reference users read"
        % spec.name
    )
