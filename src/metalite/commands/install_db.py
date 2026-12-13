"""`metalite install-db [name ...] [--all]`: download and configure Metalite's databases.

For each database this downloads, unpacks and indexes it, writes its key into ``metalite.toml``,
runs any tool-side setup (such as CheckM2's ``database --download``) and verifies it. Steps that
already look complete are skipped, so re-running is safe.

    metalite install-db --list            # what is available, how big, who needs it
    metalite install-db checkm2 gunc      # just these two
    metalite install-db --all             # everything (large: see --list for sizes)
    metalite install-db --for viruses     # what one module needs

``--all`` takes many hours and several hundred GB. ``--small`` installs a capped variant where one
exists, for smoke tests.

An interrupted run can be restarted: each config key is written as its database finishes, and
installers skip databases that are already complete. ``--list`` shows the download size and the
on-disk size of each database.
"""

from __future__ import annotations

import collections
import concurrent.futures
import contextlib
import glob
import gzip
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time
from typing import Callable, Deque, Dict, Iterator, List, NamedTuple, Optional, Sequence, Set, Tuple

from .. import downloads as _downloads
from .. import interrupt as _interrupt
from ..cliformat import make_parser
from ..config import OPTIONAL_ENVS, env_prefix, find_config

# Databases are independent and mostly network-bound, so several are fetched at once. The default
# is modest so a slow link is not saturated.
DEFAULT_PARALLEL_DBS = 3
# Serialises the progress prints from concurrent installers so lines do not interleave.
_PRINT_LOCK = threading.Lock()

# Lines of a failed installer's output shown under its FAILED line, and lines kept to show them.
# Child output is captured per database so concurrent installers (`-t N`) do not interleave and a
# failure can be explained. A bounded buffer is used because curl's progress meter writes for as
# long as the download runs.
FAILURE_TAIL_LINES = 15
_CAPTURE_LINES = 400
#: Ring buffer for the child output of the installer on this thread, or None outside an
#: installer. Thread-local so concurrent installers keep their output separate.
_CAPTURED = threading.local()


def _say(*lines: str) -> None:
    with _PRINT_LOCK:
        for line in lines:
            print(line)
        sys.stdout.flush()


class Database(NamedTuple):
    key: Optional[str]  # metalite.toml [databases] key, None if the tool stores its own path
    used_by: str
    #: Download size, and size on disk after unpacking and indexing; these often differ (gunc
    #: downloads 6.7 GB and uses about 13 GB). ``on_disk`` is marked ``~`` when it is an estimate.
    download: str
    on_disk: str
    small_size: Optional[str]
    describe: str
    #: Path under the install directory to write into the config instead of the directory itself:
    #: a file the tool takes (GUNC's ``--db_file`` .dmnd) or a subdirectory the downloader creates
    #: (GTDB-Tk's ``release*/``).
    key_file: Optional[str] = None
    #: ``key_file`` for a ``--small`` install, when it differs.
    #: writes ``db-light/`` and ``--type full`` writes ``db/``.
    small_key_file: Optional[str] = None
    #: Like ``key_file``, for a path whose name is only known after download. GTDB-Tk's
    #: metapackage directory includes its version (``S6.5.0.GTDB_r232.metapackage_...``); the
    #: versioned path is configured so the reference version stays visible.
    key_glob: Optional[str] = None
    #: The archive is deleted only after it is unpacked, so the install briefly needs the download
    #: and the unpacked data on disk together.
    archive_removed: bool = False

    @property
    def size(self) -> str:
        """The download size. Kept for ``quickstart._print_database_guidance``, which reads it."""
        return self.download


# Sizes are measurements where available; otherwise the download size is reused for on-disk.
# Sources: gunc's ~13 GB is a reported on-disk measurement and checkm2's ~3 GB comes
# from its release notes. Tool-managed databases use their own figures
# from the README table.
DATABASES: Dict[str, Database] = {
    "checkm2": Database(
        key="CHECKM2DB",
        used_by="bin_refinement, reassemble_bins, binning --run-checkm (the default scorer)",
        download="1.7 GB",
        on_disk="~3 GB",
        small_size=None,
        describe="CheckM2's DIAMOND reference (uniref100.KO)",
        key_file=os.path.join("CheckM2_database", "uniref100.KO.1.dmnd"),
    ),
    "gunc": Database(
        key="GUNC_DB",
        used_by="bin_refinement (unless --skip-gunc)",
        download="6.7 GB",
        on_disk="~13 GB",
        small_size=None,
        describe="GUNC proGenomes 2.1 reference (diamond .dmnd, about twice the download size "
        "once gunzipped; GUNC runs by default)",
        key_file="gunc_db_progenomes2.1.dmnd",
        archive_removed=True,
    ),
}

#: Unit factors to GB, for parsing the registry's human-readable size strings into totals.
_SIZE_UNITS: Dict[str, float] = {"MB": 1.0 / 1024, "GB": 1.0, "TB": 1024.0}


def _gigabytes(size: str) -> float:
    """Parse one of this registry's size strings ("399 MB", "~110 GB") into GB.

    A leading `~` is ignored, so estimates are included in totals.
    """
    number, _, unit = size.replace("~", "").strip().partition(" ")
    return float(number) * _SIZE_UNITS[unit.strip()]


