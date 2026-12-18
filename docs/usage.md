# Usage

```bash
metalite -h                       # list modules and utilities
metalite <module> -h              # per-module options
mw2 -h                             # the same thing; mw2 is metalite under a shorter name
```

`-h` shows each option's accepted values and default (`[0-100] [default: 70]`).

Each module runs separately and writes to one `-o` output directory:

```bash
metalite binning -a assembly.fa -o binning_out -t 24 --metabat2 --maxbin2 \
    sampleA_1.fastq sampleA_2.fastq sampleB_1.fastq sampleB_2.fastq
```

Gzipped inputs (`.gz`) are accepted. Modules also run as `python -m metalite.modules.binning ...`.
Per-module options are in [Modules](modules.md).

## Batching a cohort: `batch`

`batch` bins a cohort whose samples were assembled **separately**. Each sheet row is one sample: a
name, its assembly, and its reads. Every assembly is binned against **every** sample's reads, so a
binner sees cross-sample depth: an organism that occurs in two samples has two depth columns, which
is what separates it from a relative that occurs in one.

```toml
[batch]
# Names only, no --preset: a preset may include metaBAT2 or MaxBin2, which bin from a depth table
# that this command does not build.
binners = ["semibin2", "quickbin"]
jobs = 4                       # samples processed at once (default 1)
refinement = "-c 70 -x 10"     # optional; drop the line to skip refinement
reassembly = ""                # optional, paired reads only; drop it to skip reassembly

[[samples]]
name = "S1"
assembly = "ASSEMBLY/S1/final_assembly.fasta"
r1 = "READS/S1_1.fastq.gz"
r2 = "READS/S2_1.fastq.gz"
```

```bash
metalite batch --example > samples.toml        # a commented sheet
metalite batch samples.toml -o cohort/ -t 16   # binning, then refinement, then reassembly
metalite --dry-run batch samples.toml -o cohort/   # print every child command, run nothing
```

- **Only BAM-reading binners run here**: CONCOCT, SemiBin2, VAMB, COMEBin and QuickBin. They read
  the alignments themselves, which is what makes cross-sample coverage useful in one pass.
  metaBAT2 and MaxBin2 bin from a depth table, so naming them is an error rather than a silent
  single-sample run.
- **The cost is N x N alignments.** `binning` aligns every read set it is given to the assembly it
  is given, and `batch` gives each sample's run all of the cohort's reads. That is the price of
  cross-sample depth; run the cohort in one go rather than per sample to pay it once.
- **All samples must share one read layout** (paired, single or interleaved), because `binning`
  classifies one layout for the whole run.
- **`jobs`/`-j` runs that many samples at once**, one step of each; the CLI flag overrides the
  sheet. A stage is a barrier (all binning, then all refinement, then all reassembly), so a
  sample's refinement never starts before its binning finished. Output of a parallel step goes to
  `LOGS/<sample>.<module>.stdout`/`.stderr` instead of the screen, and a completion line names the
  log. `-t` is the grant **per step**; without it the budget is divided by `jobs`.
- The first failure stops new steps from starting (running ones finish), and the cohort exits 1
  naming the steps that failed. Each step writes its own `run_config.json` and `metalite.log`
  under `INITIAL_BINNING/<sample>/`, `BIN_REFINEMENT/<sample>/` and `BIN_REASSEMBLY/<sample>/`.
- `--resume` skips a step whose directory holds a finished run (`run_config.json` present, no
  `RUN_INCOMPLETE`); `--force` re-runs everything.

## Global options (before the module name)

| Option | Effect |
|---|---|
| `--dry-run` | print/record the commands without running them |
| `--force`   | overwrite an existing Metalite output directory |
| `--resume`  | reuse an existing output directory, re-running anything it cannot verify |
| `--verbose-logs` | don't collapse repeated tool messages in the captured logs |
| `--heartbeat-seconds N` | seconds without output before a progress heartbeat; 0 turns it off |
| `--skip-space-check` | start even if the disk-space estimate says there is no room |

These options and the resource limits below (`--max-threads`,
`--max-disk-fraction` and the rest) are passed on to every step. Each step still gets its own share
of threads and memory from the study's budget.

## Output while a step runs

