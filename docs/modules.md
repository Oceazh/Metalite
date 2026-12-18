# Modules

Metalite keeps MetaWrap1's modules and adds new ones. `metalite <module> -h` lists every option
for a module; this page covers what each module does, its main options and defaults, and measured
behaviour where it helps choose an option. Comparisons between tools are in
the upstream benchmark measurements.

Each module runs in a conda environment grouped by workflow; see [Installation](installation.md).
`metalite install-env --all` builds all of them, and `metalite check <module>` verifies a module's
tools inside the environment the run will use.

## Bins

Three commands, in the order they are used: `binning` produces bin sets, `bin_refinement`
merges them into one and scores it, and `reassemble_bins` improves the bins that look promising.

### binning

Initial binning with metaBAT2, MaxBin2, CONCOCT, SemiBin2, VAMB, COMEBin and/or QuickBin.
`metalite binning`
has no default binner and needs at least one binner flag or a preset. `--preset default` uses
metaBAT2 and SemiBin2, which needs the `metalite-nn` environment (~1.5 GB of pytorch, built by
`quickstart`).

Every binner is one record in the module's `BINNER_SPECS` table, and the table drives the flag
(`--<name>`), the output directory (`<name>_bins`), which binners read alignments, and the
environment each one runs in. Adding one is: a record with its `-h` text, a `_run_<name>` function,
its tool in `envs/core.yaml` (or the two `nn` specs for a pytorch-based binner, plus an
`OPTIONAL_ENVS` entry), a `MODULE_TOOLS` line, and a row in this table. `CONTRIBUTING.md` has the
checklist and `tests/test_binner_registry.py` enforces it.

The seven binners:

| Flag | Binner | Reads from | Environment |
|---|---|---|---|
| `--metabat2` | metaBAT2 | the depth table | `metalite-core` |
| `--maxbin2` | MaxBin2 | the depth table | `metalite-core` |
| `--concoct` | CONCOCT | the BAMs (it builds its own coverage table) | `metalite-core` |
| `--semibin2` | SemiBin2 | the BAMs, trains a model | `metalite-nn` (default) |
| `--vamb` | VAMB | the BAMs, trains a model | `metalite-nn` (opt-in: `install-env nn --binners ...vamb`) |
| `--comebin` | COMEBin | the BAMs, trains a model | `metalite-nn` (opt-in: `install-env nn --binners ...comebin`) |
| `--quickbin` | QuickBin (BBTools) | the BAMs; Java, no GPU | `metalite-core` |

Reads are positional, and `-1`/`-2` are accepted as elsewhere in Metalite, repeatable and mixable
with positional files. A bin or read directory that yields nothing names the suffixes it does hold:
MetaWrap1 writes bins as `.fa` where Metalite reads `.fasta`, and that message is what tells the
two apart.

With no `--device`, the learned binners train on the CPU so that a run is reproducible on any host.
On a machine with GPUs the run now says so and names `--device cuda`, which was about thirty times
faster per epoch on the run that was measured; the default itself is unchanged.

`--near-threshold-margin C,X` keeps bins that fall short of `-c`/`-x` by up to C completeness
points and X contamination points, for example `--near-threshold-margin 10,0` with `-c 90 -x 5`.
Bins meeting `-c`/`-x` are still chosen first and **the set of them is identical to the same run
without the margin**: candidates are ranked in two tiers, the requested tier is packed before any
near-threshold candidate is considered, and the lookahead guard only ever compares a candidate with
alternatives of its own tier. The extra bins can only use contigs that nothing in the requested tier
claimed, and both `work_files/consolidated_bins.tsv` and the delivered
`metawrap_<c>_<x>_bins.stats.tsv` carry a `tier` column reading `requested` or `near_threshold`, so
a downstream step can keep or drop the extra tier without re-scoring anything. The `tier` column is
written only when a margin was asked for.

Why it exists: the thresholds are applied to CheckM2's estimate and the comparison is strict, so
without a margin a bin the estimator puts at 89.4% complete, or at exactly 90.0%, is discarded by
`-c 90` even when it is in truth more complete than that. The margin makes estimation error near the
boundary cost a ranking position instead of the bin. It is off by default because it changes the
recovered genomes.