def _total(sizes: List[str]) -> str:
    """Sum size strings for the totals row, always marked `~` because the inputs are mixed."""
    return "~%d GB" % round(sum(_gigabytes(size) for size in sizes))


def _print_list() -> None:
    """Print the database table with download, on-disk and ``--small`` sizes, and totals."""
    print("\nMetalite databases\n")
    print("  %-10s %-11s %-11s %-11s %s" % ("name", "download", "on disk", "--small", "used by"))
    print("  " + "-" * 84)
    for name, db in DATABASES.items():
        print(
            "  %-10s %-11s %-11s %-11s %s"
            % (name, db.download, db.on_disk, db.small_size or db.download, db.used_by)
        )
    print("  " + "-" * 84)
    print(
        (
            "  %-10s %-11s %-11s %-11s"
            % (
                "total",
                _total([db.download for db in DATABASES.values()]),
                _total([db.on_disk for db in DATABASES.values()]),
                _total([db.small_size or db.download for db in DATABASES.values()]),
            )
        ).rstrip()
    )
    print()
    for name, db in DATABASES.items():
        print("  %-10s %s" % (name, db.describe))
    print(
        "\n  `download` is the size fetched over the network; `on disk` is the size after "
        "unpacking\n  and indexing. An on-disk figure marked `~` is an estimate; where none was "
        "measured, the\n  download size is used, so the on-disk total is a lower bound. "
        "`--small` is the download\n  size with that flag; for a database with no smaller "
        "variant it is the full download."
    )
    print("\n  Install into a directory of your choice with --dir (default ~/metalite_dbs).")
    print("  Each database's path is written to your config file as it finishes.\n")


# --- shared helpers ---------------------------------------------------------------------

#: Process group of each child started by :func:`_run` that is still running. An interrupt kills
#: the whole group, since the curl writing the file may be several processes below the child.
_DOWNLOAD_GROUPS: Set[int] = set()
_GROUPS_LOCK = threading.Lock()


@contextlib.contextmanager
def _tracked(child: subprocess.Popen) -> Iterator[None]:
    """Remember *child*'s process group for as long as it runs.

    The child is started with ``start_new_session``, so ``child.pid`` is its group id. The new
    session keeps a terminal Ctrl-C from reaching curl directly; tracking the group lets
    :func:`_terminate_downloads` kill it instead, so no download is orphaned.
    """
    with _GROUPS_LOCK:
        _DOWNLOAD_GROUPS.add(child.pid)
    try:
        yield
    finally:
        with _GROUPS_LOCK:
            _DOWNLOAD_GROUPS.discard(child.pid)


def _terminate_downloads() -> None:
    """SIGTERM every download process group still running, and forget it.

    Prevents a curl from outliving an interrupted `install-db`. Two curls writing the same `.part`
    corrupt it, which later shows up as a `tar` or `gzip` failure. Groups that already exited are
    ignored.
    """
    with _GROUPS_LOCK:
        groups = sorted(_DOWNLOAD_GROUPS)
        _DOWNLOAD_GROUPS.clear()
    for pgid in groups:
        try:
            os.killpg(pgid, signal.SIGTERM)
        except OSError:
            continue


def _run(cmd: List[str], **kw) -> int:
    """Run *cmd*, capturing its output into this thread's buffer when there is one.

    Outside an installer the child writes to this process's stdout. Inside one, stderr is merged
    into stdout and captured so a failure can be quoted.

    Every child runs in its own session (see :func:`_tracked`) and is started with Popen so its pid
    is available for cleanup.
    """
    print("  $ %s" % " ".join(cmd))
    sink: Optional[Deque[str]] = getattr(_CAPTURED, "lines", None)
    if sink is None:
        child = subprocess.Popen(cmd, start_new_session=True, **kw)
        with _tracked(child):
            return child.wait()
    sink.append("$ %s" % " ".join(cmd))
    child = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        start_new_session=True,
        **kw,
    )
    with _tracked(child):
        if child.stdout is not None:
            for line in child.stdout:
                sink.append(line.rstrip("\n"))
        return child.wait()


def _install_capturing(name: str, target: str, small: bool, jobs: int) -> Tuple[bool, List[str]]:
    """Run one installer with its child output captured, and hand back whatever it said.

    An exception's text is appended to the captured lines as well as printed. Only `Exception` is
    caught, so Ctrl-C stops the whole run.
    """
    sink: Deque[str] = collections.deque(maxlen=_CAPTURE_LINES)
    _CAPTURED.lines = sink
    try:
        ok = INSTALLERS[name](target, small, jobs)
    except Exception as exc:  # noqa: BLE001 - one bad database must not stop the others
        sink.append("%s: %s" % (type(exc).__name__, exc))
        _say("  ERROR installing %s: %s" % (name, exc))
        ok = False
    finally:
        _CAPTURED.lines = None
    return ok, list(sink)


def _failure_tail(output: List[str]) -> List[str]:
    """The last few captured lines, indented under the FAILED line they explain."""
    tail = output[-FAILURE_TAIL_LINES:]
    if not tail:
        return ["    (the installer produced no output)"]
    return ["    %s" % line for line in tail]