A tool's output is shown live and copied to `run.stdout` / `run.stderr`. Progress-bar redraws and
repeated messages are collapsed: after 20 copies, one copy is kept every 30 s with its latest
values. `--verbose-logs` turns this off.

Metalite adds two kinds of line to the screen. Neither is written to `run.stdout` / `run.stderr`.
A step's screen output is its log file, so they appear there
(`tail -f study/logs/binning.log`).

Heartbeat. COMEBin training and SemiBin2 clustering can print nothing for hours. After 60 s with no
output, one line per silent minute gives the elapsed time, the length of the silence and the
tool's last line. Before a tool has printed anything, the line says so.

```
[metalite] run_comebin.sh is still running, 4h12m elapsed, silent for 2m00s; last line: NN training: epoch=85/200, batches=27, loss=3.45, top1=83.06
```

Low-utilisation warning. If a step has run for five minutes and kept no more than a third of its
granted threads busy on average, it prints one warning:

```
[metalite] comebin has kept 9.1 of its 32 granted cores busy over 2h40m. It is working, not stuck: a step this far below its grant is in a phase that does not parallelise, so more threads will not shorten it. Those idle cores are better spent on other samples (-j) than on this step (-t).
```

The check waits five minutes because most tools start with a single-threaded phase (reading an
index, loading a model). Metalite uses the same measurement after a step finishes to suggest
a larger `-j`. The warning reads CPU time from `/proc`, so it works on Linux only.

Both are set in `[settings]` in `~/.metalite/config.toml`; `--heartbeat-seconds N` overrides the
heartbeat interval for one run:

```toml
[settings]
heartbeat_seconds = 60              # 0 turns heartbeats off
low_utilisation_after_seconds = 300 # 0 turns the warning off
low_utilisation_fraction = 0.33     # the share of the grant a step must keep busy
```

## Score cache

CheckM2 and CheckM2 scores are kept in `~/.metalite/score_cache` and reused by later runs of
`bin_refinement`, `reassemble_bins` and `binning --run-checkm`. A bin is reused only when
its sequences, the scorer, the tool version, the database and the translation-table setting all
match; if the version or database cannot be identified, the run keeps its scores to itself. Set
`score_cache_dir` under `[settings]` to move the cache, or to `""` to turn it off; `--no-score-cache`
turns it off for one run. `run_config.json` records how many scores were reused.

## Resource limits

A `[limits]` block in `~/.metalite/config.toml` sets threads, memory, disk ceiling and GPUs for
every module. Defaults: half the cores, 80% of RAM, and stop when a filesystem the run writes to
passes 70% full and has less than 200 GB free.

Cores and memory are measured from the cgroup this process actually runs in: the leaf named in
`/proc/self/cgroup` and its ancestors up to the cgroup mount point, for both cgroup v1 and v2.
A Slurm job or container limited to 100 GB on a 1 TB host therefore budgets from 100 GB, not
from the host's RAM. `SC_PHYS_PAGES` and `/proc/meminfo` are only the fallback when no finite
cgroup limit exists.

The thread fraction sizes only the *default*, used when neither `-t` nor `[settings] threads` is
given. An explicit `-t N` is honoured up to the cores the run may actually use (cgroup- and
CPU-affinity aware), so `metalite binning -t 8` in a Slurm job given 8 CPUs runs every step with 8
threads, and `-t all` uses all 8. `--max-threads` remains an absolute ceiling for both.

```toml
[limits]
# Share of the cores used by default (when -t is not given). max_threads = 32 sets a count
# instead and wins when both are given; it is also the ceiling an explicit -t is capped at.
max_thread_fraction = 0.5
# Share of the RAM; also what an unset -m resolves to.
max_memory_fraction = 0.8
# Stop a step when a filesystem it writes to passes this fraction full...
max_disk_fraction = 0.7
# ...and has less than this many GB free. 0: the fraction alone decides.
min_free_disk_gb = 200
# GPUs to use. Unset means every GPU present; 0 means none.
max_gpus = 0
# true refuses a GPU step on a card another process is using.
gpu_strict = false
```

Each run prints its budget before starting:

```
Resource budget: 16/32 threads, 102.4 GB/128.0 GB memory, disk ceiling 70% with under 200.0 GB free, 1/1 GPUs
```

* The budget is divided: `metalite batch sheet.toml -j 4` gives each of four concurrent samples a
  quarter, unless `-t` names a per-step grant.