Prefer a completeness-only margin. Measured against the CAMI gold standards at `-c 90 -x 5`, a
`10,5` margin on four datasets added 12 to 51 bins, of which only 1 to 4 were genuinely
near-complete genomes; `10,0` keeps most of that gain while admitting far fewer genuinely dirty
bins, because the contamination the estimator under-reports is exactly the contamination widening
`-x` lets through (the upstream benchmark measurements).

**The default consolidator changed.** The default is now `--consolidator refiner`, which selects
by score and sequence novelty. The method gated on `-c`/`-x` that was the default in earlier releases is
unchanged and still selectable as `--consolidator strict-refiner`, and `--contamination-weight` and
`--near-threshold-margin` belong to it. Every run records the method it used in `run_config.json`
and in `work_files/consolidator.txt`, and `--resume` refuses to continue a run of one method as
another; a run recorded under an older name resumes as the method it used.

Older spellings all still work and are not listed in `--help`: `--consolidator coverage` and
`--consolidator default` mean `refiner`, `--consolidator metalite`, `--consolidator strict` and
`--consolidator hybrid` mean `strict-refiner`, `--coverage-consolidator` asks for the refiner,
and `--coverage-protect`, `--coverage-max-covered` and `--coverage-min-length` are the former
spellings of `--max-recall`, `--max-covered` and `--min-bin-length`.

The module delivers its full set either way: `metawrap_<c>_<x>_bins` holds what the consolidator
chose, and `work_files/` keeps the candidate pool. Filter the stats table, or pass `--consolidator
strict-refiner`, if every bin you hand on has to meet `-c`/`-x`.

Both built-in methods build the same candidate pool, intersections, unions and differences over
cliques of overlapping input bins, each scored with CheckM2. They differ in the selection. The
refiner ranks candidates on CheckM2 completeness minus a weighted CheckM2 contamination term and
admits a candidate only while most of its sequence is still novel against the bins already kept,
which replaces pairwise contig dereplication: pairwise containment normalises by the smaller of two
bins, so it cannot see sequence a candidate shares with several kept bins at once.

**`-c` is deliberately not a gate under the refiner.** A gate on the candidate pool deletes a genome
before selection can reach it whenever the estimator misjudges its only good bin, and on CAMI3 toy
the estimator puts the best input bin of a truly near-complete genome at a median 12.2%
completeness, which a 90/5 gate cannot see at all. The post-consolidation cleanup follows the
method, so `-c` is not reapplied at the last step either.

**A run that chooses nothing stops.** If the candidate pool is not empty and the chosen set is, the
run is refused rather than written as an empty bin set, because a count of zero cannot be told apart
from a sample that holds no recoverable genome and every consumer reads the count rather than the
exit code. The message names the cause: no candidate carried a score, or every candidate measured
0 bp because the assembly given with `-a` does not share contig names with the bin sets, or the
chosen-set limits removed everything, in which case it prints `--min-bin-length` and the
contamination ceiling that applied. This applies to the refiner only: `--consolidator
strict-refiner`, `--consolidator strict-refiner` and `--mw1-refinement` gate on `-c` and `-x`, so an empty
set under them means nothing met the thresholds and they write an empty final bin set.

**`-x` is honoured.** It sets a ceiling on the chosen set, where it cannot remove a genome that is
already represented, and the post-consolidation cleanup applies the same ceiling, so the two cannot
disagree. The limit is the stricter of `-x` and the method's own 50% ceiling: `-x 5` delivers nothing
above 5% contaminated, and `-x 60` does not relax past 50. Completeness is the threshold this method
does not apply; to gate the delivered bins on `-c` as well, use `--consolidator strict-refiner`, or
filter the stats table.

**The published arms were measured with the 50% ceiling alone in force**, with no `-x` narrowing it,
so a run at a strict `-x` delivers fewer bins than the tables below and in
the upstream benchmark measurements show. Those numbers are measurements and are
not restated for the shipped limit; read them as the method's recall at its own ceiling.

