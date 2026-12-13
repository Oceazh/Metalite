"""Checksum-verified downloads for `install-db`.

A database is downloaded to ``<path>.part`` with several ranged connections (aria2c) or one
resumable connection (curl), verified there, and renamed only after a check passes. Verification
runs cheapest first - size, then md5, then a full test-decompression - because a resumed download
once had exactly the expected size and a corrupt gzip stream.

Nothing downloads on import: a transfer starts only when a caller (``install-db``) asks for one.
"""

from __future__ import annotations

import bz2
import gzip
import hashlib
import os
import shutil
import subprocess
import time
import zlib
from typing import Any, Callable, List, NamedTuple, Optional, Tuple


#: Read size for hashing: few syscalls on large files, small memory use.
_CHUNK = 8 * 1024 * 1024

#: Returned by :func:`download` when a file is intact.
OK = ""

#: Where bytes land before they have been checked. Nothing is renamed to the real name until a
#: check has passed, so a half file can never be read by something else as a whole one.
PARTIAL_SUFFIX = ".part"

#: Suffix of the control file aria2c writes beside a download to record which byte ranges have
#: arrived. It is removed with the partial file, since it describes those bytes.
CONTROL_SUFFIX = ".aria2"

#: Connections and pieces for a ranged download. ENA limits bandwidth per connection, so one
#: connection gets 1-3 MB/s and several get 6-10x that. aria2c allows up to 16, but publishers
#: also cap connections per client, and exceeding that cap fails the transfer.
CONNECTIONS = 8

#: Attempts per file, and the first wait between them, which doubles after each failure. curl's
#: own ``--retry`` covers a connection dropped during an attempt; this loop retries a download
#: that completed but failed a check, and deletes the partial file first.
ATTEMPTS = 3
RETRY_DELAY = 5.0


class Problem(NamedTuple):
    """Which check rejected a download, and what that check saw.

    The check is one of transport, size, checksum or decompression. Each needs a different fix,
    so the final message names it.
    """

    check: str
    detail: str

    def __str__(self) -> str:
        return "%s: %s" % (self.check, self.detail)


def md5_of(path: str, progress: Optional[Callable[[int], None]] = None) -> str:
    """Streaming md5 of *path*. Never reads the whole file into memory."""
    digest = hashlib.md5()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            if progress is not None:
                progress(len(chunk))
    return digest.hexdigest()


def partial_path(path: str) -> str:
    """Where bytes for *path* land while they are still unverified."""
    return path + PARTIAL_SUFFIX


def aria2c() -> Optional[str]:
    """Path to ``aria2c``, or None when no ranged downloader is available.

    aria2c is optional: a publisher that limits bandwidth per connection serves a large file
    several times faster over several connections. Callers must work when this returns None;
    :func:`download` then uses curl with the same checks.

    ``METALITE_ARIA2C`` names the aria2c binary to use; set it empty to force curl, for a server
    that throttles or blocks clients opening several connections.
    """
    override = os.environ.get("METALITE_ARIA2C")
    if override is not None:
        return override or None
    return shutil.which("aria2c")


def _aria2c_argv(binary: str, url: str, partial: str) -> List[str]:
    """A multi-connection ranged download of *url* into *partial*.

    aria2c takes the destination as ``--dir`` and ``--out``. ``--auto-file-renaming=false`` stops
    it from writing ``<name>.1`` when the destination exists.

    ``--checksum`` and ``--check-integrity`` are not used, even when an md5 is known. All checks
    run in :func:`_verified`, so the curl path gets the same ones.

    Progress comes from aria2c's summary line. Do not compute it from the file size on disk:
    aria2c allocates the whole file before the first byte arrives, so the size reads as complete
    at once.
    """
    return [
        binary,
        "--max-connection-per-server=%d" % CONNECTIONS,
        "--split=%d" % CONNECTIONS,
        # Below this, splitting a file costs more in requests than it gains in parallelism.
        "--min-split-size=20M",
        "--max-tries=3",
        "--retry-wait=5",
        # Safe with aria2c: the control file records which ranges arrived.
        "--continue=true",
        "--auto-file-renaming=false",
        "--allow-overwrite=true",
        "--summary-interval=30",
        "--console-log-level=warn",
        "--dir",
        os.path.dirname(os.path.abspath(partial)),
        "--out",
        os.path.basename(partial),
        url,
    ]


def _curl_argv(url: str, partial: str) -> List[str]:
    """The fallback: one connection, and ``-C -`` to resume a partial file.

    Resuming saves hours on large files. A resume at the wrong offset can produce a file of the
    right size with a corrupt gzip stream, so :func:`_clear` deletes the partial whenever a check
    fails and the next attempt starts from zero.
    """
    return ["curl", "-fL", "--retry", "3", "--retry-delay", "5", "-C", "-", "-o", partial, url]


def _clear(path: str) -> None:
    """Remove the partial file and any downloader control file for *path*.

    Called before every retry, because resuming onto bytes that failed a check fails again. With
    nothing left behind, the next run and :func:`plan` treat the file as missing.
    """
    partial = partial_path(path)
    for victim in (partial, partial + CONTROL_SUFFIX, path + CONTROL_SUFFIX):
        try:
            os.remove(victim)
        except OSError:
            continue


