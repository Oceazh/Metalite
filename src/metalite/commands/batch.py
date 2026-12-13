"""``metalite batch``: bin a cohort whose samples were assembled separately.

Each sheet row is one sample: a name, its assembly, and its reads. Every sample's assembly is
binned against **every** sample's reads, so each binner sees cross-sample depth: an organism that
occurs in two samples has two depth columns, which is what separates it from a relative that
occurs in one.

That is why this command exists instead of N calls to `binning`: `binning` already aligns every
read set it is given to the assembly it is given, so passing all samples' reads to each sample's
run produces the N x N alignments without a second alignment stage.

Only BAM-reading binners work here, because they are the ones that consume several alignments
directly: CONCOCT, SemiBin2, VAMB, COMEBin and QuickBin. metaBAT2 and MaxBin2 bin from a depth
table, which this command does not build, so naming them is an error rather than a silent
single-sample run.

After binning, each sample's bin sets are refined (one merged set) and, optionally, reassembled
from that sample's own reads. Both steps are optional and run only when the sheet asks for them.
"""

from __future__ import annotations

import argparse
import os
import shlex
import sys
import time
from collections import namedtuple
from typing import Dict, List, Optional, Tuple

from .. import constants, limits
from ..cliformat import make_parser
from ..command import run, runner
from ..config import load_settings
from ..modules import binning as _binning
from ..modules._common import announcement, comm, error, warning

#: One sheet row. *assembly* and the read files are absolute paths after `path`.
Sample = namedtuple("Sample", "name assembly r1 r2 layout")

#: A parsed sheet: the samples, the options they run with, and how many run at once.
Sheet = namedtuple("Sheet", "samples binners refinement reassembly jobs")

#: Binners this command may run: the ones that read alignments themselves.
BATCH_BINNERS: Tuple[str, ...] = tuple(b for b in _binning.BAM_BINNERS)

#: The default set when the sheet names none: the shipped default tier's BAM binner.
DEFAULT_BINNERS: Tuple[str, ...] = ("semibin2",)

#: Output directory each step writes into, per sample, under the study directory.
INITIAL_BINNING = "INITIAL_BINNING"
REFINEMENT = "BIN_REFINEMENT"
REASSEMBLY = "BIN_REASSEMBLY"


class _Step(namedtuple("_Step", "sample module argv output")):
    """One child command: which module, with what arguments, into which directory."""

    @property
    def label(self) -> str:
        return "%s:%s" % (self.sample, self.module)


def _parse_args(argv: List[str]) -> argparse.Namespace:
    p = make_parser(
        prog="metalite batch",
        usage="metalite batch [options] samples.toml -o study_dir",
        description="Bin a cohort of separately assembled samples, using every sample's reads as "
        "cross-sample coverage for every assembly. Runs `binning`, then optionally "
        "`bin_refinement` and `reassemble_bins`, per sample.",
    )
    p.add_argument("sheet", help="sample sheet (.toml, or .yaml when PyYAML is installed)")
    p.add_argument("-o", "--output", required=True, help="study output directory")
    p.add_argument(
        "-t",
        "--threads",
        type=int,
        default=None,
        help="threads each step may use (default: the [limits] budget)",
    )
    p.add_argument(
        "--binners",
        metavar="LIST",
        help="comma-separated binner names to run instead of the sheet's: %s"
        % ", ".join(BATCH_BINNERS),
    )
    p.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=None,
        help="samples to process at once (default: [batch] jobs, else 1). Each running step gets "
        "its own -t grant; when -t is not given, the thread budget is divided by this",
    )
    p.add_argument("--config", help="path to metalite.toml")
    p.add_argument(
        "--example",
        action="store_true",
        help="print a commented sample sheet and exit",
    )
    return p.parse_args(argv)


# --- the sheet ----------------------------------------------------------------------------------


def _read_sheet(path: str) -> Dict:
    if path.lower().endswith((".yaml", ".yml")):
        try:
            import yaml
        except ImportError:
            raise ValueError(
                "%s looks like YAML but PyYAML is not installed. Write the sheet as TOML "
                "(see `metalite batch --help`)." % path
            ) from None
        with open(path) as fh:
            return yaml.safe_load(fh) or {}
    import tomllib

    with open(path, "rb") as fh:
        return tomllib.load(fh)