**What the change is based on.** Nine arms were scored in one AMBER run per cohort against one gold
standard on the four CAMI cohorts, counting distinct genomes recovered rather than bins
(the upstream benchmark measurements). At the shipped setting, with `--max-recall` off, the
method recovers more distinct genomes at both 90/5 and 70/10 than Binette, DAS Tool, MAGScoT, UniteM
and each of the three input binners on three of the four cohorts; on CAMI2 skin it is one
near-complete genome behind the best competing arm and ahead of all of them at the high-quality
tier. Its near-complete bin count equals its near-complete genome count on all four cohorts, so no
clean bin it delivers duplicates a genome it already recovered. That is why this setting ships and
`--max-recall` does not: it recovers 7 to 11 more near-complete genomes per cohort and takes total
bins per near-complete genome to 2.3-4.8x.

**Three caveats travel with the refiner.**

- The method as measured also carried a marker-gene contamination term, from duplicated single-copy
  markers and weighted separately from CheckM2's. Nothing in Metalite computes marker genes for
  candidate bins, so what ships is the CheckM2-only variant of the measured method. The API keeps
  the marker term, so a caller that supplies it reproduces the measured configuration.
- On real datasets, where there is no gold standard and clean MAGs are counted per bin, the
  advantage largely disappears once the method's own output is dereplicated, and it loses
  high-quality MAGs on two of the four datasets. Run `dereplicate` on its output if one bin per
  genome is what you want.
- It has never been scored against `--consolidator strict-refiner` through one gold standard. The
  table says it beats every competing tool that could be put through the same gold standard; it does
  not yet say what it does against the method it replaces. The `consolidator` comparison
  (recorded in the upstream benchmark report) has an arm for each method, which is how
  that cell gets filled.

| flag | default | what it does |
|---|---|---|
| `--consolidator refiner` | the default | selects by score and sequence novelty instead of by `-c`/`-x` gating |
| `--max-covered F` | 0.20 | largest share of a candidate's base pairs that may already be covered before it is passed over |
| `--max-recall` | off | also keep a high-quality candidate whose coverers are dirtier, the signature of a chimera that absorbed a clean genome; recovers 7 to 11 more near-complete genomes per CAMI cohort and takes total bins per near-complete genome to 2.3-4.8x |
| `--min-bin-length BP` | 500000 | smallest bin kept, applied to the chosen set and never to the pool |

The refiner's three flags are refused with `--consolidator strict-refiner`, `--consolidator strict-refiner`
and `--mw1-refinement` rather than ignored, and `--contamination-weight` and
`--near-threshold-margin` are refused with the refiner for the same reason; each message names the
method to use instead.

`--preset {default,deep,exhaustive}` picks a binner set. `deep` adds COMEBin and trains it and
SemiBin2 on a GPU (`--device cuda` unless `--device` is given). COMEBin is in the CUDA build of
`metalite-nn` only, so `deep` and `exhaustive` need that build; a CPU-only install stops with a
message saying so. On a CPU COMEBin would cost about 33x
more per training epoch (the upstream benchmark measurements). `gpu` and `slow` are
accepted as aliases of `deep`.

`exhaustive` runs all seven binners (metaBAT2, MaxBin2, CONCOCT, SemiBin2, VAMB, COMEBin and
QuickBin) and, like
`deep`, defaults to `--device cuda`. **No benchmark here recommends it.** The table below is the
reason: MaxBin2 costs 24.5 CPU-hours against metaBAT2's 1.5 and only 37.7% of all the bins in its own set
pass the chimera check, CONCOCT costs 238 CPU-hours, and the consolidator comparison found that more input
bin sets do not by themselves yield more genomes. It is there because `bin_refinement` takes any
number of bin sets and because for one difficult sample, or to see what each binner contributes on
your own data, you may want all of them. Expect it to cost more than every other preset together.

Clean high-quality MAGs (≥70/≤10 and non-chimeric by GUNC) from binning CAMI2 GI's gold assembly:

| tier | binners | HQ | clean HQ | clean/HQ | CPU-h |
|---|---|---|---|---|---|
| `default` | metaBAT2 + SemiBin2 | 131 | 114 | 87.0% | 86.8 (17 on a GPU) |
| `deep` | metaBAT2 + SemiBin2 + COMEBin | 183 | 177 | 96.7% | 52.8 on a GPU |

A CPU run of COMEBin says what it costs before it starts:

```
COMEBin is training on the CPU, which costs about 33x more per epoch than on one GPU (about 0.95 hours per epoch against 102.5 seconds, over 200 epochs). Train it on a GPU with --device cuda, or --device auto on a machine with one (the measured peak was 4.7 GB of GPU memory), or run --preset default, which bins with metaBAT2 and SemiBin2 and leaves COMEBin out.
```

The message is printed once, after `--device auto` has resolved, so it also covers `--comebin`
named without a preset. SemiBin2 and VAMB have no such message: their CPU runs cost hours.

A preset never overrides a binner you named. On real per-sample assemblies the tiers are closer
together; end to end, `default` gives 53 clean MAGs against MetaWrap1's 48 for 43.8 CPU-hours
against 52.5, and `deep` 60 against COMEBin alone's 57. See the upstream benchmark measurements for both
designs and the choice of third binner.

Binner flags:

- `--metabat2`, `--maxbin2` - read the shared depth table `work_files/contig_depth.txt`. MaxBin2's
  per-sample abundance files take its mean columns. `--maxbin2-max-iteration` sets the EM iteration
  limit (default 50, MaxBin2's own); on a 418k-contig co-assembly of 36 samples one iteration took
  about 53 minutes, so 50 take about 40 hours. Binning costs in Benchmarks (3 samples, 17-63k
  contigs) do not scale to that size.
- `--concoct` - opt-in (since 2026-10-02). On `cami2_gi` it used 192 of the 213 binning CPU-hours of
  a three-binner run, for 74 clean MAGs against the classical pair's 64. Coverage comes from
  `concoct_coverage_table.py`; its depths run ~1.73x the jgi table's because `samtools bedcov`
  applies no identity filter.
- `--semibin2` - reads the BAMs (`--input-bam`). `--random-seed` is fixed. Needs contigs of at least
  4000 bp and drops bins under 200 kb regardless of `--min-len`.
- `--vamb` - variational autoencoder over composition and abundance (`--bamdir work_files`). Set
  away from VAMB's defaults: `--minfasta` 200 kb (otherwise no FASTA files), `-o ''` (no binsplitting
  on the `C` separator) and `-m 250` (so contigs `-l` asked for are not discarded). `--seed` is
  fixed, though VAMB does not guarantee determinism.
- `--comebin` - contrastive learning over six augmented views, Leiden clustering at several
  (CUDA build of `metalite-nn` only; the CPU spec leaves COMEBin out because its conda package
  pulls CheckM1 data. On a CPU-only install, `--comebin` stops with that explanation)
  resolutions, chosen by single-copy markers. Runs `run_comebin.sh`; its env includes FragGeneScan,
  HMMER and pplacer. `-d` follows `--device`, `-s` is passed, and `-l` is applied by pre-filtering
  the assembly when `--min-len` is above COMEBin's built-in 1000 bp. Completed stages are kept across
  `--resume`. On CPU, over three CAMI2 samples, it reached epoch 20 of 200 after 305 CPU-hours.
- `--quickbin` - BBTools QuickBin (Java, `metalite-core`); it reads the BAMs itself. `-Xmx` is
  90% of the run's memory grant (`-m`, default 80% of the cgroup limit), and `quickbin.sh` sets
  `-Xms` equal to `-Xmx`: a 100 GB container (80 GB grant) runs with `-Xmx72g -Xms72g`.
  `mincontig` follows `-l`; `minseed` stays at QuickBin's own default 2500. Raise the ceiling
  with `--max-memory-gb 100` (or `[limits] max_memory_fraction = 1.0`) if a sample needs more:
  the grant then is 100 GB and the heap 90g.