#: Decompressor for each compression suffix, used to test that a download decompresses. For a
#: ``.tar.gz`` this tests the gzip stream only; :func:`extract` reads the members later.
_OPENERS: Tuple[Tuple[str, Callable[..., Any]], ...] = (
    (".gz", gzip.open),
    (".tgz", gzip.open),
    (".bz2", bz2.open),
    (".tbz2", bz2.open),
)


def _shown(path: str) -> str:
    """The name of *path* for messages, without the ``.part`` suffix.

    A failed attempt deletes the partial file, so messages name the requested file.
    """
    return os.path.basename(path).removesuffix(PARTIAL_SUFFIX)


def _opener(path: str) -> Optional[Callable[..., Any]]:
    """How to decompress *path*, or None for a format with no integrity check of its own."""
    # Verification runs before the rename, so strip `.part` to find the compression suffix.
    lower = path.lower().removesuffix(PARTIAL_SUFFIX)
    for suffix, opener in _OPENERS:
        if lower.endswith(suffix):
            return opener
    return None


def content_problem(path: str) -> str:
    """Why *path* does not decompress, or :data:`OK` (also for uncompressed formats).

    The in-process equivalent of ``gzip -t`` and ``bzip2 -t``: read the whole stream so the
    decompressor checks its trailer. It catches a corrupt file of the right size when no checksum
    is published.
    """
    opener = _opener(path)
    if opener is None:
        return OK
    try:
        with opener(path, "rb") as fh:
            while fh.read(_CHUNK):
                pass
    except (OSError, EOFError, zlib.error) as problem:
        return "%s does not decompress: %s" % (_shown(path), problem)
    return OK


def _verified(
    path: str, *, md5: Optional[str] = None, size: Optional[int] = None
) -> Tuple[Optional[Problem], str]:
    """``(what rejected it, what proved it)`` for a freshly downloaded *path*.

    Checks run cheapest first: size, then md5, then decompression. A file is accepted on size
    alone only when there is neither a checksum nor a decompressor. A matching md5 is enough on
    its own, which saves a second full read of a large file.
    """
    if not os.path.isfile(path):
        return Problem("transport", "%s was never written" % _shown(path)), ""
    actual = os.path.getsize(path)
    if size is not None and actual != size:
        return Problem("size", "%d bytes on disk, %d expected" % (actual, size)), ""
    if actual == 0:
        return Problem("size", "%s is empty" % _shown(path)), ""
    if md5:
        got = md5_of(path)
        if got != md5:
            return Problem("checksum", "md5 %s on disk, %s expected" % (got, md5)), ""
        return None, "md5 %s" % got
    problem = content_problem(path)
    if problem:
        return Problem("decompression", problem), ""
    if _opener(path) is not None:
        return None, "decompresses cleanly"
    # No checksum and no compression: only the size was checked, and the message says so.
    return None, "size only - no checksum published and nothing to decompress"


def download(
    url: str,
    path: str,
    *,
    md5: Optional[str] = None,
    size: Optional[int] = None,
    attempts: int = ATTEMPTS,
    delay: float = RETRY_DELAY,
    say: Callable[[str], None] = print,
    run: Optional[Callable[[List[str]], int]] = None,
) -> str:
    """Fetch *url* to *path*, verified. Returns :data:`OK`, or which check failed and what it saw.

    Uses aria2c with several ranged connections when available, otherwise curl. Bytes land in
    ``.part``, are verified there, and are renamed only after a check passes. On :data:`OK` the
    file matched its md5 or decompressed; on failure nothing is left on disk.

    *run* replaces ``subprocess.call``; ``install-db`` passes its own runner
    (:func:`metalite.commands.install_db._run`) for process-group tracking and output capture.
    It is looked up at call time so that tests which patch ``subprocess.call`` take effect.
    """
    run = run or subprocess.call
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    partial = partial_path(path)
    binary = aria2c()
    # A partial file left by aria2c can have gaps, which curl's `-C -` would not fill. Delete it
    # before using curl.
    if binary is None and os.path.exists(partial + CONTROL_SUFFIX):
        _clear(path)

    attempts = max(1, attempts)
    # Overwritten by every attempt; the initial value keeps the type a Problem.
    last = Problem("transport", "nothing was attempted")
    for attempt in range(1, attempts + 1):
        argv = _aria2c_argv(binary, url, partial) if binary else _curl_argv(url, partial)
        try:
            rc = run(argv)
        except FileNotFoundError:
            # Not retried. Reached when curl is missing or METALITE_ARIA2C names a missing file.
            return "transport check failed: %s is not installed" % argv[0]
        if rc != 0:
            last = Problem("transport", "%s exited %d" % (os.path.basename(argv[0]), rc))
        else:
            problem, proof = _verified(partial, md5=md5, size=size)
            if problem is None:
                os.replace(partial, path)
                say("  verified (%s)" % proof)
                return OK
            last = problem
        say("  attempt %d of %d failed: %s" % (attempt, attempts, last))
        _clear(path)
        if attempt < attempts:
            time.sleep(delay * 2 ** (attempt - 1))
    return "%s check failed after %d attempt(s): %s" % (last.check, attempts, last.detail)