def _option_list(value, key: str) -> List[str]:
    """A sheet option as argv: a string is shell-split, a list is used as is."""
    if value is None:
        return []
    if isinstance(value, str):
        return shlex.split(value)
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    raise ValueError("[batch] %s must be a string or a list, got %r" % (key, type(value).__name__))


def _sample_names(rows: List[Dict], path: str) -> List[str]:
    names: List[str] = []
    for i, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            raise TypeError("sample %d in %s is not a table" % (i, path))
        name = str(row.get("name") or "").strip()
        if not name:
            raise ValueError("sample %d in %s has no 'name'" % (i, path))
        if name in names:
            raise ValueError("%s uses the sample name %r more than once" % (path, name))
        names.append(name)
    return names


def load_sheet(path: str) -> Sheet:
    """Parse *path* into samples, the options they run with, and the job count.

    Every path is made absolute against the sheet's directory, so the command can run from
    anywhere.
    """
    data = _read_sheet(path)
    rows = data.get("samples") or []
    if not rows:
        raise ValueError("%s defines no samples. See `metalite batch --help`." % path)
    base = os.path.dirname(os.path.abspath(path))
    names = _sample_names(rows, path)

    samples: List[Sample] = []
    layouts = set()
    for row, name in zip(rows, names):
        assembly = row.get("assembly")
        r1 = row.get("r1")
        if not assembly or not r1:
            raise ValueError("sample %r in %s needs 'assembly' and 'r1'" % (name, path))
        r2 = row.get("r2")
        layout = row.get("layout") or ("paired" if r2 else "single")
        if layout not in ("paired", "single", "interleaved"):
            raise ValueError(
                "sample %r in %s: layout must be paired/single/interleaved, got %r"
                % (name, path, layout)
            )
        if layout == "paired" and not r2:
            raise ValueError(
                "sample %r in %s: layout is 'paired' but no 'r2' was given" % (name, path)
            )
        layouts.add(layout)
        samples.append(
            Sample(
                name=name,
                assembly=os.path.join(base, str(assembly)),
                r1=os.path.join(base, str(r1)),
                r2=os.path.join(base, str(r2)) if r2 else "",
                layout=layout,
            )
        )

    # binning classifies one read set, so a mixed layout would be misread as one sample.
    if len(layouts) > 1:
        raise ValueError(
            "%s mixes read layouts (%s). Every sample must use the same layout, because `binning` "
            "reads one layout for the whole run." % (path, ", ".join(sorted(layouts)))
        )

    batch = data.get("batch") or {}
    binners = _binners(batch.get("binners"), path)
    refinement = _option_list(batch.get("refinement"), "refinement")
    reassembly = _option_list(batch.get("reassembly"), "reassembly")
    jobs = batch.get("jobs", 1)
    try:
        jobs = int(jobs)
    except (TypeError, ValueError):
        raise ValueError("%s: [batch] jobs must be a whole number, got %r" % (path, jobs)) from None
    if jobs < 1:
        raise ValueError("%s: [batch] jobs must be at least 1, got %d" % (path, jobs))
    return Sheet(
        samples=samples,
        binners=list(binners),
        refinement=refinement,
        reassembly=reassembly,
        jobs=jobs,
    )


def _binners(value, path: str) -> Tuple[str, ...]:
    """The binners a sheet names, as names, refusing any that cannot run in batch mode."""
    names = _option_list(value, "binners")
    # A sheet string may be "a b" or "a,b"; the CLI flag is comma-separated.
    tokens: List[str] = []
    for name in names:
        tokens.extend(part for part in name.split(",") if part.strip())
    if not tokens:
        return DEFAULT_BINNERS
    cleaned: List[str] = []
    for token in tokens:
        name = token.lstrip("-")
        if name.startswith("preset"):
            raise ValueError(
                "%s: [batch] binners takes binner names, not a preset, because a preset may "
                "include a depth-table binner. Use one of: %s" % (path, ", ".join(BATCH_BINNERS))
            )
        if name not in _binning.BINNERS:
            raise ValueError(
                "%s: %r is not a binner. Use one of: %s"
                % (path, token, ", ".join(_binning.BINNERS))
            )
        if name not in BATCH_BINNERS:
            raise ValueError(
                "%s: %s bins from a depth table, which batch does not build; it reads every "
                "sample's reads itself. Use one of: %s" % (path, name, ", ".join(BATCH_BINNERS))
            )
        if name not in cleaned:
            cleaned.append(name)
    return tuple(cleaned)


