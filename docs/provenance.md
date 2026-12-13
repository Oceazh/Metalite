# Provenance & reproducibility

Metalite writes a record of each run to its output directory and appends it to a per-machine history.

## Per run, in the output directory

| File | Contents |
|---|---|
| `run_config.json` | full run record: module, version, all resolved parameters (incl. defaults), config file, conda env, databases, platform, timing, inputs, exact commands, tool versions used, and the complete lineage |
| `run_environment.json` | what the run used, written before any tool runs: the environment's full conda package list, the Metalite git commit, and each database's content fingerprint |
| `run_commands.txt` | the exact commands run, in order; the first line is the top-level `metalite <module>` reproducer |
| `provenance.txt` | readable history of every Metalite step that led to this output, with each step's CPU time, wall time and peak memory |
| `metalite.log` | one timestamped log of Metalite's own messages and every line of every tool (rotates at 256 MB) |
| `run.stdout` / `run.stderr` | raw tool output (streamed live to the screen and captured here) |

`run_environment.json` is written first, so a run that fails early still records its environment.

### Database fingerprints

A database can be updated in place under the same path. For each database, `run_environment.json`
records:

- which of its defining files are present,
- their total size,
- a fingerprint built from their names, sizes and modification times.

The fingerprint changes when the database is rebuilt, so you can find which analyses used a
database you have since replaced. `metalite doctor` reports the same fingerprints.

### Source tree

One version string such as `0.1.0` can cover several source trees, including locally edited ones.
From a git checkout, `run_environment.json` also records the commit, branch, `git describe`, and whether the
tree was dirty. From an installed wheel it records `{"kind": "installed"}`, and the version string
is the full description.

## Lineage propagation

When an input is a Metalite output directory, its history is merged in, de-duplicated across
inputs. Provenance carries across chained runs (binning → bin_refinement → reassembly), so the final `provenance.txt` traces back to the raw reads.

## Per machine

Every module invocation appends a line to `~/.metalite/history.jsonl` (or `$METALITE_HISTORY`).
The file is kept when outputs are deleted and is never pruned. A failed history write does not stop
the run.

```bash
metalite history                     # the 20 most recent runs
metalite history --failed            # what didn't finish
metalite history --module binning --commands   # exact command lines, to re-run or paste
metalite history --stats             # runs and time spent, per module
metalite history --diff RUN RUN      # what differed between two runs
```

Each run writes a `started` entry and then its outcome, so a killed run still has an entry.

## Verified resume

`--resume` reads the run manifest (`manifest.json`): each step's command, duration, outcome, and
fingerprinted inputs and outputs. A step is skipped if:

- it completed,
- its outputs are all still present and non-empty, and
- none of its inputs has changed.

Fingerprints hash the file size plus the first and last megabyte, so checking a 100 GB library
takes as long as a small one. `--strict-fingerprints` hashes whole files.

```bash
```

The `--resume` column uses the same check as `--resume`. The audit also runs at the end of every
run and flags steps that reported success but produced no output.

A step run with `--executor slurm` also records `executor` (`"slurm"`), `scheduler_job_id`, and in
its `grant` the job's `threads`, `memory_gb`, `job_name` and any `partition`, `gres` or `gpus`. The
job ID is written before the driver starts waiting, so `--resume` reconnects to a job that is still
running instead of submitting it twice. See [Running on Slurm](usage.md#running-on-slurm).

## Reproducing a run

- Re-run the top line of `run_commands.txt`.
- Rebuild the environment from its committed lockfile:
  `conda create -n metalite-core --file src/metalite/envs/locks/core.linux-64.lock`
  (or `metalite install-env bins --from-lock`).
- Compare the database fingerprints in `run_environment.json` with what you have now.
- `metalite --dry-run <module> ...` prints and records the commands without executing them.
- `metalite --resume <module> -o <dir> ...` continues a run, re-running anything it cannot verify.

## Per-step resource use

Steps are reaped with `os.wait4`, so the manifest records each step's peak memory, CPU time and
wall time. Under `--executor slurm` the same keys come from `sacct` (`ElapsedRaw`, `UserCPU`,
`SystemCPU` and the largest `MaxRSS` of the job's steps). The manifest records them so a later run can be compared with an earlier one: the built-in disk and memory
estimates.

A step that used a GPU also records `peak_gpu_memory_bytes` and `gpu_devices`. `rusage` does not
report GPU memory, so the value is the most VRAM a single device held for the step's own
processes, sampled every 5 seconds while it ran. Other jobs on the same card are not counted and
devices are not summed, so the value shows whether the step fits on one card. A step that used no
GPU records neither key.

The output-to-input ratio is a lower bound on the disk multiplier, because scratch is deleted when
a step finishes and its peak size is not recorded. Peak memory is exact; peak VRAM is a 5-second
sample, so a shorter spike can be missed.