#: Seconds a `.part` must be unmodified before it is resumed.
#:
#: `curl -C -` appends from the current end of the file, so two curls resuming the same `.part`
#: interleave and corrupt it, which later shows up as a `tar`/`gzip` failure. A live curl's quiet
#: gaps are much shorter than this (`--retry 3` backs off 1s, 2s, 4s). Refusing a dead `.part`
#: only costs a message naming the file to delete.
LIVE_PART_SECONDS = 120


def _another_writer(part: str) -> bool:
    """Does *part* look like a file another `install-db` is still writing? Prints the reason.

    Uses the file's mtime instead of a lock file, because the writer may be an orphaned curl
    that holds no lock.
    """
    try:
        idle = time.time() - os.path.getmtime(part)
    except OSError:
        return False
    if idle >= LIVE_PART_SECONDS:
        return False
    print(
        "  another install-db appears to be downloading this database "
        "(.part modified %.0fs ago); wait for it or delete %s" % (max(idle, 0.0), part)
    )
    return True


#: Exit codes of the two downloaders, in words, for the failure message.
ARIA2C_EXIT_CODES: Dict[int, str] = {
    1: "unknown error",
    2: "timed out",
    3: "file not found on the server",
    5: "download too slow",
    6: "network problem",
    9: "not enough disk space",
    19: "could not resolve the host name",
    22: "unexpected HTTP response",
    24: "HTTP authorization failed",
    29: "server overloaded or down for maintenance",
}
CURL_EXIT_CODES: Dict[int, str] = {
    6: "could not resolve the host name",
    7: "could not connect to the server",
    18: "transfer ended early",
    22: "the server returned an HTTP error",
    28: "timed out",
    35: "TLS handshake failed",
    52: "the server sent no reply",
    56: "connection broken while receiving",
}
#: The exit codes that mean the server could not be reached. A source that is down is usually
#: down for minutes or hours, so these are retried after the longer waits below.
UNREACHABLE = {"aria2c": {2, 6, 19, 29}, "curl": {6, 7, 28, 35, 52, 56}}
#: Seconds to wait before each retry of a download whose server could not be reached.
UNREACHABLE_DELAYS: Tuple[float, ...] = (15.0, 60.0, 240.0)


def _exit_code(problem: str) -> Tuple[str, Optional[int]]:
    """The downloader and exit code named in a ``downloads.download`` failure, if there is one."""
    found = re.search(r"\b(aria2c|curl) exited (-?\d+)", problem)
    return (found.group(1), int(found.group(2))) if found else ("", None)


def _explain(problem: str) -> str:
    """*problem* with the downloader's exit code put into words, where it is known."""
    program, code = _exit_code(problem)
    meaning = {"aria2c": ARIA2C_EXIT_CODES, "curl": CURL_EXIT_CODES}.get(program, {}).get(code or 0)
    problem = problem.replace(" after 1 attempt(s)", "")
    return "%s (%s)" % (problem, meaning) if meaning else problem


def _quiet_attempts(line: str) -> None:
    """``say`` for ``downloads.download``: drop its per-attempt line, which ``_fetch`` prints itself."""
    if not line.lstrip().startswith("attempt "):
        print(line)


def _fetch(url: str, dest: str, delays: Optional[Sequence[float]] = None) -> bool:
    """Download *url* to *dest*, verified, resuming a partial file that no other process is writing.

    The transfer is ``metalite.downloads.download``: several ranged connections with aria2c when it is
    installed, curl otherwise, with the same checks either way. The databases fetched by URL here
    are ``.gz``, ``.tar.gz`` or ``.tar.bz2`` files without published checksums, so each one is
    test-decompressed before it is accepted, and a corrupt one fails here instead of at unpacking.

    ``_run`` is passed in so the child still leads its own process group and writes into this
    thread's capture buffer. The live ``.part`` check below stays here: it guards against two
    copies of this command downloading the same file.

    Each attempt is one ``downloads.download`` call. A server that cannot be reached is retried after
    *delays* (default ``UNREACHABLE_DELAYS``); any other failure is retried as ``downloads.download``
    retries it (`downloads.ATTEMPTS` attempts, `downloads.RETRY_DELAY` doubling).
    """
    if os.path.isfile(dest) and os.path.getsize(dest):
        print("  already downloaded: %s" % os.path.basename(dest))
        return True
    tmp = _downloads.partial_path(dest)
    if os.path.isfile(tmp) and _another_writer(tmp):
        return False
    long_waits = list(UNREACHABLE_DELAYS if delays is None else delays)
    short_waits = [_downloads.RETRY_DELAY * 2**i for i in range(_downloads.ATTEMPTS - 1)]
    attempt = 0
    while True:
        attempt += 1
        problem = _downloads.download(url, dest, run=_run, attempts=1, say=_quiet_attempts)
        if not problem:
            return True
        if problem.endswith("is not installed"):
            break
        program, code = _exit_code(problem)
        waits = long_waits if code in UNREACHABLE.get(program, ()) else short_waits
        print("  attempt %d of %d failed: %s" % (attempt, len(waits) + 1, _explain(problem)))
        if attempt > len(waits):
            break
        print("  retrying in %.0f s" % waits[attempt - 1])
        time.sleep(waits[attempt - 1])
    message = "download failed after %d attempt(s): %s\n  %s" % (attempt, url, _explain(problem))
    print("  " + message)
    # Also into the captured output, so the FAILED line at the end quotes it.
    sink: Optional[Deque[str]] = getattr(_CAPTURED, "lines", None)
    if sink is not None:
        sink.extend(message.split("\n  "))
    return False