SemiBin2, VAMB and COMEBin share `metalite-nn` (`metalite install-env nn`), which ships a
CUDA-capable pytorch. All three apply a 200 kb minimum bin size. Benchmark arms: `semibin2`,
`metabat2_semibin2`, `vamb`, `metabat2_vamb`, `comebin`, `metabat2_comebin`, and the `semibin2_gpu`
/ `vamb_gpu` / `comebin_gpu` GPU arms.

Other options:

- `--device {cpu,cuda,cuda:N,auto}` - where the learned binners train. Default cpu, because GPU and
  CPU runs of the same seeded network can give different MAGs. `auto` uses a GPU if that binner's
  torch sees one and falls back to the CPU otherwise. `--preset deep` defaults to cuda; an explicit
  `--device` overrides it. Peak VRAM is recorded: COMEBin 5.71 GiB (two skin samples, four gold assemblies), SemiBin2
  0.41-0.68 GiB on two CAMI2 skin samples and 2.75 GiB on a 36-sample water co-assembly, VAMB
  0.56 GiB, so an 8 GB card runs all three on that data.

  `cuda:N` pins the step to card N with `CUDA_VISIBLE_DEVICES`. Before each GPU step the card is
  checked with `nvidia-smi` and a line gives the card, its utilisation, its free memory and any
  process holding it. An index above the device count ends the run (the pin would hide every card,
  and the binner would fail at its first allocation or train on the CPU). A card in use (another
  process on it, or 25% utilisation or more) gives a warning and the step shares it. Bare `--device cuda` pins nothing: the binner's framework picks a card, usually
  cuda:0, and does not fall back to the CPU when every card is busy; the preflight lists which
  cards are free. With no `nvidia-smi`, or a driver that does not answer, the preflight says so and
  the step starts. `--device cpu` probes nothing, and `--dry-run` skips the check.
- `--gpu-strict` (also `--strict-gpu`) - refuse to start a learned binner on a card another
  process is using, instead of warning and sharing it. Use it for benchmark runs: a shared card
  inflates the step's wall time and its GPU trace includes the other job. Same as the global
  `metalite --gpu-strict` or `[limits] gpu_strict = true`.
