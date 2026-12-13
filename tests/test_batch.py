"""`metalite batch`: one sheet, one cohort, cross-sample binning.

No conda env, tool or alignment is used: the tests cover sheet parsing, the binner rules and the
command plan, which is where the decisions live.
"""

from __future__ import annotations

import os

import pytest

from metalite import command
from metalite.commands import batch
from metalite.modules import binning


def _sheet(tmp_path, body: str):
    path = tmp_path / "samples.toml"
    path.write_text(body)
    return str(path)


def _two_samples(tmp_path, **batch_table):
    rows = ""
    for name in ("S1", "S2"):
        rows += (
            '\n[[samples]]\nname = "%s"\nassembly = "A_%s.fa"\nr1 = "%s_1.fq"\nr2 = "%s_2.fq"\n'
            % (name, name, name, name)
        )
    table = "\n".join('%s = "%s"' % (k, v) for k, v in batch_table.items())
    return _sheet(tmp_path, "[batch]\n" + table + "\n" + rows)


def test_the_example_sheet_parses_and_names_only_batch_binners(tmp_path):
    path = _sheet(tmp_path, batch.example_sheet())
    sheet = batch.load_sheet(path)
    assert [s.name for s in sheet.samples] == ["S1", "S2"]
    assert sheet.binners == ["semibin2", "quickbin"]
    assert sheet.refinement == ["-c", "70", "-x", "10"]
    assert sheet.reassembly == []
    assert sheet.jobs == 1
    assert all(b in batch.BATCH_BINNERS for b in sheet.binners)


def test_a_depth_table_binner_is_refused_with_the_reason(tmp_path):
    path = _two_samples(tmp_path, binners="metabat2")
    with pytest.raises(ValueError, match="depth table"):
        batch.load_sheet(path)
    assert "metabat2" not in batch.BATCH_BINNERS
    assert set(batch.BATCH_BINNERS) == {"concoct", "semibin2", "vamb", "comebin", "quickbin"}
    assert set(batch.BATCH_BINNERS) <= set(binning.BAM_BINNERS)


def test_a_preset_is_refused_because_it_may_include_a_depth_table_binner(tmp_path):
    path = _two_samples(tmp_path, binners="--preset deep")
    with pytest.raises(ValueError, match="not a preset"):
        batch.load_sheet(path)


def test_an_unknown_binner_is_named(tmp_path):
    path = _two_samples(tmp_path, binners="metabat3")
    with pytest.raises(ValueError, match="not a binner"):
        batch.load_sheet(path)


def test_no_binner_means_the_shipped_bam_binner(tmp_path):
    path = _two_samples(tmp_path)
    assert batch.load_sheet(path).binners == list(batch.DEFAULT_BINNERS)


def test_paths_are_absolute_against_the_sheet(tmp_path):
    path = _two_samples(tmp_path)
    sample = batch.load_sheet(path).samples[0]
    assert os.path.isabs(sample.assembly) and os.path.isabs(sample.r1)
    assert os.path.dirname(sample.assembly) == str(tmp_path)


def test_a_mixed_layout_is_refused(tmp_path):
    body = """\
[batch]
binners = "semibin2"

[[samples]]
name = "A"
assembly = "a.fa"
r1 = "a.fq"
layout = "single"

[[samples]]
name = "B"
assembly = "b.fa"
r1 = "b_1.fq"
r2 = "b_2.fq"
"""
    path = _sheet(tmp_path, body)
    with pytest.raises(ValueError, match="mixes read layouts"):
        batch.load_sheet(path)


def test_a_sample_without_an_assembly_is_named(tmp_path):
    path = _sheet(
        tmp_path,
        '[batch]\nbinners = "semibin2"\n\n[[samples]]\nname = "S1"\nr1 = "s1.fq"\n',
    )
    with pytest.raises(ValueError, match="needs 'assembly' and 'r1'"):
        batch.load_sheet(path)


# --- the plan ------------------------------------------------------------------------------------


def _plan(tmp_path, **batch_table):
    path = _two_samples(tmp_path, **batch_table)
    sheet = batch.load_sheet(path)
    study = str(tmp_path / "study")
    steps = batch.plan(sheet.samples, sheet.binners, sheet.refinement, sheet.reassembly, study, 8)
    return steps, sheet.samples


def test_every_assembly_is_binned_against_every_read_set(tmp_path):
    steps, samples = _plan(tmp_path, binners="semibin2,quickbin")
    binning_steps = [s for s in steps if s.module == "binning"]
    assert [s.sample for s in binning_steps] == ["S1", "S2"]
    all_reads = {"S1_1.fq", "S1_2.fq", "S2_1.fq", "S2_2.fq"}
    for step, sample in zip(binning_steps, samples):
        argv = step.argv
        assert argv[argv.index("-a") + 1] == sample.assembly
        # cross-sample coverage: every sample's reads, not only this sample's
        assert all_reads <= {os.path.basename(a) for a in argv}
        assert "--semibin2" in argv and "--quickbin" in argv
        assert argv[argv.index("-t") + 1] == "8"
        assert step.output == os.path.join(str(tmp_path / "study"), "INITIAL_BINNING", sample.name)


def test_refinement_gets_one_step_per_sample_and_every_bin_set(tmp_path):
    steps, _ = _plan(tmp_path, binners="semibin2,quickbin", refinement="-c 50 -x 5")
    refined = [s for s in steps if s.module == "bin_refinement"]
    assert len(refined) == 2
    bins = refined[0].argv[refined[0].argv.index("-b") + 1].split(",")
    assert bins == [
        os.path.join(str(tmp_path / "study"), "INITIAL_BINNING", "S1", "semibin2_bins"),
        os.path.join(str(tmp_path / "study"), "INITIAL_BINNING", "S1", "quickbin_bins"),
    ]
    assert refined[0].argv[-4:] == ["-c", "50", "-x", "5"]