def _extract(archive: str, into: str) -> bool:
    """Unpack *archive* into *into*, refusing members that would land outside it.

    A bare `extractall` writes wherever a member's name points, including absolute and `..`
    paths. Python 3.12's `data` filter rejects those and strips ownership and mode bits; the
    explicit check below does the same on older versions.

    All archives in this module are unpacked here. Compression (gz, bz2) is detected from the
    file. A separate check in one installer once rejected valid archives, so there is only
    this one.
    """
    print("  unpacking %s" % os.path.basename(archive))
    try:
        with tarfile.open(archive) as tf:
            safe = []
            for member in tf.getmembers():
                if _escapes(member):
                    print("  skipping %s: it would be written outside %s" % (member.name, into))
                    continue
                if not (member.isfile() or member.isdir() or member.issym() or member.islnk()):
                    # Skip device nodes and fifos.
                    print("  skipping %s: not a file, directory or link" % member.name)
                    continue
                safe.append(member)
            if hasattr(tarfile, "data_filter"):
                tf.extractall(into, members=safe, filter="data")
            else:
                tf.extractall(into, members=safe)
    except (OSError, tarfile.TarError) as problem:
        print("  could not unpack %s: %s" % (os.path.basename(archive), problem))
        return False
    return True


def _untar(archive: str, into: str) -> None:
    """`_extract`, and remove the archive once it has been unpacked.

    A failed unpack keeps the archive, which is usually a truncated download that `_fetch` can
    resume on the next run.
    """
    if _extract(archive, into):
        os.remove(archive)


def _gunzip(archive: str, dest: str) -> bool:
    """Decompress *archive* to *dest*, removing the archive. Streamed, not read into memory."""
    print("  unpacking %s" % os.path.basename(archive))
    tmp = dest + ".part"
    with gzip.open(archive, "rb") as src, open(tmp, "wb") as out:
        shutil.copyfileobj(src, out, length=8 << 20)
    os.replace(tmp, dest)
    os.remove(archive)
    return os.path.isfile(dest) and os.path.getsize(dest) > 0


def _escapes(member: tarfile.TarInfo) -> bool:
    """Would extracting *member* write outside the destination directory?

    Checks the link target as well as the name, since a symlink out of the directory lets later
    members be written through it.
    """
    for name in (member.name, member.linkname or ""):
        if name.startswith(("/", "\\")):
            return True
        if ".." in name.replace("\\", "/").split("/"):
            return True
    return False


def _env_run(env: str, cmd: List[str], **kw) -> int:
    """Run *cmd* inside conda env *env*. Extra keywords go to :func:`_run`, `cwd` among them.

    The manager is whichever conda-family executable this machine uses (mamba when installed,
    else conda), so a conda-only install needs nothing extra.
    """
    from ..command import _run_flags, ensure_env_manager, runner

    if not ensure_env_manager():
        return 1
    manager = runner.env_manager
    return _run([manager, "run"] + _run_flags(manager) + ["-n", env] + cmd, **kw)


def dry_run() -> bool:
    """True if this is a ``--dry-run``: print the plan, touch nothing.

    Read from ``command.runner``, which the global ``--dry-run`` flag sets and every module reads
    through ``modules._common.dry_run``. Before this check, ``metalite --dry-run install-db
    gunc`` downloaded its 6.7 GB archive.
    """
    from ..command import runner

    return bool(runner.dry_run)


# --- what each installer fetches or runs -------------------------------------------------
#
# URLs and downloader argv are defined here so the installers and `--dry-run` read the same values.

GUNC_URL = "https://swifter.embl.de/~fullam/gunc/gunc_db_progenomes2.1.dmnd.gz"
#: GUNC_URL is the database's only published source.
GUNC_FAILED_NOTE = (
    "The GUNC database has one download source. Until it can be installed, run bin_refinement "
    "with --skip-gunc: it skips only the GUNC chimera check."
)

#: Databases fetched by their own tool: the env that has the tool, and the argv as a function of
#: ``--small``. Read by both the installer and the dry run. Env names come from config.py so they
#: follow env renames.
DOWNLOADERS: Dict[str, Tuple[str, Callable[[str, bool], List[str]]]] = {
    "checkm2": (
        OPTIONAL_ENVS["checkm2"],
        lambda target, small: ["checkm2", "database", "--download", "--path", target],
    ),
}


def _run_downloader(name: str, target: str, small: bool) -> int:
    """Run *name*'s own downloader in the env that owns it.

    Checks first that the env exists, since `quickstart` builds only the default envs, and prints
    the `install-env` command to run if it does not. Otherwise the manager reports only a
    missing prefix.
    """
    env, argv = DOWNLOADERS[name]
    if not dry_run() and env_prefix(env) is None:
        print(
            "  cannot install %s: its downloader is in the %s environment, which is not "
            "built yet.\n  Run `metalite install-env %s`, then run this command again."
            % (name, env, env.replace("metalite-", ""))
        )
        return 1
    return _env_run(env, argv(target, small))


