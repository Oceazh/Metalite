# Metalite binning

Metalite bins one assembly, refines the bin sets it got, and reassembles the bins that look
promising. Three commands, one conda environment per step, and a record of every run.

- **Binning.** `binning` runs metaBAT2, MaxBin2, CONCOCT, SemiBin2, VAMB, COMEBin and QuickBin on
  one assembly, reading coverage from the reads, an existing depth table, or existing BAMs. Presets
  `default`, `deep` and `exhaustive` choose a set; naming a binner replaces the preset.
- **Refinement.** `bin_refinement` merges two or more bin sets into one: intersections, unions and
  differences over one row of contigs, each candidate scored with CheckM2 and the set selected on
  completeness minus a weighted contamination term. GUNC flags chimeric bins and every bin carries
  a MIMAG tier. `--consolidator strict-refiner` is the gated method MetaWrap1 used;
  `--mw1-refinement` reproduces MetaWrap1's Binning_refiner result exactly.
- **Reassembly.** `reassemble_bins` recruits each bin's reads, reassembles them with SPAdes, and
  keeps the better of the two versions per bin.

Every run records its configuration, commands, tool versions, database fingerprints, conda packages
and Metalite commit. `--resume` skips a step that finished, whose outputs are present and
non-empty, and whose inputs are unchanged.

Bins are named `bin_001.fasta` and statistics tables `*.stats.tsv`. The contents match MetaWrap1's.

- [Installation](installation.md)
- [Usage](usage.md)
- [Modules](modules.md)
  the read filter that Metalite's binning was tuned with.