# --- planning -----------------------------------------------------------------------------------


def _binner_flags(binners: List[str]) -> List[str]:
    return ["--" + b for b in binners]


def _read_args(sample: Sample) -> List[str]:
    if sample.layout == "paired":
        return ["-1", sample.r1, "-2", sample.r2]
    flags: List[str] = ["--single-end"] if sample.layout == "single" else ["--interleaved"]
    return flags + [sample.r1]


def _all_reads(samples: List[Sample]) -> List[str]:
    """Every sample's read files, for the cross-sample alignments of one assembly."""
    argv: List[str] = []
    for sample in samples:
        argv += _read_args(sample)
    return argv


def _binner_dirs(study: str, sample: str, binners: List[str]) -> List[str]:
    return [os.path.join(study, INITIAL_BINNING, sample, "%s_bins" % b) for b in binners]


def _refined_dir(study: str, sample: str, refinement_args: List[str]) -> str:
    """The consolidated bin set `bin_refinement` writes, from its own ``-c``/``-x``."""
    completeness, contamination = 70.0, 10.0
    for i, token in enumerate(refinement_args):
        name, eq, value = token.partition("=")
        if name in ("-c", "--completeness"):
            completeness = float(value if eq else refinement_args[i + 1])
        elif name in ("-x", "--contamination"):
            contamination = float(value if eq else refinement_args[i + 1])
    return os.path.join(
        study, REFINEMENT, sample, constants.refined_bins_dirname(completeness, contamination)
    )


def plan(
    samples: List[Sample],
    binners: List[str],
    refinement_args: List[str],
    reassembly_args: List[str],
    study: str,
    threads: Optional[int],
) -> List[_Step]:
    """Every child command the sheet implies, in the order they run.

    One binning step per sample (naming every sample's reads), then one refinement step, then one
    reassembly step, both only when the sheet gives them arguments.
    """
    reads = _all_reads(samples)
    thread_args = ["-t", str(threads)] if threads else []
    steps: List[_Step] = []
    for sample in samples:
        steps.append(
            _Step(
                sample=sample.name,
                module="binning",
                argv=[
                    "-a",
                    sample.assembly,
                    "-o",
                    os.path.join(study, INITIAL_BINNING, sample.name),
                ]
                + thread_args
                + reads
                + _binner_flags(binners),
                output=os.path.join(study, INITIAL_BINNING, sample.name),
            )
        )
    if refinement_args:
        for sample in samples:
            steps.append(
                _Step(
                    sample=sample.name,
                    module="bin_refinement",
                    argv=["-b", ",".join(_binner_dirs(study, sample.name, binners))]
                    + ["-o", os.path.join(study, REFINEMENT, sample.name)]
                    + thread_args
                    + refinement_args,
                    output=os.path.join(study, REFINEMENT, sample.name),
                )
            )
    if reassembly_args and not refinement_args:
        raise ValueError(
            "[batch] reassembly reworks the refined bin set, so it needs [batch] refinement too"
        )
    if reassembly_args:
        for sample in samples:
            if sample.layout != "paired":
                raise ValueError(
                    "sample %r is %s-end, and reassembly needs a read pair (-1/-2). Drop "
                    "[batch] reassembly, or run `reassemble_bins` by hand."
                    % (sample.name, sample.layout)
                )
            steps.append(
                _Step(
                    sample=sample.name,
                    module="reassemble_bins",
                    argv=["-b", _refined_dir(study, sample.name, refinement_args)]
                    + ["-1", sample.r1, "-2", sample.r2]
                    + ["-o", os.path.join(study, REASSEMBLY, sample.name)]
                    + thread_args
                    + reassembly_args,
                    output=os.path.join(study, REASSEMBLY, sample.name),
                )
            )
    return steps


# --- running ------------------------------------------------------------------------------------


def _finished(output: str) -> bool:
    """True when *output* holds a finished module run, as the module itself records it."""
    record = os.path.join(output, "run_config.json")
    if not os.path.isfile(record):
        return False
    return not os.path.isfile(os.path.join(output, "RUN_INCOMPLETE"))


