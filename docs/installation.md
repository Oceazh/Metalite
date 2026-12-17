# Installation

## Quick install

Metalite is a Python package plus three conda environments it builds for the external tools.
Python 3.13 and conda (or mamba) are required; no tools need to be installed by hand. mamba is
used for solving when it is installed, conda otherwise, and neither is installed for you.

```bash
# 1. conda with Python 3.13 (skip if you already have it; mamba is optional).
curl -L -O https://github.com/conda-forge/miniforge/releases/latest/download/Miniforge3-Linux-x86_64.sh
bash Miniforge3-Linux-x86_64.sh -b -p ~/miniforge3
export PATH="$HOME/miniforge3/bin:$PATH"
conda create -n metalite -c conda-forge python=3.13 pip -y
conda activate metalite

# 2. Metalite itself (its Python dependencies come from pip).
git clone https://github.com/Oceazh/metalite.git
cd metalite
pip install .

# 3. The tool environments and databases, then verify everything.
metalite quickstart -t 8
```

`quickstart` builds and checks the three environments (`metalite-core`, `metalite-nn`,
`metalite-checkm2`), then installs the two databases: CheckM2 (~3 GB) for scoring and GUNC
(~13 GB) for the chimera check, about 16 GB in total. It downloads nothing unless you ask:

- `--databases full`: install both.
- `--databases none`, or a non-interactive run: install neither; get them later with
  `metalite install-db checkm2 gunc`.
- Or answer the prompt when running interactively.

For a reproducible install, add `--from-lock`. `--skip-envs` builds no environments and reports
each database's status instead. `--binning-only` is the default here (this tree ships the three
binning modules only); `--modules binning` installs just the environments one module needs.

Afterwards, `metalite doctor` prints what each environment and database is missing, and
`metalite check binning` verifies one module's tools inside the environment a run would use.

No clone wanted? `pip install "git+https://github.com/Oceazh/metalite"` works too; the tool
environments are still built by `metalite quickstart` or `metalite install-env`.

## Installation choices

Metalite itself is a pure Python package; the bioinformatics tools always come from conda
environments. There are three ways to get both, depending on how much you want conda to own.

### A. conda environment + pip (recommended)

Conda manages Python 3.13; pip installs Metalite; `metalite install-env` builds the tool
environments with mamba when it is installed (faster solves) and conda otherwise, then verifies
them. Neither is installed for you.

```bash
conda create -n metalite -c conda-forge python=3.13 pip -y   # `mamba create` if you have mamba
conda activate metalite
pip install .                       # or: pip install -e ".[dev]" while developing
metalite install-env                # core + nn + checkm2, per [install]
metalite doctor
```

### B. Everything from conda/mamba

Create the three environments from the committed specs yourself, then install the package into a
Python environment as usual. The environments are named in their yaml files, and Metalite finds
them by name, so nothing else has to be configured.

```bash
conda env create -f src/metalite/envs/core.yaml
conda env create -f src/metalite/envs/nn-cpu.yaml     # or nn-cuda.yaml on a CUDA host
# nn is the exception: install-env assembles it from this base plus the learned binners
conda env create -f src/metalite/envs/checkm2.yaml

conda create -n metalite -c conda-forge python=3.13 pip -y
conda activate metalite
pip install .
```

`metalite install-env` does more than `conda env create` / `mamba env create`: it skips environments
that already exist, verifies each one, picks the nn spec from `[install] neural_backend`, adds the learned binners from `[install] neural_binners`, records
lockfiles, and retries a failed parallel solve serially. Use it unless you need to control the solve
yourself.

### C. Metalite as a conda package

Build the bundled recipe and install it into any environment; conda then also owns Metalite's
Python dependencies.

```bash
mamba install -n base -c conda-forge conda-build -y
conda build packaging/conda_pkg                 # builds from this checkout
mamba create -n metalite -c conda-forge -c bioconda --use-local metalite -y
mamba activate metalite
metalite install-env core                       # the tools, as in A
```

The recipe is `packaging/conda_pkg/meta.yaml`; it builds `noarch: python`, so the same package works
on any platform with Python 3.13.

### Which environments do you actually need?

| You want to | Environments | Command |
|---|---|---|
| bin with metaBAT2 / MaxBin2 / CONCOCT / QuickBin | `metalite-core` | `metalite install-env core` |
| the `default` preset (adds SemiBin2) | + `metalite-nn` | `metalite install-env nn` |
| refine bins (CheckM2 scoring) | + `metalite-checkm2` | `metalite install-env checkm2` |
| everything | all three | `metalite install-env` |