# --- is it already installed? ------------------------------------------------------------
#
# Used by the installers, to skip complete databases, and by the dry run, to report them.
#
# A database is installed when the path that would go into the config exists and is not empty.
# Databases whose key is the install directory itself list marker files here.
PRESENT_WHEN: Dict[str, Tuple[str, ...]] = {}


def _already_installed(name: str, target: str, small: bool) -> bool:
    """Is *name* complete in *target*? Never writes, so it is safe under a dry run."""
    if name in PRESENT_WHEN:
        patterns = PRESENT_WHEN[name]
    else:
        db = DATABASES[name]
        key_file = db.small_key_file if (small and db.small_key_file) else db.key_file
        patterns = (db.key_glob or key_file or "",)
    return all(_exists_nonempty(os.path.join(target, pattern)) for pattern in patterns)


def _exists_nonempty(pattern: str) -> bool:
    """Does *pattern* match a file with bytes in it, or a directory with something in it?

    Globbed because some databases are named by release (`release220/`) or contain a
    directory of checked files. Empty matches are rejected because an interrupted download
    leaves its directory behind.
    """
    for match in glob.glob(pattern):
        if os.path.isdir(match) and os.listdir(match):
            return True
        if os.path.isfile(match) and os.path.getsize(match):
            return True
    return False


# --- per-database installers -------------------------------------------------------------


def _install_checkm2(target: str, small: bool, jobs: int = 8) -> bool:
    """CheckM2's DIAMOND reference, fetched by CheckM2 itself.

    Uses ``checkm2 database --download``, because CheckM2 pins a versioned Zenodo record and a
    fixed URL would go stale on upgrade.

    ``--small`` is
    ignored, because CheckM2's model is trained against this exact reference.
    """
    if _already_installed("checkm2", target, small):
        print("  CheckM2 database already present.")
        return True
    os.makedirs(target, exist_ok=True)
    if _run_downloader("checkm2", target, small) != 0:
        return False
    return _already_installed("checkm2", target, small)


def _install_gunc(target: str, small: bool, jobs: int = 8) -> bool:
    """The GUNC proGenomes 2.1 diamond database.

    A single file with no indexing step. ``--small`` is ignored, because a reduced reference would
    leave more bins unassessable.
    """
    if _already_installed("gunc", target, small):
        print("  GUNC database already present.")
        return True
    os.makedirs(target, exist_ok=True)
    dmnd = os.path.join(target, DATABASES["gunc"].key_file or "")
    archive = dmnd + ".gz"
    if not _fetch(GUNC_URL, archive):
        return False
    return _gunzip(archive, dmnd)


INSTALLERS: Dict[str, Callable[..., bool]] = {
    "checkm2": _install_checkm2,
    "gunc": _install_gunc,
}

#: Databases whose installer runs a tool from a conda env, so one must exist. Checked before any
#: download starts.
TOOL_INSTALLED_DBS: Tuple[str, ...] = ("checkm2",)


class Outcome(NamedTuple):
    """Result of one installer: the config key and value, success, and captured output."""

    name: str
    key: Optional[str]
    value: str
    ok: bool
    #: The installer's captured child output, for quoting under a FAILED line.
    output: List[str]


def _size_label(db: Database, small: bool) -> str:
    """Size label printed for a database, in both the plan and the real run."""
    if small and db.small_size:
        return "%s, --small" % db.small_size
    return "%s download, %s on disk" % (db.download, db.on_disk)


def _planned_text(db: Database, small: bool, on_disk: bool) -> str:
    """The size string that applies to this install: the capped one under ``--small``.

    A `--small` size is only known as a download size, so it is used for both columns.
    """
    if small and db.small_size:
        return db.small_size
    return db.on_disk if on_disk else db.download


def _planned_size(db: Database, small: bool, on_disk: bool) -> float:
    """``_planned_text`` in GB, for totalling."""
    return _gigabytes(_planned_text(db, small, on_disk))


def _planned_value(db: Database, target: str, small: bool) -> str:
    """The path that would go into the config for *db* installed in *target*.

    Also used by the dry run, so an unresolved ``key_glob`` is returned as the pattern. In a real
    run the glob resolves, because an installer that leaves no match reports failure.
    """
    if db.key_glob:
        matches = sorted(glob.glob(os.path.join(target, db.key_glob)))
        return matches[-1] if matches else os.path.join(target, db.key_glob)
    key_file = db.small_key_file if (small and db.small_key_file) else db.key_file
    return os.path.join(target, key_file) if key_file else target


def _human_gb(size_gb: float) -> str:
    """Format GB with a suitable unit, so small totals do not print as "~0 GB"."""
    from .. import limits

    return limits.human(size_gb * 1024**3)


def _held_archive_size(db: Database, small: bool) -> float:
    """GB of archive still on disk while *db* is unpacked, or 0 if it is not deleted afterwards."""
    if not db.archive_removed or (small and db.small_size):
        return 0.0
    return _planned_size(db, small, on_disk=False)