def _child(argv: List[str], config: Optional[str]) -> List[str]:
    """The command line for one step: this interpreter, the CLI, the inherited global flags."""
    from ..cli import inherited_global_flags

    tail = ["--config", config] if config else []
    return [sys.executable, "-m", "metalite.cli"] + inherited_global_flags() + argv + tail


def _check_inputs(samples: List[Sample]) -> None:
    missing: List[str] = []
    for sample in samples:
        for what, path in (("assembly", sample.assembly), ("r1", sample.r1), ("r2", sample.r2)):
            if path and not os.path.isfile(path):
                missing.append("%s (%s of %s)" % (path, what, sample.name))
    if missing:
        error("Input file(s) not found:\n  " + "\n  ".join(missing))


EXAMPLE_SHEET = """\
# Batch sheet: one row per sample, each assembled on its own.
#
# Every sample's assembly is binned against every sample's reads, so an organism present in two
# samples has two depth columns. Only BAM-reading binners run here: %s.

[batch]
# Which binners to run. Names only (no --preset): a preset may include metaBAT2 or MaxBin2, which
# bin from a depth table this command does not build. Default: semibin2.
binners = ["semibin2", "quickbin"]
# Samples processed at once. Their steps write to LOGS/<sample>.<module>.stdout/.stderr, and the
# thread budget is divided between them unless -t is given.
jobs = 1
# Optional. Drop this line to skip refinement; the arguments are bin_refinement's own.
refinement = "-c 70 -x 10"
# Optional, and only with paired reads. Drop this line to skip reassembly.
reassembly = ""

[[samples]]
name = "S1"
assembly = "ASSEMBLY/S1/final_assembly.fasta"
r1 = "READS/S1_1.fastq.gz"
r2 = "READS/S1_2.fastq.gz"

[[samples]]
name = "S2"
assembly = "ASSEMBLY/S2/final_assembly.fasta"
r1 = "READS/S2_1.fastq.gz"
r2 = "READS/S2_2.fastq.gz"
"""


def example_sheet() -> str:
    """A commented batch sheet, with the binners this command can run."""
    return EXAMPLE_SHEET % ", ".join(BATCH_BINNERS)


def _elapsed(seconds: float) -> str:
    """A short duration for a completion line: ``12s``, ``4m12s``, ``1h04m``."""
    seconds = round(seconds)
    if seconds < 60:
        return "%ds" % seconds
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return "%dm%02ds" % (minutes, secs)
    hours, minutes = divmod(minutes, 60)
    return "%dh%02dm" % (hours, minutes)


def _log_path(log_dir: str, step: _Step) -> str:
    return os.path.join(log_dir, "%s.%s" % (step.sample, step.module))


def _run_step(step: _Step, config: Optional[str], log_dir: Optional[str]) -> None:
    """Run one step, streaming to the screen, or to ``LOGS/`` when several run at once."""
    comm("")
    announcement("%s: %s" % (step.label.upper(), step.module))
    comm("command: %s" % " ".join(shlex.quote(part) for part in step.argv))
    redirect = {}
    if log_dir:
        if not runner.dry_run:
            os.makedirs(log_dir, exist_ok=True)
        redirect = {
            "stdout_path": _log_path(log_dir, step) + ".stdout",
            "stderr_path": _log_path(log_dir, step) + ".stderr",
        }
    # A failing step raises ToolError, which `cli` reports with the command and the tool's own
    # output; the banner above says which sample and module it was.
    run(_child([step.module] + step.argv, config), tool=step.module, **redirect)


def _timed_step(step: _Step, config: Optional[str], log_dir: Optional[str]) -> float:
    started = time.monotonic()
    _run_step(step, config, log_dir)
    return time.monotonic() - started


def _stages(steps: List[_Step]) -> List[List[_Step]]:
    """The steps grouped by module, in plan order: all binning, then refinement, then reassembly.

    A stage is a barrier: a sample's refinement must not start before its binning finished, and
    grouping by module keeps that true while leaving the samples inside a stage independent.
    """
    stages: List[List[_Step]] = []
    for step in steps:
        if not stages or stages[-1][0].module != step.module:
            stages.append([step])
        else:
            stages[-1].append(step)
    return stages


