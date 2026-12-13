"""Regression tests for bugs found reviewing the initial Metalite import.

Each test covers behaviour that was previously wrong, grouped by bug, with the original symptom
noted. One test per bug or invariant.
"""

import os

from _banner import unbanner

from metalite.modules import _common, binning

# --- CONCOCT bin splitting must not truncate contig names at the first dot --------------


def test_concoct_split_keeps_dotted_contig_names(tmp_path):
    """metaSPAdes names contain a dot (cov_3.5); splitting on the first one merged bins."""
    assembly = tmp_path / "asm.fa"
    assembly.write_text(
        ">NODE_1_length_5000_cov_3.5\nAAAA\n"
        ">NODE_2_length_4000_cov_3.9\nCCCC\n"
        ">NODE_3_length_3000_cov_7.1\nGGGG\n"
    )
    clustering = tmp_path / "clust.csv"
    clustering.write_text(
        "contig_id,cluster_id\n" "NODE_1_length_5000_cov_3.5,0\n" "NODE_2_length_4000_cov_3.9,1\n"
    )
    out = tmp_path / "concoct_bins"
    binning._split_concoct_bins(str(clustering), str(assembly), str(out))

    assert (out / "bin_001.fasta").read_text() == ">NODE_1_length_5000_cov_3.5\nAAAA\n"
    assert (out / "bin_002.fasta").read_text() == ">NODE_2_length_4000_cov_3.9\nCCCC\n"
    # The contig absent from the clustering is unbinned, not dropped.
    assert ">NODE_3_length_3000_cov_7.1" in (out / "unbinned.fasta").read_text()


# --- install-db: config keys and archives off the internet ------------------------------


def test_install_db_untar_refuses_a_member_that_escapes_the_destination(tmp_path):
    """Downloaded archives with members that escape the target directory are rejected."""
    import io
    import tarfile

    from metalite.commands import install_db

    archive = tmp_path / "db.tar"
    # Built by hand: tarfile.add normalises an escaping name away before it reaches the archive.
    with tarfile.open(archive, "w") as tf:
        for name in ("../escaped.dmp", "/absolute.dmp", "names.dmp"):
            info = tarfile.TarInfo(name)
            info.size = 2
            tf.addfile(info, io.BytesIO(b"ok"))
    into = tmp_path / "db"
    install_db._untar(str(archive), str(into))
    assert os.path.isfile(into / "names.dmp")
    assert not os.path.exists(tmp_path / "escaped.dmp")
    assert not os.path.exists(into / "absolute.dmp")
    assert not os.path.exists(archive)  # unpacked archives are still removed

    # Writing the installed path back updates the existing key without destroying the user's file.
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        "# my notes\n[databases]\n# where the blast database lives\n"
        'BLASTDB = "/old/path"\nTAXDUMP = "/tax"\n'
    )
    install_db._set_config_keys(str(cfg), {"BLASTDB": "/new/path"})
    text = cfg.read_text()
    assert 'BLASTDB = "/new/path"' in text
    assert "/old/path" not in text
    assert 'TAXDUMP = "/tax"' in text  # other keys survive
    assert "# my notes" in text and "# where the blast database lives" in text


# --- metaBAT2 writes non-genome files into its output prefix -----------------------------


def test_metabat2_non_bin_outputs_are_moved_out_of_the_bin_set(tmp_path, monkeypatch):
    """lowDepth/tooShort/unbinned/summaries are not genomes; CheckM used to score them."""
    from metalite.modules import binning as binning_mod

    out = tmp_path / "out"
    bins_dir = out / "metabat2_bins"
    bins_dir.mkdir(parents=True)
    for name in (
        "bin.1.fa",
        "bin.2.fa",
        "bin.unbinned.fa",
        "bin.lowDepth.fa",
        "bin.tooShort.fa",
        "bin.BinInfo.txt",
        "bin.BinMembers.txt",
    ):
        (bins_dir / name).write_text(">c\nACGT\n")

    calls = []
    monkeypatch.setattr(binning_mod, "run", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(binning_mod, "dry_run", lambda: False)

    class Args:
        output = str(out)
        threads = 1
        min_len = 1000

    binning_mod._run_metabat2(
        Args(), None, str(tmp_path / "work"), str(tmp_path / "asm.fa"), "depth.txt"
    )

    remaining = sorted(os.listdir(bins_dir))
    # metaBAT2's own bin.1.fa/bin.2.fa are renumbered to the canonical naming once the
    # non-bins are out of the way, so a rejected-contigs file can never take a bin number.
    assert remaining == ["bin_001.fasta", "bin_002.fasta"], remaining
    moved = sorted(os.listdir(out / "metabat2_extra"))
    assert moved == [
        "bin.BinInfo.txt",
        "bin.BinMembers.txt",
        "bin.lowDepth.fa",
        "bin.tooShort.fa",
        "bin.unbinned.fa",
    ], moved
