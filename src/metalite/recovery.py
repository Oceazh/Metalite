"""Binned fraction of an assembly, community share of the bins, and the caveats printed with them.

This module computes the share of assembled sequence that is in a bin and attaches two caveats:

* Across 92,187 metagenomes in SPIRE, only about 10% of assembled base pairs reach a medium- or
  high-quality MAG, and the unbinned remainder is not a random sample: it holds an estimated 145
  predicted undescribed phyla.
* Treichel et al. 2026 found that 54.5-81.8% of high-quality MAGs represent a single strain, with
  a mean of 2.3 reference genomes per MAG. CheckM2 does not measure this; GUNC detects part of it
  at the taxonomic level and runs by default.

The binned fraction is measured in base pairs. A bin set can hold 2% of the contigs and 60% of the
sequence, because binners discard short contigs, which are numerous.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Dict, Optional, Sequence, Set, Tuple

from .io.seqio import contig_id, iter_fasta

#: Printed with every binned-fraction figure.
UNBINNED_CAVEAT = (
    "the unbinned fraction is not a random sample of the assembly: binners discard contigs they "
    "cannot place, mostly short, low-coverage and novel ones. Across 92,187 metagenomes "
    "(SPIRE) ~10% of assembled bp are in a medium- or high-quality MAG"
)

#: Printed with every quality-tier count.
CHIMERISM_CAVEAT = (
    "a 70/10 or 90/5 score means a bin has the markers of one genome, which does not show it is "
    "one genome. Of MAGs called high-quality, 54.5-81.8% represent a single strain (mean 2.3 "
    "reference genomes per MAG; Treichel et al. 2026). GUNC, which runs by default, detects the "
    "taxonomically incoherent ones"
)


@dataclass(frozen=True)
class Recovery:
    """What share of an assembly a bin set accounts for."""

    assembly_contigs: int
    assembly_bp: int
    binned_contigs: int
    binned_bp: int
    #: Contigs and bp in bins that pass the quality thresholds. None when no clean set was given,
    #: so that "not measured" is not reported as 0.0%.
    clean_contigs: Optional[int] = None
    clean_bp: Optional[int] = None

    @property
    def binned_fraction(self) -> float:
        return self.binned_bp / float(self.assembly_bp) if self.assembly_bp else 0.0

    @property
    def clean_fraction(self) -> Optional[float]:
        if self.clean_bp is None or not self.assembly_bp:
            return None
        return self.clean_bp / float(self.assembly_bp)

    @property
    def unbinned_bp(self) -> int:
        return max(self.assembly_bp - self.binned_bp, 0)

    def describe(self) -> str:
        """One line for the end of a run."""
        clean = self.clean_fraction
        quality = (
            ""
            if clean is None
            else " (%.1f%% in a bin that passes the quality thresholds)" % (100 * clean)
        )
        return "%.1f%% of assembled bp are in a bin%s; %s bp unbinned" % (
            100 * self.binned_fraction,
            quality,
            f"{self.unbinned_bp:,}",
        )


def contig_lengths(path: str) -> Dict[str, int]:
    """contig -> length, for one fasta."""
    return {contig_id(header): len(seq) for header, seq in iter_fasta(path)}


def binned_contigs(
    bins_dir: str, extensions: Sequence[str] = (".fa", ".fasta", ".fna")
) -> Set[str]:
    """Every contig name appearing in any bin in *bins_dir*.

    Returned as a set because a contig can appear in more than one bin, for example in overlapping
    bin sets from different binners.
    """
    found: Set[str] = set()
    if not os.path.isdir(bins_dir):
        return found
    for name in sorted(os.listdir(bins_dir)):
        if not name.endswith(tuple(extensions)):
            continue
        for header, _seq in iter_fasta(os.path.join(bins_dir, name)):
            found.add(contig_id(header))
    return found


def measure(
    assembly: str,
    bins_dir: str,
    clean_bins_dir: Optional[str] = None,
) -> Recovery:
    """How much of *assembly* is in *bins_dir*, and in *clean_bins_dir* if given.

    Lengths come from the assembly, so trimmed or renamed contigs in a bin do not change the totals.
    Bin contigs that are not in the assembly are ignored.
    """
    lengths = contig_lengths(assembly)
    binned = binned_contigs(bins_dir) & set(lengths)
    clean: Set[str] = (binned_contigs(clean_bins_dir) & set(lengths)) if clean_bins_dir else set()
    return Recovery(
        assembly_contigs=len(lengths),
        assembly_bp=sum(lengths.values()),
        binned_contigs=len(binned),
        binned_bp=sum(lengths[name] for name in binned),
        clean_contigs=len(clean) if clean_bins_dir else None,
        clean_bp=sum(lengths[name] for name in clean) if clean_bins_dir else None,
    )


#: Columns of the recovery table.
RECOVERY_COLUMNS: Tuple[str, ...] = (
    "assembly_contigs",
    "assembly_bp",
    "binned_contigs",
    "binned_bp",
    "binned_fraction_bp",
    "clean_binned_contigs",
    "clean_binned_bp",
    "clean_binned_fraction_bp",
    "unbinned_bp",
    "caveat",
)


def recovery_row(recovery: Recovery) -> Dict[str, object]:
    return {
        "assembly_contigs": recovery.assembly_contigs,
        "assembly_bp": recovery.assembly_bp,
        "binned_contigs": recovery.binned_contigs,
        "binned_bp": recovery.binned_bp,
        "binned_fraction_bp": "%.4f" % recovery.binned_fraction,
        "clean_binned_contigs": "" if recovery.clean_contigs is None else recovery.clean_contigs,
        "clean_binned_bp": "" if recovery.clean_bp is None else recovery.clean_bp,
        "clean_binned_fraction_bp": (
            "" if recovery.clean_fraction is None else "%.4f" % recovery.clean_fraction
        ),
        "unbinned_bp": recovery.unbinned_bp,
        "caveat": UNBINNED_CAVEAT,
    }