def _run_stage(
    stage: List[_Step], jobs: int, config: Optional[str], log_dir: Optional[str]
) -> List[Tuple[_Step, BaseException]]:
    """Run one stage, at most *jobs* steps at once. Returns the steps that failed.

    A failure stops new steps from starting, but the running ones are left to finish so their
    records and logs are complete; the caller reports every failure it got.
    """
    if jobs == 1:
        for step in stage:
            _run_step(step, config, None)
        return []
    # The parallel path is only used when several steps run at once, which is when
    # main() creates LOGS/; assert it so _log_path below takes a str.
    assert log_dir is not None, "a multi-job stage writes to LOGS/"

    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    failures: List[Tuple[_Step, BaseException]] = []
    remaining = iter(stage)
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        pending: Dict = {}

        def start_next() -> None:
            for step in remaining:
                pending[pool.submit(_timed_step, step, config, log_dir)] = step
                return

        for _ in range(min(jobs, len(stage))):
            start_next()
        while pending:
            done, _ = wait(set(pending), return_when=FIRST_COMPLETED)
            for future in done:
                step = pending.pop(future)
                try:
                    seconds = future.result()
                except BaseException as exc:  # noqa: BLE001 - collected and reported by main
                    failures.append((step, exc))
                    comm("")
                    warning(
                        "%s failed; its output is in %s.stderr"
                        % (step.label, _log_path(log_dir, step))
                    )
                    continue
                comm(
                    "%s finished in %s; log: %s.stdout"
                    % (step.label, _elapsed(seconds), _log_path(log_dir, step))
                )
            if failures:
                # Let what is already running finish, then stop the cohort.
                for future in list(pending):
                    try:
                        future.result()
                    except BaseException as exc:  # noqa: BLE001
                        failures.append((pending[future], exc))
                pending.clear()
                break
            for _ in range(len(done)):
                start_next()
    return failures


def main(argv: List[str]) -> int:
    args = _parse_args(argv)
    if args.example:
        print(example_sheet())
        return 0
    # Validated here so a broken config stops the cohort before its first sample, not inside it.
    settings = load_settings(args.config)

    try:
        chosen = _binners(args.binners, "--binners") if args.binners else ()
        sheet = load_sheet(args.sheet)
    except (OSError, ValueError, TypeError) as exc:
        error(str(exc))
        return 1
    samples = sheet.samples
    binners = list(chosen or sheet.binners)
    jobs = args.jobs if args.jobs is not None else sheet.jobs
    if jobs < 1:
        error("-j/--jobs must be at least 1, got %d" % jobs)
        return 1

    # One budget per cohort, divided between the samples that run at once: N steps each taking the
    # whole budget would oversubscribe the machine N times.
    threads = args.threads
    if threads is None and jobs > 1:
        budget = limits.resolve(settings.limits)
        threads = max(1, budget.threads // jobs)
        comm(
            "%d samples run at once, so each step gets %d of the %d-thread budget"
            % (jobs, threads, budget.threads)
        )

    study = os.path.abspath(os.path.expanduser(args.output))
    try:
        steps = plan(samples, binners, sheet.refinement, sheet.reassembly, study, threads)
    except ValueError as exc:
        error(str(exc))
        return 1

    if not runner.dry_run:
        _check_inputs(samples)
    if runner.resume:
        skipped = [step for step in steps if _finished(step.output)]
        for step in skipped:
            comm(
                "skipping %s: it finished (run_config.json present, no RUN_INCOMPLETE)" % step.label
            )
        steps = [step for step in steps if step not in skipped]
        if not steps:
            announcement("BATCH: EVERY STEP IS ALREADY DONE")
            return 0

    announcement(
        "BATCH: %d SAMPLE(S), %d STEP(S), %d AT A TIME, BINNERS %s"
        % (len(samples), len(steps), jobs, " ".join("--" + b for b in binners))
    )
    comm(
        "every assembly is binned against every sample's reads (%d alignments per assembly)"
        % len(samples)
    )

    log_dir = os.path.join(study, "LOGS") if jobs > 1 else None
    for stage in _stages(steps):
        failures = _run_stage(stage, jobs, args.config, log_dir)
        if failures:
            for step, failure in failures:
                print()
                print("%s failed:" % step.label)
                print(str(failure))
            error(
                "%d of %d step(s) failed. Their output is in %s."
                % (len(failures), len(stage), log_dir or "the output above")
            )
            return 1

    announcement("BATCH FINISHED")
    return 0