* An explicit `-t N` is honoured up to the cores this run may use (`max_threads` when set, else
  the allocated cores); `-t all` requests all of them. Only the default (no `-t`, no
  `[settings] threads`) is sized by `max_thread_fraction`; passing `-t 8` in an 8-CPU Slurm job
  gives 8, not half of it. A request above the ceiling is capped with a message naming the limit.
* `-m` is capped to the memory budget, with a message naming the setting to raise; unset, it
  resolves to the budget.
* The disk ceiling is a hard stop. A run will not start above it, and a run that crosses it is
  interrupted like Ctrl-C, so `--resume` continues from the last completed step. On a large
  filesystem the free space decides: a volume 70% full with terabytes free is not over the ceiling.
* While a module runs, its output folder holds a `RUN_INCOMPLETE` file, removed when the run
  finishes. A run that stops early (disk ceiling, error, Ctrl-C or a signal) leaves it, with the
  step that stopped, the last finished step and the reason. Treat a folder that has it as
  unfinished. The exit code is 1 after an error and 130 (128 plus the signal number for a signal)
  after an interrupt, and the error's first line is also printed to stderr as
  `metalite <module>: error: ...`.

Per-run global flags: `--max-threads`, `--max-thread-fraction`, `--max-memory-gb`,
`--max-memory-fraction`, `--max-disk-fraction`, `--min-free-disk-gb`, `--max-gpus` and
`--gpu-strict`.
`disk_check_interval` (seconds between disk checks inside a long step) is a `[limits]` setting;
`--disk-check-interval` overrides it. The grant is recorded in the manifest, next to the memory the step used.

## Editing the commands

In `src/metalite/modules/<module>.py`, the `COMMANDS` block holds the tool command templates and
`CONSTANTS` the tunable numbers. Edit them, or override any surfaced value in
`~/.metalite/config.toml`.

## Utilities

| Command | Purpose |
|---|---|
| `metalite check <module>` | verify tools/databases/conda env for a module |
| `metalite check --for "<module command>"` | the databases and envs one command needs, then `ready: yes` or `ready: no` |
| `metalite install-env <module\|--all> [-t N]` | create (and verify) conda env(s), N at a time |
| `metalite install-db <name\|--all> [-t N] [--small]` | download, index, and configure databases |
| `metalite install-db --for <module>` | install the databases one module's command needs |
| `metalite doctor [module]` | probe envs, software and databases; print a status map (alias: `test`) |
| `metalite doctor --fix` | recreate only the broken environments, leaving healthy ones alone |
| `metalite history` | every run on this machine, and when |
| `metalite config init\|show` | scaffold or inspect the config |
| `metalite completion bash\|zsh` | print a shell-completion script |

### Checking one command

`check --for` takes a full module command in quotes, as you would type it, and reports only the
databases and conda envs that command needs. Each missing one is printed with the command that
installs it. The exit code is 0 when the command is ready to run and 1 when something is missing.

```
$ metalite check --for "classify_bins --gtdbtk -b bins/ -o classification/"

annotate --kofam --cazy -b bins/ -o annotation/

  OK       KOFAM_DB            /path/to/metalite_dbs/KOFAM
  MISSING  DBCAN_DB            -> metalite install-db dbcan
  OK       metalite-annotate  conda env

ready: no (1 missing)
```

A leading `metalite` and global flags such as `--dry-run` are accepted.

### Checking on a run

`metalite status` reads the run manifest and shows what `--resume` would do, using the same check.
The `--audit` check also runs at the end of every run.

```
metalite status study/
metalite status study/ --step binning     # inputs, outputs, command, and measured cost
metalite status study/ --audit            # is every recorded output still there and non-empty?
```

### Telling a finished run from an unfinished one

A `bin_refinement` run has finished only if there is no `RUN_INCOMPLETE` file in its output
directory. While it runs, and after it fails or is signalled, that file is present and names the
step and the reason. Key on that file alone: the working `bins*` directories move into
`work_files/` on success, and Binning_refiner's `Refined_*` directory exists only while it is being
written, so neither of them tells you whether the run finished.

For a whole `run` study, per-step status is in `<study>/.metalite/run_steps/manifest.json`, or
`metalite status <study>`. A `--dry-run` writes no marker and is identified by `"dry_run": true` in
`run_config.json`.