- `--min-identity PERCENT` - minimum alignment identity for a read to count toward depth (default
  90). `jgi_summarize_bam_contig_depths` uses 97, which on CAMI2 GI discards half the mapped bases.
  `--min-identity 97` reproduces a jgi table (for comparison with MetaWrap1 or metaBAT2's published
  validation); `0` disables the filter. One set of alignments, metaBAT2 on each table:

  | floor | mean depth | bins | AMBER F1 | purity | HQ | clean HQ |
  |---|---|---|---|---|---|---|
  | none | 15.71 | 90 | 0.6607 | 0.8374 | 48 | 45 |
  | ≥90 (default) | 15.70 | 88 | 0.6624 | 0.8375 | 48 | 47 |
  | ≥95 | 13.46 | 86 | 0.6574 | 0.8264 | 43 | 40 |
  | ≥97 *(jgi's)* | 8.35 | 74 | 0.6371 | 0.8175 | 37 | 35 |
  | ≥99 | 1.48 | 21 | 0.2452 | 0.7904 | - | - |

  Measured on one dataset with one binner; see the upstream benchmark measurements.
- `--aligner {minimap2,bwa,bwa-mem2}` - default minimap2. On one CAMI2 GI sample, minimap2 and bwa
  gave bins of the same quality (AMBER F1 0.4519 against 0.4493) for 1.37 CPU-hours against 7.77.
  bwa-mem2 matches bwa's depths exactly at 1.5x its speed and needs 23.6 GB of RAM against 9.8.
  This was measured on CAMI2's gold assembly; aligners differ more on fragmented assemblies.
- `--depth <table>` - bin from an existing depth table, with no reads or alignment (metaBAT2 and
  MaxBin2 only; other binners are refused by name). The table is checked against the assembly: no
  overlap is an error, a partial overlap is reported both ways (contigs with no row are left
  unbinned; extra rows are expected from a multi-sample table).
- `--bams DIR` - bin from existing BAMs (kept by `binning --keep-bams`), so alignment and binning
  can run on different machines. BAMs are symlinked, never deleted, and their headers are checked against the assembly.
  With `--depth` as well, the table serves metaBAT2 and MaxBin2, the BAMs the rest, and nothing is
  aligned.
- `--keep-bams` - keep the per-sample BAMs, `.bai` indexes and the aligner's index. By default these
  are deleted from `work_files/` once every binner has its depth. **Budget for them by read volume,
  not by a flat figure per sample**: the BAM is roughly the size of the sample's compressed reads,
  and while it is being written the `samtools sort` temporaries beside it come to about as much
  again. On one deeply sequenced sample, 287 million read pairs against a 1.2 GB assembly, that was
  13 GB of BAM and 33 GB of temporaries, a 46 GB peak for one sample; on one ordinary real sample
  it is 0.6 GB of 1.0 GB. minimap2's `.mmi` for a 154 MB assembly is 479 MB. A larger `-m` gives
  the sort a larger buffer and so fewer, larger temporaries. The learned binners cannot read a
  depth table, so a run with SemiBin2, VAMB, COMEBin or CONCOCT needs the BAMs and this is its peak
  disk. Deleting them clears the `align_reads` checkpoint, so a later `--resume` that adds a binner
  realigns.

Depth table: `metalite.depth` implements `jgi_summarize_bam_contig_depths`'s algorithm (identity
filter, 75 bp trimmed off each contig end, intra-contig variance) over `samtools depth`, and agrees
with jgi to Pearson 0.9992 on means and 0.995 on variances across 210,632 CAMI2 GI contigs. MaxBin2
results from multi-sample runs before this table was used (including the `metabat2_maxbin2` and
`metabat2_maxbin2_concoct` benchmark arms) were binned on invalid values; on `cami2_gi` the fix raised
precision 0.6485 → 0.8016, ARI 0.7079 → 0.8747 and F1 0.4228 → 0.4598. See
the upstream benchmark measurements.

Contigs with no A, C, G, T or U are dropped (VAMB refuses them; CAMI2's gold GI assembly has 20,
28.9 Mbp).

None of the learned binners can be smoke-tested end to end on the `tiny` fixture: SemiBin2 finds no
4000 bp contig, VAMB's 160 bins are all under 200 kb, and COMEBin trains (about four minutes on 8 CPU
threads) then fails with *HMMsearch completed but found zero marker hits*.

### bin_refinement

Consolidates multiple bin sets into one refined set, written to `metawrap_<c>_<x>_bins` (named for
the `-c`/`-x` thresholds).

```bash
metalite bin_refinement -o BIN_REFINEMENT -t 32 -c 70 -x 10 -b INITIAL_BINNING
```