`metalite-nn` is one environment name built from `nn-cpu.yaml` or `nn-cuda.yaml` (the pytorch
build) plus the selected binners' conda packages. `[install]
neural_backend` (`auto`, `cpu` or `cuda`) chooses which. Switching a machine between them rebuilds
it: `metalite install-env nn --force`.

## Step by step

Metalite is a Python core plus conda environments, one per workflow. Modules that run in sequence
with the same tools share one.

```bash
git clone https://github.com/Oceazh/metalite.git
cd metalite
pip install -e .  # -e: edits take effect without reinstalling
```

This installs `metalite` and the short alias `bl`, which are the same command. For the test
suite and linters, install the development extras: `pip install -e ".[dev]"`.

### Environments

`install-env` builds environments with mamba when it is installed and with conda otherwise, and
verifies each one. It never installs mamba or conda itself:

```bash
metalite install-env                        # core + nn + checkm2, per [install]
metalite install-env nn --binners semibin,vamb,comebin   # choose the learned binners
metalite install-env core            # one environment
metalite install-env binning         # the same one, named by a module that uses it
metalite install-env --all -t 4      # every environment, 4 at a time
```

- Name the environment (`core`, `nn`, `checkm2`) or any module in it (`binning`, `bin_refinement`).
  `--all` builds every environment; `quickstart` builds the same default set.
- `-t` sets how many build at once. Each writes its solver output to a log file, printed on failure.
- Existing environments are kept unless you pass `--force`, so a re-run after an interruption
  builds only what is missing.
- Names from Metalite 2.0.x, such as `bin_refinement-checkm2`, still work and map to the current
  environment.

`install-env` with no arguments builds what `[install]` says this machine needs:

| Environment | Built from | Modules | Why separate |
|---|---|---|---|
| `metalite-core` | `core.yaml` | binning, bin_refinement, reassemble_bins | the binners, aligners, SPAdes and GUNC solve together |
| `metalite-nn` | `nn-cpu.yaml` or `nn-cuda.yaml` | `binning --semibin2` / `--vamb` / `--comebin` | pytorch is large; `[install] neural_backend` picks the CPU or CUDA build, and `[install] neural_binners` picks which learned binners go in. Defaults: semibin on a CPU build, all three on a CUDA build. COMEBin is opt-in on CPU because its conda package pulls ~1.4 GB of CheckM1 data |
| `metalite-checkm2` | `checkm2.yaml` | bin_refinement, reassemble_bins, `binning --run-checkm` | no common solution with GUNC |

The specs end their channel list with `nodefaults`, so Anaconda's `defaults` channel never
takes part in the solve. Without it, conda's default flexible channel priority can mix a package
from `defaults` with conda-forge's build of the same stack; a `metalite-checkm2` built that way
had `defaults`' tensorflow on top of conda-forge's libabseil, and CheckM2 then died on import with
`undefined symbol: ...absl...`. The committed lockfiles are conda-forge-only builds and skip the
solve entirely (`--from-lock`).

Which optional environments a plain `install-env` builds is set in `metalite.toml`:

```toml
[install]
neural = true                  # metalite-nn
checkm2 = true                 # metalite-checkm2
neural_backend = "auto"        # "auto", "cpu" or "cuda": which pytorch build metalite-nn gets
neural_binners = ["semibin"]   # learned binners in metalite-nn; add "vamb" / "comebin"
                               # on CPU, or leave unset (CUDA default: all three)