def test_reassembly_reads_the_refined_set_and_the_samples_own_pair(tmp_path):
    steps, samples = _plan(
        tmp_path, binners="semibin2", refinement="-c 50 -x 5", reassembly="--parallel"
    )
    reassembled = [s for s in steps if s.module == "reassemble_bins"]
    assert [s.sample for s in reassembled] == ["S1", "S2"]
    first = reassembled[0]
    assert first.argv[first.argv.index("-1") + 1] == samples[0].r1
    assert first.argv[first.argv.index("-2") + 1] == samples[0].r2
    bins = first.argv[first.argv.index("-b") + 1]
    assert bins.endswith(os.path.join("BIN_REFINEMENT", "S1", "metawrap_50_5_bins"))
    assert "--parallel" in first.argv


def test_optional_steps_are_left_out_when_the_sheet_omits_them(tmp_path):
    steps, _ = _plan(tmp_path, binners="semibin2")
    assert {s.module for s in steps} == {"binning"}


def test_reassembly_without_refinement_is_refused(tmp_path):
    with pytest.raises(ValueError, match="needs \\[batch\\] refinement"):
        _plan(tmp_path, binners="semibin2", reassembly="--parallel")


def test_reassembly_needs_a_read_pair(tmp_path):
    body = """\
[batch]
binners = "semibin2"
refinement = "-c 70 -x 10"
reassembly = "--parallel"

[[samples]]
name = "A"
assembly = "a.fa"
r1 = "a.fq"
layout = "single"
"""
    sheet = batch.load_sheet(_sheet(tmp_path, body))
    with pytest.raises(ValueError, match="needs a read pair"):
        batch.plan(
            sheet.samples,
            sheet.binners,
            sheet.refinement,
            sheet.reassembly,
            str(tmp_path / "study"),
            None,
        )


def test_the_thread_grant_is_optional(tmp_path):
    sheet = batch.load_sheet(_two_samples(tmp_path, binners="semibin2"))
    steps = batch.plan(
        sheet.samples,
        sheet.binners,
        sheet.refinement,
        sheet.reassembly,
        str(tmp_path / "study"),
        None,
    )
    assert all("-t" not in s.argv for s in steps)


# --- the run -------------------------------------------------------------------------------------


def test_missing_inputs_stop_before_the_first_step(tmp_path):
    path = _two_samples(tmp_path, binners="semibin2")
    with pytest.raises(SystemExit):
        batch.main([path, "-o", str(tmp_path / "study")])


def test_a_dry_run_prints_every_command_and_runs_nothing(tmp_path, monkeypatch, capsys):
    path = _two_samples(tmp_path, binners="semibin2", refinement="-c 70 -x 10")
    monkeypatch.setattr(command.runner, "dry_run", True)
    assert batch.main([path, "-o", str(tmp_path / "study"), "-t", "4"]) == 0
    err = capsys.readouterr().err
    assert err.count("[dry-run]") == 4  # two binning steps and two refinement steps
    assert "metalite.cli --dry-run binning" in err and "--dry-run bin_refinement" in err


# --- jobs -------------------------------------------------------------------------------------


def test_jobs_comes_from_the_sheet(tmp_path):
    sheet = batch.load_sheet(_two_samples(tmp_path, binners="semibin2", jobs="4"))
    assert sheet.jobs == 4


def test_jobs_defaults_to_one(tmp_path):
    assert batch.load_sheet(_two_samples(tmp_path, binners="semibin2")).jobs == 1


def test_a_job_count_below_one_is_refused(tmp_path):
    with pytest.raises(ValueError, match="at least 1"):
        batch.load_sheet(_two_samples(tmp_path, binners="semibin2", jobs="0"))


def test_the_cli_job_count_wins_over_the_sheet(tmp_path, monkeypatch, capsys):
    path = _two_samples(tmp_path, binners="semibin2", jobs="4")
    monkeypatch.setattr(command.runner, "dry_run", True)
    assert batch.main([path, "-o", str(tmp_path / "study"), "-j", "2"]) == 0
    out = capsys.readouterr()
    assert "2 AT A TIME" in out.out


def test_a_parallel_run_writes_each_step_to_its_own_log(tmp_path, monkeypatch, capsys):
    path = _two_samples(tmp_path, binners="semibin2", jobs="2")
    monkeypatch.setattr(command.runner, "dry_run", True)
    assert batch.main([path, "-o", str(tmp_path / "study"), "-t", "4"]) == 0
    err = capsys.readouterr().err
    # Dry-run prints the redirections it would use, one pair per step.
    assert err.count("LOGS/S1.binning.stdout") == 1
    assert err.count("LOGS/S2.binning.stdout") == 1


def test_the_thread_budget_is_divided_between_parallel_samples(tmp_path, monkeypatch, capsys):
    path = _two_samples(tmp_path, binners="semibin2", jobs="2")
    monkeypatch.setattr(command.runner, "dry_run", True)
    monkeypatch.setattr(batch.limits, "resolve", lambda config: _Budget(threads=8))
    assert batch.main([path, "-o", str(tmp_path / "study")]) == 0
    err = capsys.readouterr().err
    # 8 threads over 2 samples: each step is told -t 4.
    assert err.count("-t 4") == 2


class _Budget:
    def __init__(self, threads):
        self.threads = threads
        self.memory_bytes = 0
        self.disk_fraction = 1.0
        self.gpus = 0
        self.disk_check_interval = 30
        self.machine_cores = threads
        self.machine_memory_bytes = 0
        self.machine_gpus = 0
