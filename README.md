# Metalite

Initial binning, bin refinement and bin reassembly: three commands that turn one assembly and its
reads into a set of scored, chimera-checked draft genomes.

![Python](https://img.shields.io/badge/python-3.13-blue)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Metalite is the binning path of the [MetaWrap2](https://github.com/ursky/MetaWrap2) project, split
out into a tool of its own. It keeps MetaWrap1's binners and adds learned ones, a consolidator that
scores candidate bins with CheckM2, GUNC chimera filtering and QuickBin, with automated
multi-environment installation.

## Features

- **Up to seven bin sets, then one.** `binning` runs metaBAT2, MaxBin2, CONCOCT, SemiBin2, VAMB,
  COMEBin and QuickBin; `bin_refinement` merges their bin sets into a better one: intersections,
  unions and differences over one row of contigs, ranked on CheckM2 completeness minus a weighted
  contamination term.
- **Cleaner bins.** Every final bin is checked for chimeras with GUNC and tagged with its MIMAG
  quality tier.
- **Reproducible.** Every run records its commands, tool versions, conda packages and database
  fingerprints, and `--resume` continues from the last finished step.
- **Automated installation.** Three conda environments that Metalite builds, checks
  (`metalite doctor`) and runs for you, including tools that cannot share an environment.

## Quick start

```bash
pip install .                    # Python 3.13, inside a conda env (docs/installation.md)
metalite quickstart -t 8         # build the 3 tool environments; asks about the 2 databases
# no databases now? quickstart --databases none, then later: metalite install-db checkm2 gunc

metalite binning -a assembly.fa reads_1.fq.gz reads_2.fq.gz \
    -o INITIAL_BINNING --preset default -t 16
metalite bin_refinement -b INITIAL_BINNING -o BIN_REFINEMENT -c 70 -x 10 -t 16
metalite reassemble_bins -b BIN_REFINEMENT/metawrap_70_10_bins \
    -1 reads_1.fq.gz -2 reads_2.fq.gz -o BIN_REASSEMBLY -t 16
```

For a cohort of separately assembled samples, `batch` does the three steps per sample and bins each
assembly against every sample's reads (cross-sample depth):

```bash
metalite batch --example > cohort.toml
metalite batch cohort.toml -o cohort/ -t 16
```

`quickstart` builds the environments with `mamba` when it is installed and with `conda` otherwise;
neither is installed for you. Without conda, install
[Miniforge](https://github.com/conda-forge/miniforge) (mamba included) or Miniconda.
[Installation](docs/installation.md) covers the details.

## Modules

| Module | Input | Output |
|---|---|---|
| `binning` | an assembly, its reads (or a depth table, or BAMs) | one bin set per binner, `<binner>_bins/` |
| `bin_refinement` | two or more bin sets from the same assembly | `metawrap_<c>_<x>_bins/` with a `.stats.tsv` per bin, plus a gated set |
| `reassemble_bins` | a bin set and the reads it came from | reworked bins, and the original where reassembly did not help |

Every module also runs on its own (`metalite <module> --help`). Each one is a single Python file
with the commands it runs in a `COMMANDS` block at the top, so changing a tool's flags means
editing one line. `binning` keeps every binner in one registry (`BINNER_SPECS`): a new binner is
one record, its `_run_<name>` function, and its tool in an env spec ([CONTRIBUTING.md](.github/CONTRIBUTING.md)).

### Choosing a preset

| `--preset` | Binners | Use it when |
|---|---|---|
| `default` | metaBAT2 + SemiBin2 | most runs; a GPU helps but is not required |
| `deep` | metaBAT2 + SemiBin2 + COMEBin | you want the most genomes; on a CPU COMEBin costs about 33x more per training epoch |

Binners named on the command line (`--metabat2 --quickbin ...`) replace the preset. `--preset
exhaustive` runs all of them.

## Requirements

- Linux x86-64 (macOS works for most binners), Python 3.13, and conda (mamba optional).
- About 8 cores and 64 GB of RAM; memory grows with the assembly, the number of samples and the
  parallel CheckM2 calls. A GPU is optional and is used by SemiBin2, VAMB and COMEBin.
- About 16 GB of databases (CheckM2 and GUNC).

## Documentation

- [Installation](docs/installation.md): environments, databases, configuration
- [Usage](docs/usage.md): global options, resource limits, utilities, batching
- [Modules](docs/modules.md): every module's options
- [Provenance & reproducibility](docs/provenance.md): what each run records

## Help and contributing

Report bugs and ask questions in [GitHub issues](https://github.com/Oceazh/metalite/issues). Include
the output of `metalite -v`, the full error and the run's `metalite.log`. Development setup is in
[CONTRIBUTING.md](.github/CONTRIBUTING.md).

Metalite is released under the [MIT License](LICENSE).

## Authors and citation

Metalite is derived from MetaWrap2, written by
[Gherman Uritskiy](https://www.linkedin.com/in/gherman-uritskiy-phd-978075b8/) and
[Michael Schatz](http://schatz-lab.org/) (Johns Hopkins University); their MIT copyright notice is
kept in [LICENSE](LICENSE). Report problems with this binning-only edition in this repository's
issues.

There is no Metalite paper. If the binning approach matters to your work, please cite the MetaWrap1
paper it descends from: Uritskiy GV, DiRuggiero J, Taylor J. *MetaWRAP — a flexible pipeline for
genome-resolved metagenomic data analysis.* Microbiome (2018).
[doi:10.1186/s40168-018-0541-1](https://microbiomejournal.biomedcentral.com/articles/10.1186/s40168-018-0541-1)

Please also cite the tools your analysis relied on, such as metaBAT2, SemiBin2, MaxBin2, CONCOCT,
SPAdes, CheckM2, GUNC and QuickBin.
