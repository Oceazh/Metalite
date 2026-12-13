# Conda environments

Metalite's own code needs only Python 3.13 and a few Python packages, which `pip install`
provides. The third-party tools the three modules run (metaBAT2, SPAdes, CheckM2 and so on) live in
three conda environments defined here.

They are grouped by what can and cannot be solved together:

| File | Environment | Module | Main tools |
|---|---|---|---|
| `core.yaml` | `metalite-core` | binning, bin_refinement, reassemble_bins | metabat2, maxbin2, concoct, quickbin (bbmap + java), minimap2, bwa, bwa-mem2, samtools, spades, gunc |
| `nn-cpu.yaml` | `metalite-nn` | `binning --semibin2` / `--vamb` / `--comebin` | base pytorch build; the learned binners are added by `install-env` from `[install] neural_binners` (default: semibin) |
| `nn-cuda.yaml` | `metalite-nn` | as above, all three by default | base pytorch + pytorch-cuda; default `neural_binners` is all three |
| `checkm2.yaml` | `metalite-checkm2` | bin_refinement, reassemble_bins | checkm2 |

- **core** holds everything with no conflicting dependencies, so the aligner and samtools stack is
  solved once and all three modules share it.
- **The nn spec is generated.** `install-env nn` starts from `nn-cpu.yaml` or `nn-cuda.yaml`
  (the pytorch build) and appends the conda package of every learned binner selected in
  `[install] neural_binners` or with `install-env nn --binners`. The CPU default is semibin only.
- **COMEBin is opt-in on CPU.** Its bioconda package depends on checkm-genome, whose post-link
  downloads ~1.4 GB of CheckM1 data during the solve, so it is not installed unless asked for.
- **nn-cuda** adds the `pytorch` and `nvidia` channels, which is where the CUDA build of
  pytorch comes from; conda-forge publishes only the CPU build.
- **nn** is separate because pytorch is large. Its environment is always named `metalite-nn`; the
  spec it is built from is chosen by `[install] neural_backend` in `metalite.toml`: `auto` (CUDA
  on a machine with a GPU, CPU otherwise), `cpu` or `cuda`. One name, two builds.
- **checkm2** has no common solution with GUNC, so it is a separate solve.

## Usage

`metalite install-env` with no arguments builds what `[install]` says this machine needs: core,
the neural environment, and checkm2 unless its entry is off.

```bash
metalite install-env                 # core + nn + checkm2, per [install]
metalite install-env core            # one environment
metalite install-env binning         # the environment a module uses, by module name
metalite install-env nn --binners semibin,vamb   # choose the learned binners
metalite install-env --all           # every environment (nn from the selected backend)
```

Or build a spec directly with mamba or conda. The environment name is in the yaml, and Metalite looks
environments up by name, so either route works. `metalite-nn` is the exception: `install-env`
assembles it from the base yaml plus the selected binners, so build it through `install-env`
unless you add the binner packages yourself:

```bash
mamba env create -f src/metalite/envs/core.yaml
mamba env create -f src/metalite/envs/nn-cpu.yaml     # nn-cuda.yaml on a CUDA host (base pytorch only)
mamba env create -f src/metalite/envs/checkm2.yaml
```

`install-env` adds what `mamba env create` does not: it skips environments that already exist,
verifies each one, picks the nn spec from `[install] neural_backend`, writes lockfiles, and retries
a failed parallel solve serially.

Modules find their environment by name, so nothing needs to be activated first. Environment names
from earlier layouts (`metawrap2-bins`, `metawrap2-reads`, `metawrap2-binqc`, `metawrap2-learned`)
still resolve and map onto these three.

The files are inside the package so they ship with the wheel, and `install-env` works from a
`pip install` as well as from a checkout.

## Lockfiles

The YAML files set minimum versions, so they keep solving as tools are updated, and a solve today
can differ from one a year ago. Where a dependency the tool does not cap has broken it, the yaml caps
that dependency too, with the reason beside the pin. For an exact rebuild, `locks/` holds linux-64
lockfiles for `core`, `nn-cpu`, `nn-cuda` and `checkm2`: the output of `conda list --explicit
--md5` (every package's URL and checksum). `tests/test_env_locks.py` checks that each lockfile has
every package its yaml lists, at a version the yaml allows.

```bash
metalite install-env --all --from-lock     # build from the committed lockfiles
metalite install-env core --lock           # write a lockfile from an environment you built
```

The Lockfiles workflow (`.github/workflows/lockfiles.yml`) re-solves every environment monthly and
pushes any changed lockfiles to the `chore/refresh-lockfiles` branch for review. Environments added
since the last refresh get a lockfile on the next run.

## No Python in the environments

The environments hold only external tools. Metalite's helper scripts (`metalite.scripts.*`,
`metalite.vendor.*`) run in the Python that Metalite was installed into (see
`metalite/pyrun.py`), so no environment needs a copy of Metalite or its plotting stack.
