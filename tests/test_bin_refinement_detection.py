"""`bin_refinement -b` accepts a `binning` output directory and finds the bin sets in it.

`binning` writes `<output>/<binner>_bins`, and `batch` writes the same layout under
`<study>/INITIAL_BINNING/<sample>/`, so a chained run can pass the previous step's output
directory instead of listing every bin set by hand.
"""

from __future__ import annotations

import os

import pytest

from metalite.modules import bin_refinement


def _bin_set(parent, name: str) -> str:
    folder = os.path.join(str(parent), name + "_bins")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "bin_001.fasta"), "w") as fh:
        fh.write(">contig_1\nACGTACGTACGT\n")
    return folder


def _args(*values: str):
    args = bin_refinement._parse_args(
        ["-o", "out"] + [a for value in values for a in ("-b", value)]
    )
    return args


def test_a_binning_output_directory_is_expanded(tmp_path):
    _bin_set(tmp_path, "metabat2")
    _bin_set(tmp_path, "semibin2")
    sets = bin_refinement.collect_bin_sets(_args(str(tmp_path)))
    assert [os.path.basename(s) for s in sets] == ["metabat2_bins", "semibin2_bins"]


def test_expansion_follows_the_binner_registry_order(tmp_path):
    from metalite.modules import binning

    for name in reversed(binning.BINNERS):
        _bin_set(tmp_path, name)
    sets = bin_refinement.collect_bin_sets(_args(str(tmp_path)))
    assert [os.path.basename(s) for s in sets] == [name + "_bins" for name in binning.BINNERS]


def test_a_bin_set_folder_is_taken_as_it_is(tmp_path):
    one = _bin_set(tmp_path, "metabat2")
    assert bin_refinement.collect_bin_sets(_args(one)) == [one]


def test_an_explicit_set_and_a_parent_mix(tmp_path):
    _bin_set(tmp_path, "metabat2")
    _bin_set(tmp_path, "semibin2")
    custom = tmp_path / "custom"
    custom.mkdir()
    (custom / "x.fasta").write_text(">c\nACGT\n")
    sets = bin_refinement.collect_bin_sets(_args(str(tmp_path), str(custom)))
    assert [os.path.basename(s) for s in sets] == ["metabat2_bins", "semibin2_bins", "custom"]


def test_split_directories_are_not_mistaken_for_bin_sets(tmp_path):
    for name in ("metabat2_bins_split", "semibin2_split_bins", "work_files"):
        os.makedirs(tmp_path / name)
    with pytest.raises(SystemExit):
        bin_refinement.collect_bin_sets(_args(str(tmp_path)))


def test_a_folder_with_neither_bins_nor_bin_sets_is_refused(tmp_path):
    # A binning output directory that holds no bin sets (leftovers only) is a mistake worth naming.
    empty = tmp_path / "empty"
    (empty / "work_files").mkdir(parents=True)
    with pytest.raises(SystemExit):
        bin_refinement.collect_bin_sets(_args(str(empty)))


def test_an_explicitly_empty_bin_set_is_kept(tmp_path):
    # An empty folder is an empty bin set, which refinement warns about and carries on with; it
    # must not be mistaken for a binning output directory.
    empty = tmp_path / "empty-set"
    empty.mkdir()
    assert bin_refinement.collect_bin_sets(_args(str(empty))) == [str(empty)]


def test_a_dry_run_accepts_an_output_directory_that_does_not_exist_yet(tmp_path, monkeypatch):
    monkeypatch.setattr(bin_refinement, "dry_run", lambda: True)
    target = tmp_path / "not-built-yet"
    assert bin_refinement.collect_bin_sets(_args(str(target))) == [str(target)]


def test_a_parent_given_with_one_of_its_sets_is_still_refused_as_duplicate(tmp_path):
    one = _bin_set(tmp_path, "metabat2")
    with pytest.raises(SystemExit):
        bin_refinement.collect_bin_sets(_args(str(tmp_path), one))