def _space_needed(names: List[str], small: bool) -> Tuple[float, str]:
    """GB of free space needed to install *names*, and a note on what it includes.

    A database whose archive is deleted after unpacking needs its download and its unpacked size
    at once (gunc: 6.7 GB + 13 GB), so both count.
    """
    on_disk = sum(_planned_size(DATABASES[n], small, on_disk=True) for n in names)
    held = {n: _held_archive_size(DATABASES[n], small) for n in names}
    held = {n: size for n, size in held.items() if size}
    if not held:
        return on_disk, ""
    if len(names) == 1:
        db = DATABASES[names[0]]
        note = "%s download + %s unpacked before the archive is removed" % (
            db.download.lstrip("~"),
            db.on_disk.lstrip("~"),
        )
    else:
        note = "%s on disk + %s of archives kept until they are unpacked: %s" % (
            _human_gb(on_disk),
            _human_gb(sum(held.values())),
            ", ".join(held),
        )
    return on_disk + sum(held.values()), note


def _limits_config(config: Optional[str]):
    """The ``[limits]`` of the config in effect, so its ``max_disk_fraction`` sets the ceiling.

    Resolved as the modules resolve it, with the global ``--max-*`` flags applied on top by
    ``limits.resolve``. A config that cannot be read gives the built-in limits, with a note.
    """
    from .. import limits
    from ..config import load_settings

    try:
        return load_settings(config, strict=False).limits
    except Exception as exc:  # noqa: BLE001 - a broken config must not stop the install
        print("note: could not read [limits] from the config (%s); using the defaults" % exc)
        return limits.LimitsConfig()


def _disk_line(path: str, need_gb: float, limits_config=None, note: str = "") -> str:
    """ "N GB needed (note), <filesystem> is X% full (ceiling Y%, Z of headroom)".

    Printed by both the plan and the real run, built from ``limits.disk_state`` as in
    ``install-db``. *limits_config* is the config's ``[limits]`` (see ``_limits_config``).
    A need above the headroom adds a warning line.
    """
    from .. import limits

    need = int(need_gb * 1024**3)
    needed = limits.human(need) + " needed" + (" (%s)" % note if note else "")
    state = limits.disk_state(path, limits.resolve(limits_config))
    if state is None:
        return "%s; could not measure the filesystem holding %s" % (needed, path)
    line = "%s, %s" % (needed, state.describe())
    if need > state.headroom_bytes:
        line += (
            "\nWARNING: that is more than the headroom below the disk ceiling; free space, "
            "install fewer databases at once, or raise max_disk_fraction under [limits]."
        )
    return line


# --- the dry run -------------------------------------------------------------------------
#
# `metalite --dry-run install-db <name>` prints what would be fetched, where it would go and
# which config key would be set, without changing anything. The plan uses the same URL constants,
# DOWNLOADERS entries and `_already_installed` check as the installers.


def _fetch_step(url: str) -> str:
    return "download %s" % url


def _env_step(env: str, argv: List[str]) -> str:
    return "run `%s` in conda env %s" % (" ".join(argv), env)


def _plan_steps(name: str, target: str, small: bool, present: bool) -> List[str]:
    """The steps installing *name* would run, in order."""
    if present:
        return []
    if name in DOWNLOADERS:
        env, argv = DOWNLOADERS[name]
        return [_env_step(env, argv(target, small))]
    if name == "gunc":
        return [
            _fetch_step(GUNC_URL),
            "gunzip it to %s" % (DATABASES["gunc"].key_file or ""),
        ]
    # Unreachable while every registered database is handled above (checked by a test).
    return ["install %s" % name]


def _print_plan(
    names: List[str],
    directory: str,
    small: bool,
    config_path: str,
    update_config: bool,
    limits_config=None,
) -> int:
    """Print the plan for *names* and return the exit code. Writes nothing, runs nothing."""
    print("\n[dry-run] Plan only: nothing is downloaded, unpacked, indexed or written.\n")
    download: List[str] = []
    on_disk: List[str] = []
    missing: List[str] = []
    globbed = False
    for name in names:
        db = DATABASES[name]
        target = os.path.join(directory, name.upper())
        present = _already_installed(name, target, small)
        print("=== %s (%s) -> %s" % (name, _size_label(db, small), target))
        if present:
            print("  already present, would skip")
        else:
            missing.append(name)
            download.append(_planned_text(db, small, on_disk=False))
            on_disk.append(_planned_text(db, small, on_disk=True))
        for step in _plan_steps(name, target, small, present):
            print("  would %s" % step)
        if db.key and update_config:
            value = _planned_value(db, target, small)
            globbed = globbed or "*" in value
            print("  would set %s = %s in %s" % (db.key, value, config_path))
        elif db.key:
            print("  would leave %s unset (--no-config-update)" % db.key)
        else:
            print("  nothing to configure: the tool stores this path itself")

    print()
    if download:
        needed = sum(_gigabytes(size) for size in on_disk)
        print(
            "  %d of %d to install: would download %s, leaving %s on disk."
            % (
                len(download),
                len(names),
                _human_gb(sum(_gigabytes(size) for size in download)),
                _human_gb(needed),
            )
        )
        space, note = _space_needed(missing, small)
        print("  %s" % _disk_line(directory, space, limits_config, note).replace("\n", "\n  "))
    else:
        print("  Nothing to do: every database asked for is already installed.")
    if globbed:
        print("  A `*` in a path stands for a name set by the download; the real run fills it in.")
    print("\n  Run again without --dry-run to install.\n")
    return 0