A run's status is for the whole run, so a step that fails after the output you care about still
marks the run failed. The clearest case is a module whose last tool only annotates or plots: it can
crash after the bins are written, leaving a usable set behind a record that says the run failed.
Check the output and the log before discarding such a run. If you are deciding whether an assembly is
usable, check that `final_assembly.fasta` exists and is non-empty rather than reading the run's
status, and the same reasoning applies to any reporting step that runs after the artefact it
describes.

### Comparing two runs

```
metalite history                    # the 20 most recent runs
metalite history --failed           # what didn't finish
metalite history --diff RUN RUN     # version, env, databases and command line, side by side
```

Get run ids from `metalite history --json`; a unique prefix is enough.

## Yes/no columns in tables

`gunc_pass` in a `.stats.tsv`, `provirus` in CheckV's quality summary, `Trusted` in cctyper's
`crisprs_all.tab` and `representative` in a `dereplicate` cluster table are read through one
vocabulary, so a table another tool or a script wrote is counted like one Metalite wrote:

| Cell | Read as |
|---|---|
| `yes`, `y`, `true`, `t`, `pass`, `passed`, `1` | yes |
| `no`, `n`, `false`, `f`, `fail`, `failed`, `0` | no |
| empty, `na`, `n/a`, `nan`, `none`, `-`, `pending` | not assessed |

`fits_ceiling` in a `group_samples` `grouping_stats.tsv` is written in the same vocabulary and is
not read back by anything: it says whether that group's co-assembly fits the memory ceiling, and is
blank when the run had no ceiling.

Case is ignored. Metalite writes `yes` and `no`, an empty cell for a row that was assessed and
could not be scored, which is what GUNC gives a bin with too little reference representation to
place, and `pending` for a row the step that fills the column has not reached. The two are
distinguished because a blank cell is one token away from a pass for a reader that tests for `no`,
and a table read while GUNC was still scoring reported every unscored bin as clean that way. Any
other value stops the read with the file, the column, the bin and the value in the message, and the
command exits 1. A value read as a failure understates the set and one read as a pass overstates
it, so neither is a safe guess: counted literally, a table spelling `gunc_pass` as `True`/`False`
gives 0 clean genomes for a sound bin set.

dbCAN's overview table needs its `#ofTools` column as well as `Gene ID`. Without it every CAZyme
call reads as supported by zero tools, so a genome's calls would all be reported as unconfident; a
`#ofTools` cell that is not a whole number stops the read the same way.

## Bin file names

Bins are named `bin_001.fasta` for every binner, from 1, zero-padded. Numbers are per binner:
`metabat2_bins/bin_001` and `maxbin2_bins/bin_001` are unrelated. For CheckM or GTDB-Tk, use
`-x fasta`.

Note the asymmetry if you are scripting around a run: `bin_refinement` **reads** a folder of bins
ending `.fa` or `.fasta`, and always **writes** `.fasta`. A wrapper that globs `*.fa` over an output
folder therefore finds nothing and reports zero bins for a run that delivered hundreds, which is a
mistake that has been made in practice. Glob `*.fasta`, or count the rows of the delivered
`.stats.tsv` instead, which has one row per bin.

## Other flags

* `binning --device {cpu,cuda,cuda:N,auto}` sets where SemiBin2, VAMB and COMEBin train. The default
  `cpu` gives the same result on any host; `auto` uses a GPU if torch sees one; `--preset deep`
  defaults to `cuda`. VAMB costs 4.9 CPU-hours on a GPU against 66.9 on the CPU, and COMEBin trains
  about 33x faster per epoch on a GPU (the upstream benchmark measurements).
* Before each GPU step the card is checked and described in one line:

  ```
  GPU preflight: cuda:1 (NVIDIA GPU), utilisation 0%, 15.2 GB of 16.0 GB free, no other process on it
  ```

  An index the host does not have ends the run. A card another process is using gives a warning
  and the step shares it; `--gpu-strict` or `[limits] gpu_strict = true` refuses instead. See [binning](modules.md#binning).
* `reassemble_bins --max-coverage` (default 50) thins each bin's recruited reads to that depth
  (relative to the bin's assembled length) before SPAdes; the bin with the most reads sets the
  reassembly cost. `--max-coverage 0` keeps every read.
