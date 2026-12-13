"""Paths with spaces reach each tool as one argument.

``run`` splits a command string with ``shlex``, and the templates were filled with plain
``str.format``, so ``-o "o5b out"`` gave FastQC ``--outdir .../o5b`` and it failed with "does not
exist".
"""

from __future__ import annotations

import os
import shlex

import pytest

from metalite import command
from metalite.modules import _common


@pytest.fixture(autouse=True)
def _history(tmp_path, monkeypatch):
    monkeypatch.setenv("METALITE_HISTORY", str(tmp_path / "history.jsonl"))
    command.runner.configure(resume=False, force=False, dry_run=False)
    yield
    command.runner.configure(resume=False, force=False, dry_run=False)


def test_each_value_stays_one_argument():
    filled = _common.fill_command(
        "fastqc -t {threads} --outdir {outdir} {files}",
        threads=4,
        outdir="/data/o5b out/pre-QC_report",
        files=_common.quoted_words(["/data/a b_1.fastq", "/data/c_2.fastq"]),
    )
    assert shlex.split(filled) == [
        "fastqc",
        "-t",
        "4",
        "--outdir",
        "/data/o5b out/pre-QC_report",
        "/data/a b_1.fastq",
        "/data/c_2.fastq",
    ]


def test_ordinary_values_are_unchanged():
    """Paths without special characters are inserted as they are, so recorded commands match."""
    assert (
        _common.fill_command("bwa index {assembly}", assembly="/runs/asm/final.contigs.fa")
        == "bwa index /runs/asm/final.contigs.fa"
    )


def test_raw_fragments_are_inserted_as_they_are():
    assert _common.fill_command("x {extra}", extra=_common.Raw("-a -b")) == "x -a -b"


def test_a_filled_command_survives_bash_c():
    """The aligner pipeline runs under ``bash -c``; shell quoting keeps the path whole there too."""
    align = _common.fill_command("minimap2 -ax sr {index} {reads}", index="i", reads="/d x/r.fq")
    script = _common.fill_command(
        _common.ALIGN_SORT,
        align=_common.Raw(align),
        tmp="/o x/tmp",
        threads=2,
        bam="/o x/s.bam",
        sort_mem=_common.sort_memory_per_thread(40, 2),
    )
    words = shlex.split(script)
    assert "/d x/r.fq" in words and "/o x/s.bam" in words and "/o x/tmp" in words


def test_the_odd_path_warning_says_what_happens(monkeypatch):
    warned = []
    monkeypatch.setattr(_common, "warning", warned.append)
    _common._warn_odd_paths(["/data/o5b out"])
    (message,) = warned
    assert "/data/o5b out" in message
    assert "one argument" in message
    assert "Consider renaming" not in message


def test_an_empty_value_adds_no_argument():
    """``{cuda}`` unset must not give VAMB an empty argument."""
    assert shlex.split(_common.fill_command("vamb -p {t} {cuda}", t=2, cuda="")) == [
        "vamb",
        "-p",
        "2",
    ]


#: Modules outside metalite.modules whose COMMANDS templates are filled with fill_command.
TEMPLATE_MODULES = ("aligners", "checkm", "gunc")


def _module_templates():
    import importlib
    import pkgutil
    import string

    from metalite import modules

    names = ["modules." + info.name for info in pkgutil.iter_modules(modules.__path__)]
    for module_name in names + list(TEMPLATE_MODULES):
        mod = importlib.import_module("metalite." + module_name)
        for name, value in vars(mod).items():
            if name.isupper() and isinstance(value, str) and "{" in value:
                fields = {f for _, f, _, _ in string.Formatter().parse(value) if f}
                if fields:
                    yield "%s.%s" % (module_name, name), value, fields


def test_no_module_template_splits_a_path_with_a_space():
    """Every COMMANDS template keeps a filled-in path with a space as one piece."""
    checked = 0
    for label, template, fields in _module_templates():
        # Separators are a single character with no space (metalite.binsplit.SEPARATOR).
        values = {f: ("~" if f == "separator" else "/p q/f") for f in fields}
        try:
            words = shlex.split(_common.fill_command(template, **values))
        except (KeyError, IndexError, ValueError) as exc:  # pragma: no cover - reported below
            raise AssertionError("%s: %s" % (label, exc)) from exc
        assert "/p" not in words and not [w for w in words if w.startswith("q/f")], label
        checked += 1
    assert checked >= 35, "only %d templates were collected" % checked
    labels = {label for label, _, _ in _module_templates()}
    assert {"gunc.GUNC_RUN", "checkm.CHECKM2_PREDICT"} <= labels


def _capture_run(monkeypatch, module):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(shlex.split(cmd))
        return 0

    monkeypatch.setattr(module, "run", fake_run)
    return calls


def test_checkm2_gets_whole_paths(tmp_path, monkeypatch):
    from metalite import checkm

    calls = _capture_run(monkeypatch, checkm)
    command.runner.configure(resume=False, force=False, dry_run=True)
    bins = str(tmp_path / "my bins")
    checkm.run_checkm2(bins, threads=2, env=None, database="/db dir/x.dmnd", ttable=11)
    (argv,) = calls
    assert argv[argv.index("--input") + 1] == bins
    assert argv[argv.index("--output-directory") + 1] == bins + ".checkm"
    assert argv[argv.index("--database_path") + 1] == "/db dir/x.dmnd"
    assert argv[argv.index("--ttable") + 1] == "11"


def test_gunc_gets_whole_paths(monkeypatch):
    from metalite import gunc

    calls = _capture_run(monkeypatch, gunc)
    command.runner.configure(resume=False, force=False, dry_run=True)
    gunc.run_gunc("/p q/bins", threads=2, db="/db x/gunc.dmnd", env=None)
    (argv,) = calls
    assert argv[argv.index("--input_dir") + 1] == "/p q/bins"
    assert argv[argv.index("--db_file") + 1] == "/db x/gunc.dmnd"
    assert argv[argv.index("--out_dir") + 1] == "/p q/bins.gunc"