```

`install-env --all` builds every environment (the nn one from the spec `neural_backend` selects);
naming an environment or a module (`install-env core`, `install-env binning`) builds just that
one. Environment names from the
five-env layout (`metawrap2-bins`, `metawrap2-reads`, `metawrap2-binqc`, `metawrap2-learned`) map
onto these three.

### The binning environment

`metalite-core` holds every binner that is not pytorch-based, plus the three aligners and
samtools that `binning` measures coverage with. QuickBin is Java, so the same env pins `openjdk`.
Multi-sample performance is untested.

```bash
metalite install-env core   # then: metalite binning --quickbin ...
```

### CheckM2

Bins are scored with CheckM2, the only scorer. It needs less memory than CheckM1's full genome
tree and its database is smaller; it is checked separately from GUNC. CheckM2 lives in its own environment because it has no common
solution with GUNC:

```bash
metalite install-env checkm2
metalite install-db checkm2
```

A scoring run stops with a message naming that command when either is missing. `--skip-checkm`
turns the scoring step off for a run that does not need scores.

Two environment problems look like CheckM2 bugs but are not:

- `ImportError: ... libtensorflow_framework.so.2: undefined symbol: ...absl...` - the environment
  mixed Anaconda `defaults`' tensorflow with conda-forge's libabseil (or another mixed solve).
  The specs exclude `defaults` with `nodefaults`; if you hit it, rebuild from the lockfile:
  `metaline install-env checkm2 --from-lock --force`.
- `InconsistentVersionWarning: Trying to unpickle estimator MinMaxScaler from version 1.6.1 when
  using version 1.10.0` - CheckM2's `models/scaler.sav` was pickled with scikit-learn 1.6.1.
  `checkm2.yaml` pins the 1.6 series; an environment solved before that pin (or from an older
  spec) warns and may scale features differently. Rebuild it from the lockfile or the current
  spec.

`OSError: [Errno 12] Cannot allocate memory` at `os.fork()` is the node, not the environment:
CheckM2 creates several multiprocessing managers even at `--threads 1`, and they need process
slots and memory the node did not give it. Check `ulimit -v`, `ulimit -u`, the cgroup memory limit
and free RAM, and run on a node with more memory; `--lowmem` only shrinks DIAMOND, which runs
after those managers are created.

### GUNC

GUNC runs by default in `bin_refinement` and detects chimeric bins, which CheckM2 can score as
complete and clean. It is in `metalite-core` and needs its own database:

```bash
metalite install-env core
metalite install-db gunc              # 6.7 GB download, ~13 GB installed; or pass --skip-gunc
```

`bin_refinement` checks for this database, and for the scorer's, before CheckM starts. If it is missing, the error says
to install it or pass `--skip-gunc`.

### Environments in a directory of your own

`metalite install-env` creates each environment in the conda installation it finds, which is what
most installs want. On a shared machine where the home directory is small or the conda root is
read-only, the environments can be created by hand wherever there is room, with the name Metalite
expects as the last component of the path:

```bash
mamba env create --prefix /scratch/me/metalite-envs/metalite-core -f src/metalite/envs/core.yaml
```

`metalite doctor` finds an environment made that way, and a run enters it with `-p <prefix>`
rather than `-n <name>`, because a name resolves only against the active conda root. The one
requirement is that the last component of the path is the environment's name, so
`.../metalite-core` and not `.../core` or `.../bl_core`. `metalite doctor reads` prints the
prefix it found, which is the quickest way to confirm the path is the one that will be used.

### A shared install for several users

Metalite searches the conda root that holds the running `metalite` environment before looking at
whatever conda is on the caller's PATH. If Metalite is installed in a shared conda root and
`metalite install-env` was run there, other users who run the same `metalite` command find
`metalite-core`, `metalite-nn` and `metalite-checkm2` beside it, even when their own conda lists
only their own envs or no conda is on PATH at all. The conda/mamba used to build and enter an
environment is taken from that root first as well, and `metalite install-env` run by such a user
creates new envs in that root (if it is writable).

If Metalite is installed in a plain Python virtualenv instead, there is no conda root to infer.
Point `[settings] env_manager` at the shared conda's `conda` or `mamba` executable (or export
`MAMBA_EXE` / `CONDA_EXE`): its `envs` directory is then searched and its manager is used.

```toml
[settings]
env_manager = "/shared/miniconda3/bin/conda"
```

## Databases

```bash
metalite install-db --list           # what's available, its sizes, which module needs each
metalite install-db --all -t 4       # download, index, and configure everything
metalite install-db --all --small    # capped-but-real builds: fast, good for testing
metalite install-db --all --dir /data/metalite_dbs   # a different location (default ~/metalite_dbs)
metalite install-db --for bin_refinement              # what this module needs
metalite install-db --for "bin_refinement --skip-gunc"  # a module and its flags
```

`--for` lists the databases needed, with download and on-disk sizes and a total, then installs them
as named databases are installed. The flags you give decide what is needed, so `--for
"bin_refinement --skip-gunc"` leaves GUNC out. A database already set up in the config is skipped.
`--dry-run`, `--small`, `--dir` and `-t` apply as usual.

`install-db` downloads, unpacks and indexes each database (including `checkm data setRoot`). It
writes each path to your config (`~/.metalite/config.toml`, or the file `--config` or
`$METALITE_CONFIG` names) as soon as that database is installed, so later runs find it and an
interrupted install keeps what it finished. `--no-config-update` installs without touching the
config. Databases already present are skipped.

Downloads use several ranged connections when `aria2c` is available and one `curl` connection
otherwise. From a host that throttles per connection, `aria2c` is 6-10x faster. It is optional and
is taken from `PATH`. Both paths run the same
checks. These databases publish no checksums, so each archive is decompressed in full before it is
accepted; one that does not decompress is deleted and downloaded again, up to three attempts. A
server that cannot be reached is retried after 15 s, 60 s and 240 s, and the error gives the
downloader's exit code in words. Set `METALITE_ARIA2C=` (empty) to force `curl`, for example if a
host rate-limits several connections.

Before it starts, `install-db` prints the space needed and the disk ceiling (`max_disk_fraction`
and `min_free_disk_gb` under `[limits]` in the config, or `--max-disk-fraction` and
`--min-free-disk-gb`). For GUNC the archive is deleted only after unpacking, so the space needed
counts the download and the unpacked size together.

| Database | Size | `--small` size | Used by |
|:---|:---:|:---:|:---|
| CheckM2 (`checkm2`) | ~3 GB | – | `bin_refinement`, `reassemble_bins`, `binning --run-checkm` |
| GUNC (`gunc`) | ~13 GB | – | `bin_refinement`, unless `--skip-gunc` |
| **everything** | **~16 GB** | **~16 GB** | |

`install-db --list` prints the current version of this table.

- Sizes are on disk after unpacking and indexing; GUNC's download is 6.7 GB. `~` marks an
  estimate, and the total is a lower bound.
- `–` in the `--small` column means there is no smaller variant; `--small` installs the full
  database.
- GTDB-Tk needs about twice its size free while it unpacks.
- GUNC has one download source. If it is down, `bin_refinement --skip-gunc` runs without it and
  skips only the chimera check.

For GTDB-Tk, fetched by its own downloader, `install-db` runs that downloader in the tool's
environment, records the path in your config, and skips it on a re-run.

Check that a module is ready with `doctor`:

```bash
metalite doctor binning           # env, software and databases, with a status map
metalite doctor --fix             # recreate exactly the environments that are broken
```

It also reports each database's content fingerprint, so a database replaced in place shows as
changed. `test` is the same command under its original name. In scripts, use
`metalite check <module>`, which exits non-zero if the module is not ready.

## Lockfiles

The environment yamls set minimum versions, so a solve today can pick newer dependencies than the
ones tested. The lockfiles in `src/metalite/envs/locks/` list the exact linux-64 builds of an
environment that worked. For anything but development, build from them:

```bash
metalite quickstart -t 8 --from-lock    # every default environment, from its lockfile
metalite install-env --all --from-lock  # or with install-env
metalite install-env core --from-lock   # one environment
metalite install-env core --lock        # write a lockfile from an env you already have
conda create -n metalite-core --file src/metalite/envs/locks/core.linux-64.lock
```

Lockfiles exist for the `core`, `nn-cpu`, `nn-cuda` and `checkm2`
environments. For any other environment, `--from-lock` says there is no lockfile and
solves its yaml instead.

## Configuration

```bash
metalite config init              # writes ~/.metalite/config.toml
metalite config show              # prints the resolved settings
```

- `[settings] threads` sets every module's default. `-t N` overrides it and is honoured up to the
  cores this run may use (Slurm/cgroup aware), so `-t 8` in an 8-CPU job uses 8; `-t all` uses all
  of them. Without either, the `[limits]` fraction (half the cores) sizes the run.
- Database paths and settings go in `metalite.toml`.
- `use_conda_envs = false` uses tools from your PATH instead of the conda envs.

### Migrating an existing configuration

If you have a shell-style config of `KEY=/path` lines:

```bash
metalite config migrate /path/to/old-config -o ~/.metalite/config.toml
```

This keeps database paths, drops obsolete settings with a reason, and flags paths missing on this
machine. The old file is parsed and not executed.

### Finding conda at run time

Tools run as `<manager> run -n metalite-<module> ...` when the env is a named env of the
manager's own conda root, and as `<manager> run -p <prefix> ...` otherwise (another conda root, a
`--prefix` env, or an inactive shell), where the manager is mamba if installed and conda (or
micromamba) otherwise. Interactive shells get it on PATH from `~/.bashrc`; `nohup`, `cron`,
`sbatch` and CI jobs usually do not. Metalite looks, in order, at:

1. `env_manager` under `[settings]` in the config, a path to the mamba or conda executable;
2. the conda root that holds the running Metalite environment (`<root>/bin` or `condabin`);
3. mamba, then conda / micromamba on PATH;
4. `$MAMBA_EXE`, then `$CONDA_EXE`;
5. `bin/` and `condabin/` under `~/miniforge3`, `~/mambaforge`, `~/miniconda3`, `~/anaconda3` and
   `~/micromamba`, for mamba and then conda.

```toml
[settings]
env_manager = "/opt/miniconda3/bin/conda"    # wherever conda (or mamba) lives
```

If none is found, the run stops before any tool starts, lists where it looked, and suggests
`env_manager`, `$MAMBA_EXE`/`$CONDA_EXE`, adding its directory to PATH, or `use_conda_envs = false`.
