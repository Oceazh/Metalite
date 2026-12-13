# Coming from MetaWrap1

## Migrating

Most changes are renames. `metalite config migrate <old-config>` converts a MetaWrap1 shell
config.

- The command is `metalite` (also installed as `mw2`). Module names are unchanged. The config file
  is `metalite.toml`.
- Tools run in conda environments created by `metalite quickstart`.
- The `--metabat1` flag is gone; use `--metabat2`.
- `bin_refinement` takes its bin sets as `-b DIR1,DIR2,...` instead of `-A`, `-B` and `-C`, and takes
  more than three. `-A` to `-F` are still accepted.
- `.stats` and `.contigs` files are now `.stats.tsv` and `.contigs.tsv`, with the same contents.
  Bins are `bin_001.fasta` for every binner, so a script that globs `*.fa` needs `*.fasta`.
- Six defaults changed, each based on a measurement.
  To reproduce a MetaWrap1 result:

  | | Metalite default | MetaWrap1 behaviour |
  |---|---|---|
      | Binners | metaBAT2 + SemiBin2 | `--metabat2 --maxbin2 --concoct` |
  | Depth-table identity floor | 90% | `--min-identity 97` |
    | Bin consolidation | selection by score and sequence novelty over intersection, union and difference candidates (`--consolidator refiner`) | `--mw1-refinement` |

- GUNC runs on the final bins and flags chimeric ones. With `--skip-gunc` it does not run and its
  database is not needed.

## Other changes

Binning
- `bin_refinement` adds unions and differences of overlapping bins to Binning_refiner's
  intersections and ranks all candidates in one list. MetaWrap1's method only intersects bins, so
  no output bin can be more complete than the best input bin. With `--consolidator strict-refiner`,
  which
  gates that list on `-c`/`-x`, the same bin sets gave 267 clean HQ MAGs against 230 for MetaWrap1
  1.3.0 on a Hadza gut sample and between one fewer and seven more on CAMI, for fewer CPU-hours on
  CAMI2 (the upstream benchmark measurements). The refiner selects from that same list without
  a completeness gate, which recovers more distinct genomes against the CAMI gold standards and
  delivers bins below `-c`; filter the stats table or use `--consolidator strict-refiner` if every
  delivered bin has to meet the thresholds
  (the upstream benchmark measurements).
- Seven binners, three of them learned (SemiBin2, VAMB, COMEBin), selected by `--preset` tiers, each
  benchmarked end to end. `--preset deep` refines three complementary bin sets.
- GUNC chimera filtering is on by default. A chimeric bin can score as complete and clean in CheckM;
  the clean counts above include only bins that pass both.
- `reassemble_bins` keeps the original bin when reassembly does not improve it, and every refined
  set carries MIMAG tags.
