"""CheckM helpers shared by the binning and bin_refinement modules.

Runs CheckM (in its conda env) and summarizes its ``bin_stats_ext.tsv`` into the tab-
delimited ``.stats`` file the rest of Metalite consumes. Ports the old
``summarize_checkm.py`` logic, using ``ast.literal_eval`` instead of ``eval``.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import shutil
import threading
from typing import Dict, List, Optional, Tuple

from . import mimag as _mimag
from .cmdtemplate import fill_command
from .command import run
from .constants import BIN_EXTENSION, STATS_SUFFIX
from .utils import MAX_TMPDIR_LEN

STATS_HEADER = ["bin", "completeness", "contamination", "GC", "lineage", "N50", "size"]

#: Includes names re-exported from metalite.constants and metalite.utils.
__all__ = [
    "MAX_TMPDIR_LEN",
    "STATS_HEADER",
    "STATS_SUFFIX",
    "checkm2_database",
    "count_bins",
    "require_bins",
    "run_checkm",
    "run_checkm2",
    "stats_scorer",
    "summarize",
    "summarize_checkm2",
    "tag_mimag",
    "write_stats",
]


def summarize(bin_stats_ext_tsv: str, binner: Optional[str] = None) -> List[List[str]]:
    """Parse CheckM's bin_stats_ext.tsv into rows matching the Metalite .stats format.

    Value formatting mirrors the original tool (numeric fields truncated to 5 chars).
    """
    rows: List[List[str]] = []
    with open(bin_stats_ext_tsv) as fh:
        for line in fh:
            name, _, payload = line.partition("\t")
            d = ast.literal_eval(payload.strip())
            lineage = d["marker lineage"]
            if "__" in lineage:
                lineage = lineage.split("__")[1]
            row = [
                name,
                str(d["Completeness"])[:5],
                str(d["Contamination"])[:5],
                str(d["GC"])[:5],
                lineage,
                str(d["N50 (contigs)"]),
                str(d["Genome size"]),
            ]
            if binner is not None:
                row.append(binner)
            rows.append(row)
    return rows


def write_stats(rows: List[List[str]], out_path: str, binner: Optional[str] = None) -> None:
    """Write a .stats file: header, then rows sorted by completeness (descending)."""
    header = list(STATS_HEADER) + (["binner"] if binner is not None else [])
    rows_sorted = sorted(rows, key=lambda r: float(r[1]), reverse=True)
    with open(out_path, "w") as fh:
        fh.write("\t".join(header) + "\n")
        fh.writelines("\t".join(row) + "\n" for row in rows_sorted)


def stats_scorer(stats_path: str) -> Optional[str]:
    """``checkm2`` or ``checkm1``: which CheckM wrote the ``.stats.tsv`` at *stats_path*.

    CheckM2 rows carry ``checkm2`` in the lineage column (see :func:`summarize_checkm2`); CheckM1
    rows carry a lineage. None if the file is missing or has no scored row.
    """
    if not os.path.isfile(stats_path):
        return None
    with open(stats_path) as fh:
        fh.readline()
        for line in fh:
            cut = line.rstrip("\n").split("\t")
            if len(cut) > 4 and not cut[4].startswith("skipped:"):
                return "checkm2" if cut[4] == "checkm2" else "checkm1"
    return None


def tag_mimag(stats_path: str, evidence_dir: Optional[str] = None) -> List[_mimag.Assessment]:
    """Append MIMAG quality columns to a ``.stats.tsv`` written here. Returns one verdict per row.

    Wraps :func:`metalite.mimag.annotate_stats` so callers of this module need no second import.

    Not called from :func:`run_checkm2` or :func:`write_stats`: ``write_stats`` output is pinned by
    a golden test, and :func:`run_checkm_cached` feeds staged rows back into ``write_stats``, so
    appending there would break the test or make rows wider than the header. Like
    :func:`metalite.gunc.annotate_stats`, this is a pass over the finished file.

    *evidence_dir* is an ``annotate`` output directory to search for Bakta, Infernal and
    tRNAscan-SE output. If none is given or found, bins passing 90/5 are tagged
    ``high_quality_unverified_rrna``, because they were not searched for a 16S.
    """
    names: List[str] = []
    if os.path.isfile(stats_path):
        with open(stats_path) as fh:
            fh.readline()  # header; column 0 is the bin name by STATS_HEADER contract
            names = [line.split("\t")[0] for line in fh if line.strip()]
    evidence = _mimag.collect_evidence(evidence_dir, names) if evidence_dir else {}
    return _mimag.annotate_stats(stats_path, evidence)


def count_bins(bins_dir: str, extension: str = BIN_EXTENSION) -> int:
    """Number of bin fastas in *bins_dir*."""
    if not os.path.isdir(bins_dir):
        return 0
    return len([f for f in os.listdir(bins_dir) if f.endswith(extension)])


def require_bins(bins_dir: str, context: str = "") -> None:
    """Fail with an actionable message if *bins_dir* holds no bins.

    CheckM's own message for an empty directory points at the file extension (-x), while the usual
    cause is that no bin passed the -c/-x quality thresholds.
    """
    if count_bins(bins_dir) > 0:
        return
    message = ["No bins to analyse in %s." % bins_dir]
    if context:
        message.append(context)
    raise RuntimeError(" ".join(message))


#: CheckM1's memory guidance in GB: ~40 for the full genome tree, under 16 with ``--reduced_tree``
FULL_TREE_GB = 40
REDUCED_TREE_GB = 16


def summarize_checkm2(quality_report_tsv: str, binner: Optional[str] = None) -> List[List[str]]:
    """Parse CheckM2's ``quality_report.tsv`` into the same rows as :func:`summarize`.

    CheckM2 has no lineage-specific marker set, so the lineage column is set to ``checkm2`` to show
    which estimator produced the numbers.
    """
    rows: List[List[str]] = []
    with open(quality_report_tsv) as fh:
        header = fh.readline().rstrip("\n").split("\t")
        try:
            idx = {
                name: header.index(name)
                for name in (
                    "Name",
                    "Completeness",
                    "Contamination",
                    "Genome_Size",
                    "GC_Content",
                    "Contig_N50",
                )
            }
        except ValueError as exc:
            raise RuntimeError(
                "Unexpected CheckM2 quality_report.tsv columns in %s: %s"
                % (quality_report_tsv, header)
            ) from exc
        for line in fh:
            if not line.strip():
                continue
            cut = line.rstrip("\n").split("\t")
            rows.append(
                [
                    cut[idx["Name"]],
                    str(cut[idx["Completeness"]])[:5],
                    str(cut[idx["Contamination"]])[:5],
                    str(cut[idx["GC_Content"]])[:5],
                    "checkm2",
                    cut[idx["Contig_N50"]],
                    cut[idx["Genome_Size"]],
                ]
                + ([binner] if binner is not None else [])
            )
    return rows


def checkm2_database() -> str:
    """The configured ``CHECKM2DB``, or ``""`` if there is none.

    Resolved here for the four modules and the benchmark assessor that call CheckM2. Empty is not an
    error: CheckM2 also stores a path in its env, set by ``checkm2 database --download``, which a
    manually installed copy uses.
    """
    from .config import load_settings

    try:
        return load_settings(strict=False).db("CHECKM2DB")
    except Exception:  # noqa: BLE001 - an unreadable config is the config checker's business
        return ""


#: Command templates, filled with :func:`metalite.cmdtemplate.fill_command` so a path with a space
#: stays one argument. The two CheckM2 options are appended only when set.
CHECKM2_PREDICT = (
    "checkm2 predict --threads {threads} --input {bins} --output-directory {out} -x {ext} --force"
)
CHECKM2_DATABASE = "--database_path {db}"
CHECKM2_TTABLE = "--ttable {ttable}"


def run_checkm2(
    bins_dir: str,
    *,
    threads: int,
    env: Optional[str],
    binner: Optional[str] = None,
    log_path: Optional[str] = None,
    database: Optional[str] = None,
    ttable: Optional[int] = None,
) -> str:
    """Run CheckM2 on *bins_dir* and write ``<bins_dir>.stats``. Returns that path.

    Writes the same ``.stats`` format as every other scorer, so consolidation,
    choose_best_bin and the plots work unchanged. CheckM2 runs in its own env
    (``metalite-checkm2``).

    Its DIAMOND database is separate from CheckM1's. ``metalite install-db checkm2`` fetches it and
    writes ``CHECKM2DB``, which is passed explicitly so the run does not depend on env state.

    *ttable* (4 or 11) is passed to ``--ttable``; by default CheckM2 calls genes under both tables
    and keeps the one with the higher coding density.
    """
    checkm_out = bins_dir + ".checkm"
    db = database if database is not None else checkm2_database()
    cmd = fill_command(
        CHECKM2_PREDICT,
        threads=threads,
        bins=bins_dir,
        out=checkm_out,
        ext=BIN_EXTENSION.lstrip("."),
    )
    if db:
        cmd += " " + fill_command(CHECKM2_DATABASE, db=db)
    if ttable:
        cmd += " " + fill_command(CHECKM2_TTABLE, ttable=ttable)
    run(
        cmd,
        env=env,
        tool="checkm2",
        log_path=log_path,
        hint="CheckM2 needs its own DIAMOND database, separate from CheckM1's data. Install it "
        "with 'metalite install-db checkm2'. If it instead reports 'Cannot allocate memory' or a "
        "fork error, the node's memory or process limits are too tight: check `ulimit -v`, "
        "`ulimit -u`, the cgroup limit and free RAM. CheckM2 starts several multiprocessing "
        "managers before DIAMOND, so --lowmem alone does not avoid that step; run it on a node "
        "with more memory. An 'undefined symbol ... absl' ImportError means the environment mixed "
        "tensorflow and libabseil builds; rebuild it with 'metaline install-env checkm2 --force "
        "--from-lock'.",
    )

    stats_path = bins_dir + STATS_SUFFIX
    from .command import runner as _runner

    if _runner.dry_run:
        return stats_path
    report = os.path.join(checkm_out, "quality_report.tsv")
    if not os.path.isfile(report) or os.path.getsize(report) == 0:
        raise RuntimeError("CheckM2 did not produce %s" % report)
    write_stats(summarize_checkm2(report, binner=binner), stats_path, binner=binner)
    return stats_path


# --- Making consolidation cheaper -------------------------------------------------------------
#
# bin_refinement scores 2^n-1 hybrid bin sets, and CheckM is nearly all of the cost. Two measured
# redundancies are removed below without changing any reported number.

#: Size bounds outside which a bin cannot be a >=70% complete, <=10% contaminated genome, so it is
#: not sent to CheckM.
#:
#: Calibrated on the 17,616 benchmark bins with CheckM2 scores. The 4,002 that pass 70/10 range
#: from 0.99 Mb to 6.66 Mb; the bounds skip 1.4% of bins and none of the passing ones.
#:
#: CheckM's cost follows sequence length, not bin count: of 9,019 raw binner bins, 64 are above
#: 20 Mb and hold 11.8% of all sequence (metaBAT2's unbinned remainder reaches 159 Mb).
#:
#: Inside bin_refinement the filter has almost no effect, because
#: :func:`metalite.modules.bin_refinement.copy_bins` already limits bins to 50 kb - 20 Mb: of
#: 10,168 bins scored there, none is over the ceiling and 56 (0.02% of sequence) are under the
#: floor. The saving is in `score_bins`, which scores bin
#: sets as the binners wrote them. Both call sites apply it so neither depends on the other.
MAX_PLAUSIBLE_BIN_BP = 20_000_000
#: The largest known prokaryotic genomes are ~16 Mb, so the 20 Mb ceiling is loose.
MIN_PLAUSIBLE_BIN_BP = 200_000

# No N50 floor (an earlier version used 2 kb). In calibration, a floor low enough to keep every
# passing bin skips nothing the size bounds do not, and a higher one loses real genomes: the lowest
# N50 among passing bins is 2,025 bp, and a 2,500 bp floor loses 36 bins that pass 70/10. The 2 kb
# floor saved only 1.4 percentage points of sequence. Fragmentation reflects the assembly, not a
# mixed bin.


def bin_shape(path: str) -> Tuple[int, int, float]:
    """``(total_bp, n50, gc_fraction)`` for one bin, read once and reused.

    One pass over the file, cheap enough to run on every bin.
    """
    from .io.seqio import iter_fasta

    lengths: List[int] = []
    gc = at = 0
    for _header, seq in iter_fasta(path):
        lengths.append(len(seq))
        upper = seq.upper()
        gc += upper.count("G") + upper.count("C")
        at += upper.count("A") + upper.count("T")
    total = sum(lengths)
    half, running, n50 = total / 2.0, 0, 0
    for length in sorted(lengths, reverse=True):
        running += length
        n50 = length
        if running >= half:
            break
    return total, n50, (gc / (gc + at)) if (gc + at) else 0.0


def implausible_reason(total_bp: int, n50: int = 0) -> Optional[str]:
    """Why this bin cannot pass 70/10, or None if it might. See MAX_PLAUSIBLE_BIN_BP.

    ``n50`` is accepted for convenience (callers have it from bin_shape) and ignored, since no N50
    bound both saved work and kept every genome.
    """
    if total_bp > MAX_PLAUSIBLE_BIN_BP:
        return "%.1f Mb, larger than any prokaryotic genome" % (total_bp / 1e6)
    if total_bp < MIN_PLAUSIBLE_BIN_BP:
        return "%.0f kb, too small to be 70%% of a genome" % (total_bp / 1e3)
    return None


def bin_identity(path: str) -> str:
    """A content key for a bin, so the same set of contigs is scored only once.

    A hash of the sorted contig ids, each paired with a hash of its sequence. Sorting handles hybrid
    sets that list the same contigs in a different order. The sequence hash keeps apart bins from
    different sources that reuse contig names (``score`` over several pipelines' bins, where two
    single-contig genomes can both be called ``>1``).

    On a three-binner refinement, 840 of the 1,230 bins across the seven hybrid sets were distinct,
    so 32% of CheckM calls re-scored a bin already scored.
    """
    from .io.seqio import contig_id, iter_fasta

    ids = sorted(
        "%s:%s" % (contig_id(header), hashlib.sha1(seq.encode()).hexdigest())
        for header, seq in iter_fasta(path)
    )
    return hashlib.sha1("\n".join(ids).encode()).hexdigest()


class BinScoreCache:
    """Remembers what CheckM said about a bin, keyed by the bin's contigs (:func:`bin_identity`).

    Lives for one `bin_refinement` run, whose hybrid sets overlap heavily. Saved beside the output
    so ``--resume`` can reuse it. Guarded by a lock because bin sets can be scored in parallel.

    *shared* is the cache kept between runs (:class:`metalite.scorecache.SharedScoreCache`). A bin
    not found in this run's rows is looked up there by its sequences, and each newly scored bin is
    added to it when this cache is saved.
    """

    def __init__(self, path: Optional[str] = None, shared=None) -> None:
        self.path = path
        self.shared = shared
        self.rows: Dict[str, List[str]] = {}
        self.lock = threading.RLock()
        self.hits = self.misses = self.skipped = 0
        if path and os.path.isfile(path):
            try:
                with open(path) as fh:
                    self.rows = {k: list(v) for k, v in json.load(fh).items()}
            except (OSError, ValueError):
                # A truncated cache is discarded and the bins are re-scored.
                self.rows = {}

    def lookup(self, key: str, path: str, binner: Optional[str] = None) -> Optional[List[str]]:
        """The row for the bin at *path* (key *key*): from this run, else from the shared cache.

        A row found in the shared cache is added to this run's rows, named after *path*, with a
        *binner* column if one is given. Counts nothing in :attr:`hits`; callers do.
        """
        with self.lock:
            known = self.rows.get(key)
        if known is not None or self.shared is None:
            return known
        from .scorecache import content_identity

        values = self.shared.get(content_identity(path))
        if values is None:
            return None
        row = [os.path.splitext(os.path.basename(path))[0]] + values
        if binner is not None:
            row.append(binner)
        with self.lock:
            return self.rows.setdefault(key, row)

    def save(self) -> None:
        if self.shared is not None:
            self.shared.flush()
        if not self.path:
            return
        try:
            # The whole save holds the lock, so a save from an older snapshot cannot replace a
            # newer one. The temp file keeps a reader (the next --resume) from seeing a partial file.
            with self.lock:
                payload = json.dumps(dict(self.rows))
                tmp = "%s.%d.tmp" % (self.path, threading.get_ident())
                with open(tmp, "w") as fh:
                    fh.write(payload)
                os.replace(tmp, self.path)
        except OSError:
            pass  # the cache is an optimisation; failing to persist it must not fail the run

    def summary(self) -> str:
        with self.lock:
            return self._summary()

    def _summary(self) -> str:
        total = self.hits + self.misses + self.skipped
        if not total:
            return "no bins scored"
        text = (
            "%d bin(s): %d scored, %d reused from an identical bin, %d skipped as implausible"
            % (
                total,
                self.misses,
                self.hits,
                self.skipped,
            )
        )
        if self.shared is not None:
            text += " (shared score cache: %s)" % self.shared.summary()
        return text


#: Keywords :func:`run_checkm` forwards to :func:`run_checkm2`. Everything else a call site
#: passes is a CheckM1-era option (``mem_gb``, ``reduced_tree``, ``checkm2``, ...) that no longer
#: applies now that CheckM1 is out of the tree.
_CHECKM2_KWARGS = ("threads", "env", "binner", "log_path", "database", "ttable")


def run_checkm(bins_dir: str, **kwargs) -> str:
    """Score *bins_dir* with CheckM2 and write ``<bins_dir>.stats``.

    Kept as the scoring entry point for callers that used to choose a scorer. CheckM1 is no longer
    part of the tree, so its keywords from older call sites (``mem_gb``, ``reduced_tree``,
    ``checkm2``, ``reduced``, ``full_tree``, ``pplacer``) are dropped instead of being forwarded.
    ``checkm2_env`` is the environment CheckM2 runs in (``metalite-checkm2``); it takes precedence
    over ``env``, which call sites still pass as the module's own (core) environment.
    """
    checkm2_env = kwargs.pop("checkm2_env", None)
    forwarded = {key: kwargs[key] for key in _CHECKM2_KWARGS if key in kwargs}
    if checkm2_env:
        forwarded["env"] = checkm2_env
    return run_checkm2(bins_dir, **forwarded)


def run_checkm_cached(
    bins_dir: str,
    *,
    cache: Optional[BinScoreCache] = None,
    prefilter: bool = True,
    say=None,
    **kwargs,
) -> str:
    """the scoring entry point, without re-scoring bins already scored or scoring hopeless ones.

    Writes the same ``<bins_dir>.stats`` as a plain scoring run. Differences in what is scored:

    * a bin whose contigs match one already scored in this run reuses that score (`bin_identity`);
    * with ``cache.shared`` set, a bin whose sequences match one scored by an earlier run with the
      same scorer configuration reuses that score (see :mod:`metalite.scorecache`);
    * a bin that cannot pass 70/10 on size is not scored (`implausible_reason`) and is recorded as
      failing so nothing downstream selects it;
    * the remaining bins are staged as symlinks in a directory and passed to CheckM.

    Scores the whole directory when no FASTA bins are found or when no bin is reused or skipped.
    """
    from .io.seqio import fasta_files

    log = say or (lambda _msg: None)
    cache = cache if cache is not None else BinScoreCache()
    binner = kwargs.get("binner")
    stats_path = bins_dir + STATS_SUFFIX

    bins = fasta_files(bins_dir)
    if not bins:
        return run_checkm(bins_dir, **kwargs)

    reused: List[List[str]] = []
    skipped: List[List[str]] = []
    todo: List[str] = []
    for path in bins:
        name = os.path.splitext(os.path.basename(path))[0]
        total_bp, n50, gc = bin_shape(path)
        reason = implausible_reason(total_bp, n50) if prefilter else None
        if reason:
            with cache.lock:
                cache.skipped += 1
            # Recorded as 0/100 instead of omitted, so downstream code sees every bin and this one
            # cannot win a per-bin comparison.
            skipped.append(
                [name, "0.0", "100.0", "%.2f" % gc, "skipped:%s" % reason, str(n50), str(total_bp)]
            )
            continue
        key = bin_identity(path)
        known = cache.lookup(key, path, binner)
        if known is not None:
            with cache.lock:
                cache.hits += 1
            reused.append([name] + list(known[1:]))
            continue
        todo.append(path)

    if not todo:
        log("%s: nothing to score - %s" % (os.path.basename(bins_dir), cache.summary()))
        write_stats(reused + skipped, stats_path, binner=binner)
        return stats_path

    if not reused and not skipped:
        # Nothing reused or skipped, so no staging directory is needed.
        path = run_checkm(bins_dir, **kwargs)
        _remember(cache, bins, path)
        with cache.lock:
            cache.misses += len(todo)
        cache.save()
        return path

    with cache.lock:
        cache.misses += len(todo)
    log("%s: %s" % (os.path.basename(bins_dir), cache.summary()))

    fresh = _score_staged(bins_dir + ".to_score", todo, cache, kwargs)
    cache.save()

    write_stats(fresh + reused + skipped, stats_path, binner=binner)
    return stats_path


def plan_scoring(
    bin_dirs: List[str], cache: BinScoreCache, prefilter: bool = True
) -> Dict[str, List[str]]:
    """Which bins each bin set has to score, decided in set order before any scoring starts.

    A bin shared by several sets is scored by the first set that has it, as in a sequential run.
    Deciding this up front keeps the groups each CheckM call sees the same when sets are scored in
    parallel. This matters for CheckM2, whose DIAMOND hits for a protein depend on the rest of the
    query file. Bins already in the cache, and bins the size filter rules out, are left out.
    """
    from .io.seqio import fasta_files

    with cache.lock:
        claimed = set(cache.rows)
    plan: Dict[str, List[str]] = {}
    for directory in bin_dirs:
        todo: List[str] = []
        for path in fasta_files(directory):
            total_bp, n50, _gc = bin_shape(path)
            if prefilter and implausible_reason(total_bp, n50):
                continue
            key = bin_identity(path)
            if key in claimed:
                continue
            claimed.add(key)
            if cache.shared is not None and cache.lookup(key, path) is not None:
                continue  # scored by an earlier run
            todo.append(path)
        plan[directory] = todo
    return plan


def score_bins(label: str, bins: List[str], cache: BinScoreCache, **kwargs) -> None:
    """Score *bins* with one CheckM call and store their rows in *cache*.

    Writes no ``.stats``; each bin set's file is written from the cache once all sets are scored.
    *label* is the bin set directory, and the bins are staged beside it.
    """
    if not bins:
        return
    _score_staged(label.rstrip("/") + ".to_score", bins, cache, kwargs)
    with cache.lock:
        cache.misses += len(bins)
    cache.save()


def _score_staged(staged: str, bins: List[str], cache: BinScoreCache, kwargs) -> List[List[str]]:
    """Score *bins* as one CheckM call over a directory of symlinks, and return their rows."""
    shutil.rmtree(staged, ignore_errors=True)
    os.makedirs(staged, exist_ok=True)
    for path in bins:
        link = os.path.join(staged, os.path.basename(path))
        try:
            os.symlink(os.path.abspath(path), link)
        except OSError:
            shutil.copy2(path, link)
    stats = run_checkm(staged, **kwargs)
    rows: List[List[str]] = []
    if os.path.isfile(stats):
        with open(stats) as fh:
            fh.readline()  # header; the columns are STATS_HEADER by contract
            for line in fh:
                if line.strip():
                    rows.append(line.rstrip("\n").split("\t"))
    _remember(cache, bins, stats)
    shutil.rmtree(staged, ignore_errors=True)
    shutil.rmtree(staged + ".checkm", ignore_errors=True)
    return rows


def _remember(cache: BinScoreCache, bins: List[str], stats_path: str) -> None:
    """Store each scored bin's row under its content key, for the next set that contains it."""
    if not os.path.isfile(stats_path):
        return
    by_name: Dict[str, List[str]] = {}
    with open(stats_path) as fh:
        fh.readline()
        for line in fh:
            if line.strip():
                row = line.rstrip("\n").split("\t")
                by_name[row[0]] = row
    share = cache.shared is not None
    for path in bins:
        name = os.path.splitext(os.path.basename(path))[0]
        found = by_name.get(name)
        if found is not None:
            with cache.lock:
                cache.rows[bin_identity(path)] = found
            if share and len(found) >= 7:
                from .scorecache import content_identity

                cache.shared.put(content_identity(path), found[1:7])