# --- writing the config ------------------------------------------------------------------


def _config_path(explicit: Optional[str]) -> str:
    return explicit or find_config() or os.path.expanduser("~/.metalite/config.toml")


def _set_config_keys(path: str, values: Dict[str, str]) -> None:
    """Set ``key = "value"`` under [databases] in *path*, creating the file/section if needed.

    Edits lines instead of parsing and rewriting, to keep the user's TOML comments; the standard
    library also has no TOML writer.
    """
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    lines = []
    if os.path.isfile(path):
        with open(path) as fh:
            lines = fh.read().splitlines()

    if not any(ln.strip() == "[databases]" for ln in lines):
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("[databases]")

    start = next(i for i, ln in enumerate(lines) if ln.strip() == "[databases]")
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if lines[i].strip().startswith("["):
            end = i
            break

    for key, value in values.items():
        entry = '%s = "%s"' % (key, value)
        for i in range(start + 1, end):
            stripped = lines[i].lstrip()
            if stripped.split("=")[0].strip() == key and not stripped.startswith("#"):
                lines[i] = entry
                break
        else:
            lines.insert(end, entry)
            end += 1

    with open(path, "w") as fh:
        fh.write("\n".join(lines).rstrip("\n") + "\n")


def _needed_names(settings, invocations) -> Tuple[List[str], List[str]]:
    """The install-db names *invocations* need and lack, and a note for each database skipped.

    A database already usable at its configured path is skipped, as is one given on the command
    line with its path flag. A key with no installer is noted with where to set it.
    """
    from .. import dbcheck as _dbcheck

    names: List[str] = []
    notes: List[str] = []
    for entry in _dbcheck.resolve(settings, invocations):
        name = _dbcheck.install_name(entry.key)
        if entry.flag:
            notes.append("%s: given with %s, not installed" % (entry.key, entry.flag))
        elif entry.problem is None:
            notes.append("%s: already set up at %s" % (entry.key, entry.path))
        elif not name:
            notes.append("%s: %s" % (entry.key, _dbcheck.install_hint(entry.key)))
        elif name not in names:
            names.append(name)
    return names, notes


def _print_needed(label: str, names: List[str], notes: List[str], small: bool) -> None:
    """The databases to install for *label*, with download and on-disk sizes and their totals."""
    print("\nDatabases needed by %s:\n" % label)
    if names:
        print("  %-10s %-11s %s" % ("name", "download", "on disk"))
        for name in names:
            db = DATABASES[name]
            print(
                "  %-10s %-11s %s"
                % (name, _planned_text(db, small, False), _planned_text(db, small, True))
            )
        print(
            "  %-10s %-11s %s"
            % (
                "total",
                _human_gb(sum(_planned_size(DATABASES[n], small, False) for n in names)),
                _human_gb(sum(_planned_size(DATABASES[n], small, True) for n in names)),
            )
        )
    else:
        print("  (none to install)")
    for note in notes:
        print("  %s" % note)


def _resolve_for(args) -> Optional[List[str]]:
    """The names asked for by --for, after printing them; None on a bad value."""
    from .. import dbcheck as _dbcheck
    from ..config import load_settings

    settings = load_settings(args.config)
    names: List[str] = []
    for text in args.for_modules or ():
        try:
            module, rest = _dbcheck.split_command(text)
        except ValueError as exc:
            print(str(exc))
            return None
        found, notes = _needed_names(settings, [(module, rest)])
        needs = _dbcheck.module_needs(module)
        if needs and all(n.when for n in needs) and not _dbcheck.active_needs(module, rest):
            # Every database of this module is turned on by a flag (bin_refinement --checkm1).
            notes.append(
                '%s reads a database only with %s; add the flags, as in --for "%s %s"'
                % (module, ", ".join(dict.fromkeys(n.when for n in needs)), module, needs[0].when)
            )
        _print_needed(" ".join([module] + rest), found, notes, args.small)
        names += [n for n in found if n not in names]
    print()
    return names


