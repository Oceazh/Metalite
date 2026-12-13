"""Tests for the fraction of an assembly that reached a bin.

Across 92,187 metagenomes about 10% of assembled bp reach a medium- or high-quality MAG, and the
unbinned remainder is not a random sample.

* The fraction is in base pairs, not contigs. Binners drop the many short contigs, so the two
  differ: on a CAMI2 refined bin set, 17.8% of contigs and 58.7% of base pairs.
* Without a quality-filtered set, the clean fraction is absent (None), not 0.0%.
"""

from __future__ import annotations

import pytest

from metalite import recovery


def _fasta(path, records):
    with open(path, "w") as fh:
        fh.writelines(">%s\n%s\n" % (name, seq) for name, seq in records)
    return str(path)


@pytest.fixture
def assembly(tmp_path):
    # One long contig and four short ones, so bp and contig fractions differ.
    return _fasta(
        tmp_path / "assembly.fa",
        [("long", "A" * 10_000)] + [("short%d" % i, "C" * 250) for i in range(4)],
    )


def test_the_fraction_is_of_base_pairs_not_contigs(assembly, tmp_path):
    """The long contig is 20% of the contigs and 90.9% of the sequence."""
    bins = tmp_path / "bins"
    bins.mkdir()
    _fasta(bins / "bin.1.fa", [("long", "A" * 10_000)])
    result = recovery.measure(assembly, str(bins))
    assert result.binned_contigs == 1
    assert result.assembly_contigs == 5
    assert result.binned_fraction == pytest.approx(10_000 / 11_000)
    assert result.binned_fraction > 0.9, "a contig count would have said 20%"
    # Lengths come from the assembly, not the bins; contigs not in the assembly are ignored; and a
    # contig in two bins is counted once.
    _fasta(bins / "bin.1.fa", [("long", "A" * 50), ("not_in_assembly", "T" * 99_999)])
    _fasta(bins / "bin.2.fa", [("long", "A" * 10_000)])
    result = recovery.measure(assembly, str(bins))
    assert result.assembly_bp == 11_000
    assert result.binned_bp == 10_000, "the assembly's length for 'long', not the bin's"
    assert result.binned_contigs == 1, "the foreign contig is not counted, nor 'long' twice"
    assert result.unbinned_bp == 1_000


# ── not measured versus zero ─────────────────────────────────────────────────────────────────


def test_the_clean_fraction_is_absent_when_no_clean_set_was_given(assembly, tmp_path):
    """The clean fraction is None without a clean set, and 0.0 with an empty one."""
    bins = tmp_path / "bins"
    bins.mkdir()
    _fasta(bins / "bin.1.fa", [("long", "A" * 10_000)])
    result = recovery.measure(assembly, str(bins))
    assert result.clean_bp is None
    assert result.clean_fraction is None
    assert "quality thresholds" not in result.describe()
    row = recovery.recovery_row(result)
    assert row["clean_binned_fraction_bp"] == ""

    # An empty clean set gives zero.
    clean = tmp_path / "clean"
    clean.mkdir()
    result = recovery.measure(assembly, str(bins), str(clean))
    assert result.clean_bp == 0
    assert result.clean_fraction == 0.0
    assert recovery.recovery_row(result)["clean_binned_fraction_bp"] == "0.0000"