- `-b/--bin-sets DIR1,DIR2,...` - the bin sets, as folders of bins from the same assembly:
  comma-separated, or `-b` repeated once per folder. The order names them `binsA`, `binsB` and so
  on. Both built-in consolidators and `strict-refiner` take any number of sets, `--mw1-refinement` 2 to 6. A
  single set is not consolidated, and `-c`/`-x` are applied to it. A folder whose name contains a
  comma can be given with `-b` on its own. The output directory of `binning` (or one sample's
  directory under `batch`'s `INITIAL_BINNING`) is accepted too: its `<binner>_bins` folders are
  found automatically, so a chained run can pass `-b INITIAL_BINNING`.
- `-c`/`-x` - minimum completeness and maximum contamination (default 70 and 10). What they do
  depends on the consolidator, and they always name the output directory (`metawrap_<c>_<x>_bins`).
  Under the default, `refiner`, `-c` is not applied at all, so the delivered set holds bins below
  it; filter the stats table, or run `--consolidator strict-refiner`, if you need every delivered bin
  to meet `-c`. `-x` is honoured, as a ceiling on the chosen set, at the stricter of `-x` and the
  method's own 50%.
  Under `strict-refiner` they are the target it selects for, not a filter applied to its output: a run at
  `-c 90 -x 5` chooses different versions of the bins from a run at 70/10. For near-complete
  genomes, run with `-c 90 -x 5` instead of filtering a 70/10 run. This gave more clean VHQ MAGs
  (≥90%, ≤5%, passes GUNC) than the 70/10 run on all six benchmark datasets: 153 against 143 on a
  Hadza gut sample, 63 against 61 on a faecal-transplant series and 247 against 242 on CAMI2 oral
  (the upstream benchmark measurements). With `--consolidator strict-refiner`,
  receive them; they filter the consolidated set after it is re-scored.
- `--consolidator` - how the sets are combined:
    - `refiner` (default) builds the same candidate pool as `strict-refiner` and selects from it
      without a completeness gate, ranking on CheckM2 completeness minus a weighted CheckM2
      contamination term and admitting a candidate only while most of its sequence is still novel
      against the bins already kept. It emits more bins than `strict-refiner`, including bins below
      `-c`, and recovers more distinct genomes against the CAMI gold standards. The measurement,
      the three caveats that travel with it and its three flags are described above, and
      the tables are in the upstream benchmark measurements. `coverage`, `default` and
      `--coverage-consolidator` are older spellings of it, still accepted. Needs no `-a` and no
      extra env.
    - `strict-refiner` (the default in earlier releases) adds unions and differences of overlapping input bins to the
      Binning_refiner intersections. Two input bins are linked when they share contigs; for each
      group of bins all linked to each other (a clique) it builds their union and the difference of
      each bin and the others. Every candidate is scored with CheckM2, and candidates are picked from
      the highest score (completeness − W × contamination) down with no contig in two bins. A union
      or difference is kept only if it outscores the greedy packing of the original bins and
      intersections it would block. Unions can hold more of a genome than any one input bin. Needs
      no `-a` and no extra env. Candidates are scored as the bin sets `bins_candidates_intersection`,
      `bins_candidates_union` and `bins_candidates_difference`; the candidate pool is in
      `work_files/consolidation_pool.json`, and which candidate became each final bin in
      `work_files/consolidated_bins.tsv`. On the consolidator benchmark it recovered 267 clean HQ
      MAGs against 230 for MetaWrap1 and 260 for Binette on the Hadza sample, and 115 against
      99 and 104 on the faecal-transplant series. On CAMI2 it used 26.7-51.7 CPU-hours, less than
      MetaWrap1 (48.6-72.9) and 12-17x Binette (2.2-3.1), which scores candidates in process
      (the upstream benchmark measurements).
    - `strict-refiner` scores input bins once on single-copy genes and aggregates in one pass. Needs
      `-a/--assembly`, in `metalite-core`.
      `--strict-refiner-score` is its quality floor (default 0.5); `work_files/strict-refiner_bin_names.tsv` maps
      renumbered bins to DAS_Tool's names, which show the input set.

  All of them share the plots, layout and GUNC; the post-consolidation cut follows the method. The
  `consolidator` comparison prefers DAS_Tool,
  which is 7× cheaper, on a tie between `strict-refiner` and MetaWrap1's method; it now carries a
  `refiner` arm as well, which has not been run. See the upstream benchmark measurements.
- `--mw1-refinement` - MetaWrap1's method, the default in earlier releases. Binning_refiner hybridises
  every combination of the input sets, CheckM2 scores each of the 2^n-1 hybrid sets, and the sets
  are consolidated two at a time: for each bin, the best-scoring version among the bins sharing at
  least 80% of its length is kept. Every output bin is an input bin or an intersection of input
  bins. With `--skip-checkm` it returns the same bins as MetaWrap1's `bin_refinement`.
  `--skip-checkm`, `--skip-refinement`, `--skip-consolidation` and the `--refine-combinations`,
  `--keep-ambiguous` and `--remove-ambiguous` options belong to this method; given without
  `--consolidator`, they run it.
- `--contamination-weight W` - the weight in `--consolidator strict-refiner`'s selection score
  completeness − W × contamination (default 5). Higher values favour cleaner, less complete bins.
  It belongs to that method and is refused with every other, including the refiner, each of which
  ranks on its own terms.
- `--skip-gunc` - GUNC scores the final bins for chimerism and adds `gunc_css`/`gunc_pass` to their
  `.stats.tsv`; bins are annotated, never dropped. Skipping avoids its 6.7 GB database and 3.20
  CPU-hours on a 60-bin set (~32% on top of refinement). On the `metabat2_concoct` arm, 4 of 60 final
  bins were chimeric by GUNC but passed CheckM at `-c 70 -x 10`.
- `--score-everything` - bins outside 200 kb to 20 Mb are recorded as 0%
  complete / 100% contaminated without running CheckM (the 10,738 of 18,490 scored bins passing
  70/10 range from 0.99 to 6.66 Mb). This flag scores them anyway. Bins identical to one already scored (390 of
  1,230 in a three-binner run) reuse the cached score in `work_files`, also across `--resume`.
- `--no-score-cache` - score every bin again instead of reusing scores from earlier runs (see
  [Score cache](usage.md#score-cache)).
- `--checkm-jobs N` - how many bin sets are scored at once (default 0: as many as
  memory allows, at 24 GB per CheckM2 call or, with `--skip-checkm`, 16 GB per CheckM2 call on the
  reduced tree and 40 GB with `--full-tree`, and at most one per thread).
  Threads and memory are split evenly between the calls. pplacer's memory is per process, ~34 GB for
  the full tree, and it gains little past 8 threads, so sets run in parallel instead of giving one
  call more threads; pplacer is capped at 8 threads. Each bin is assigned to one set before scoring
  starts, so a shared bin is scored with the same group of bins as in a one-at-a-time run. With
  CheckM2 the scores are identical; with CheckM2 one can differ by a few hundredths of a point,
  because DIAMOND's hits for a protein depend on the rest of the query file. `--checkm-jobs 1`
  scores the sets one at a time. Timings are in the upstream benchmark measurements.
- `--skip-checkm` - score with CheckM2 instead of CheckM2, the default. CheckM2 needs less memory than
  CheckM2 on its full genome tree (pplacer holds about 34 GB per call), is faster, and is what all
  Metalite benchmarks used. CheckM2 needs `metalite install-db checkm`, which is checked at the
  start. It runs on CheckM2's reduced tree (`--reduced_tree`); `--full-tree` uses the full genome
  tree, which can choose a different marker set. `--checkm2` is accepted and changes nothing, and
  `--quick` (the reduced tree before it became the default) prints a note. A `--resume` must use the
  scorer and tree the run started with.
- `--checkm2-ttable {4,11}` - run CheckM2 under one translation table. By default CheckM2 calls genes
  under both and keeps the one with the higher coding density. Table 4 won for 8 of 6,778 bins in 45
  CheckM2 reports, so `--checkm2-ttable 11` halves gene calling and mis-calls the rare genome that
  uses table 4.

Every input set is first filtered to bins between 50 kb and 20 Mb, and the count and share removed at
each end are reported. This filter accounts for much of the recall lost in refinement. On `cami2_gi`
the upper limit removed 7 of CONCOCT's 99 bins holding 41% of its sequence, and 3 of metaBAT2's 78
holding 39%.

### reassemble_bins

Reassembles bins to improve N50/completion and reduce contamination. Three candidates per bin are
scored with CheckM2 (strict reassembly, permissive reassembly, original bin), and the summary reports
how many bins kept their original. `reassemble_bins` has no `--skip-checkm`. On one real 26-bin set, 4 bins (15%) scored better before
reassembly. In earlier releases the original was never scored, so a reassembly was always returned.

- `--max-coverage` (default 50, `0` to disable) - subsamples each bin's recruited reads to this
  depth, relative to the bin's assembled length, before SPAdes. SPAdes time grows with read count,
  and 50x is above the depth at which prokaryotic short-read assembly stops improving. Bins below the
  target are left as is. Reads are dropped in pairs with a fixed seed.