def main(argv: List[str]) -> int:
    ap = make_parser(
        prog="metalite install-db",
        description="Download, index, and configure the databases Metalite modules need.",
    )
    ap.add_argument("names", nargs="*", help="databases to install (see --list)")
    ap.add_argument("--all", action="store_true", help="install every database")
    ap.add_argument("--list", action="store_true", help="show available databases and sizes")
    ap.add_argument(
        "--for",
        dest="for_modules",
        action="append",
        metavar="MODULE",
        help="install the databases this module needs; repeat for more modules. Flags may "
        'follow in quotes (--for "bin_refinement --checkm1")',
    )
    ap.add_argument(
        "--dir",
        default=os.path.expanduser("~/metalite_dbs"),
        help="parent directory to install into (default ~/metalite_dbs)",
    )
    ap.add_argument(
        "--small",
        action="store_true",
        help="install the smaller variant where one exists "
        "(much faster; for testing, not for production analysis)",
    )
    ap.add_argument(
        "-t",
        "--threads",
        type=int,
        default=DEFAULT_PARALLEL_DBS,
        help="number of databases to fetch at once (default %d). Also sets "
        "the number of parallel downloads within a single "
        "database build." % DEFAULT_PARALLEL_DBS,
    )
    ap.add_argument("--config", help="config file to update (default: the one in effect)")
    ap.add_argument(
        "--no-config-update",
        action="store_true",
        help="don't write the resulting paths into the config file",
    )
    args = ap.parse_args(argv)

    targeted = bool(args.for_modules)
    if args.list or (not args.names and not args.all and not targeted):
        _print_list()
        return 0 if args.list else 1

    names = list(DATABASES) if args.all else list(args.names)
    if targeted and not args.all:
        unknown = [n for n in names if n not in DATABASES]
        resolved = [] if unknown else _resolve_for(args)
        if resolved is None:
            return 1
        names += [n for n in resolved if n not in names]
        if not names:
            print("Nothing to install: every database needed is already set up.\n")
            return 0
    unknown = [n for n in names if n not in DATABASES]
    if unknown:
        print("Unknown database(s): %s\nKnown: %s" % (", ".join(unknown), ", ".join(DATABASES)))
        return 1

    config_path = _config_path(args.config)
    needs_env = sorted(n for n in names if n in TOOL_INSTALLED_DBS)
    if needs_env:
        from ..command import ensure_env_manager, locate_env_manager, runner

        if not dry_run():
            if not ensure_env_manager():
                print(
                    "No conda, mamba or micromamba was found on PATH; a tool in a module env\n"
                    "downloads these databases: %s\n"
                    "Install Miniconda or Miniforge, then: metalite install-env --all"
                    % ", ".join(needs_env)
                )
                return 1
        elif locate_env_manager(runner.env_manager) is None:
            # Not fatal for a dry run: print the plan with a note that the envs are needed first.
            print(
                "\n[dry-run] note: no conda, mamba or micromamba on PATH, so these could not run\n"
                "          yet: %s\n"
                "          `metalite install-env --all` builds the envs they come from."
                % ", ".join(needs_env)
            )

    if dry_run():
        return _print_plan(
            names,
            args.dir,
            args.small,
            config_path,
            not args.no_config_update,
            _limits_config(args.config),
        )

    installed: Dict[str, str] = {}
    #: Keys already written to the config, so the summary pass does not rewrite them.
    written: Dict[str, str] = {}
    failed: List[str] = []

    def install(name: str) -> Outcome:
        db = DATABASES[name]
        target = os.path.join(args.dir, name.upper())
        note = (
            "  (no smaller variant for this one; installing the full database)"
            if args.small and not db.small_size
            else ""
        )
        _say(
            "=== %s (%s) -> %s" % (name, _size_label(db, args.small), target),
            *([note] if note else []),
        )
        ok, output = _install_capturing(name, target, args.small, args.threads)
        value = _planned_value(db, target, args.small)
        if db.key_glob:
            # The path is named by the download; use the newest match when several versions exist.
            matches = sorted(glob.glob(os.path.join(target, db.key_glob)))
            if len(matches) > 1:
                _say(
                    "  %s holds %d versions of this database; configuring %s"
                    % (target, len(matches), os.path.basename(value))
                )
        return Outcome(name, db.key, value, ok, output)

    workers = max(1, min(args.threads, len(names)))
    # Only missing databases count towards the space needed; installed ones are already on disk.
    missing = [
        n for n in names if not _already_installed(n, os.path.join(args.dir, n.upper()), args.small)
    ]
    needed, note = _space_needed(missing, args.small)
    print(
        "\nInstalling %d database(s) into %s with %d worker(s).\n%s\n"
        % (
            len(names),
            args.dir,
            workers,
            _disk_line(args.dir, needed, _limits_config(args.config), note),
        )
    )
    # Make SIGTERM and SIGHUP unwind like Ctrl-C, so the cleanup below kills running downloads.
    _interrupt.install_handlers()
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        try:
            for done in pool.map(install, names):
                if done.ok:
                    _say("  OK: %s installed" % done.name)
                    if done.key:
                        installed[done.key] = done.value
                        if not args.no_config_update:
                            # Written as each database finishes, so an interrupted run keeps
                            # the keys of completed databases. pool.map returns results on this
                            # thread, so config writes stay serialised under -t N.
                            _set_config_keys(config_path, {done.key: done.value})
                            written[done.key] = done.value
                else:
                    _say("  FAILED: %s" % done.name, *_failure_tail(done.output))
                    failed.append(done.name)
        finally:
            # Runs before the pool is joined: workers wait on children in their own sessions,
            # which Ctrl-C does not reach, so the pool shutdown would otherwise wait for the
            # downloads to finish.
            _terminate_downloads()

    if installed and not args.no_config_update:
        # Write any keys not already written above with the same value.
        pending = {k: v for k, v in installed.items() if written.get(k) != v}
        if pending:
            _set_config_keys(config_path, pending)
        print("\nUpdated %s:" % config_path)
        for key, value in installed.items():
            print("  %s = %s" % (key, value))

    print()
    if failed:
        # Tell the user a re-run retries only the failed databases.
        print(
            "%d database(s) failed: %s. Re-run the same command to retry; completed databases "
            "are detected and skipped." % (len(failed), ", ".join(failed))
        )
        if "gunc" in failed:
            print(GUNC_FAILED_NOTE)
        return 1
    print("All requested databases are installed. Verify with: metalite check\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
