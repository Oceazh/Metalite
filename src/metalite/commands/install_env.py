"""`metalite install-env [module ...] [--all]` - create per-module conda envs.

Metalite manages everything through conda environments. mamba is used when it is installed
(much faster solves); conda works just as well. Nothing is installed automatically.
via conda if needed), creates each module's small env from ``envs/<module>.yaml``, then
verifies what it built with ``metalite test``.

Environments are built several at a time (``-t``), since each one solves and downloads
independently. Each env's solver output goes to its own log file, and a line is printed when each
env starts and finishes, with its duration.
"""

from __future__ import annotations

import concurrent.futures
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import List, Optional, Tuple

from ..cliformat import make_parser
from ..command import runner, set_configured_env_manager
from ..config import (
    LEGACY_ENV_ALIASES,
    MODULE_ENVS,
    NEURAL_BINNERS,
    conda_env_exists,
    env_prefix,
    explain_unknown_name,
    known_envs,
    load_settings,
    neural_binners,
    neural_deps,
    neural_spec,
    prefix_in_active_root,
    resolve_env_name,
)

# Solving and downloading are independent per env, so parallel builds scale nearly linearly. The
# default is kept low for slow connections; raise it with -t.
DEFAULT_PARALLEL_ENVS = 4


def format_duration(seconds: float) -> str:
    """Format a duration as ``45s``, ``3m12s`` or ``1h04m``, for progress lines."""
    seconds = max(0.0, seconds)
    if seconds < 60:
        return "%.0fs" % seconds
    minutes, secs = divmod(int(seconds), 60)
    if minutes < 60:
        return "%dm%02ds" % (minutes, secs)
    hours, minutes = divmod(minutes, 60)
    return "%dh%02dm" % (hours, minutes)


def still_building_line(building: List[str], total: int) -> str:
    """``  still building: reads, learned (2 of 12)``, or ``""`` when none is building."""
    if not building:
        return ""
    names = sorted(env.removeprefix("metalite-") for env in building)
    return "  still building: %s (%d of %d)" % (", ".join(names), len(names), total)


def envs_dir() -> str:
    """Locate the ``envs/`` directory of yaml environment specs.

    ``$METALITE_ENVS_DIR`` takes precedence, for user-edited specs. Otherwise walk up from this
    file, which finds ``envs/`` in a source checkout, an editable install, or the installed
    package.
    """
    override = os.environ.get("METALITE_ENVS_DIR")
    if override:
        return override
    here = os.path.dirname(os.path.abspath(__file__))
    for _ in range(6):
        cand = os.path.join(here, "envs")
        if os.path.isdir(cand):
            return cand
        parent = os.path.dirname(here)
        if parent == here:
            break
        here = parent
    # Fallback: the old repo-relative path, so an error names a plausible location.
    return os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "envs"))


def _env_spec(env: str, backend: str = "auto") -> str:
    """The yaml basename that builds *env*.

    Specs are named after the environment, except ``metalite-nn``, whose contents depend on the
    pytorch build: ``nn-cpu.yaml`` or ``nn-cuda.yaml``, chosen by ``[install] neural_backend``.
    """
    base = env.removeprefix("metalite-")
    if base == "nn":
        from ..config import neural_spec

        return neural_spec(backend)
    return base


def _env_yaml(env: str, backend: str = "auto") -> str:
    """Locate the yaml that builds conda environment *env*."""
    return os.path.join(envs_dir(), "%s.yaml" % _env_spec(env, backend))


def _nn_spec_path(settings) -> str:
    """The yaml to build ``metalite-nn`` from: the base spec plus the selected learned binners.

    The base spec (nn-cpu.yaml or nn-cuda.yaml) carries the pytorch build; each selected binner
    adds its conda dependency here, so COMEBin's checkm-genome dependency only enters a solve that
    asked for COMEBin.
    """
    base = os.path.join(envs_dir(), "%s.yaml" % neural_spec(settings.neural_backend))
    with open(base) as fh:
        lines = fh.read().splitlines()
    deps = ["  - " + dep for dep in neural_deps(settings)]
    if deps:
        index = next(i for i, line in enumerate(lines) if line.strip() == "dependencies:") + 1
        lines = lines[:index] + deps + lines[index:]
    path = os.path.join(
        tempfile.gettempdir(),
        "metalite-specs",
        "%s-%s.yaml" % (neural_spec(settings.neural_backend), "-".join(neural_binners(settings))),
    )
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write("\n".join(lines) + "\n")
    return path


def _spec_yaml(env: str, settings) -> str:
    """The yaml for *env*: the generated nn spec, or the committed spec for every other env."""
    if env == "metalite-nn":
        return _nn_spec_path(settings)
    return _env_yaml(env, settings.neural_backend)


def _default_envs(settings) -> List[str]:
    """The environments a plain `install-env` builds, in order, from ``[install]``.

    The core environment always; then the ones the table enables.
    """
    from ..config import ALL_MODULE_ENVS, OPTIONAL_ENVS

    names = list(ALL_MODULE_ENVS)
    if settings.install_neural:
        names.append(OPTIONAL_ENVS["semibin2"])
    if settings.install_checkm2:
        names.append(OPTIONAL_ENVS["checkm2"])
    return list(dict.fromkeys(names))


def _env_for(name: str) -> Optional[str]:
    """Alias for config.resolve_env_name, used by tests and callers here.

    Delegates instead of reimplementing; separate copies here and in `check` and `doctor` had
    diverged.
    """
    return resolve_env_name(name)


def _resolve_or_explain(name: str) -> Optional[str]:
    """Like _env_for, but prints suggestions when the name is unknown."""
    env = _env_for(name)
    if env:
        if name in LEGACY_ENV_ALIASES:
            print(
                "'%s' was an environment name in Metalite 2.0.x. Environments are now grouped by "
                "workflow; it is part of '%s', which will be installed." % (name, env)
            )
        return env
    for line in explain_unknown_name(name):
        print(line)
    return None


def ensure_env_manager() -> Optional[str]:
    """The conda-family executable to create environments with, or None after explaining.

    mamba and conda do the same job here; mamba only solves faster. The executable is found by
    :func:`metalite.command.locate_env_manager`, which also accepts ``[settings] env_manager``.
    Nothing is installed automatically: if none is available, the user is told what to install.
    """
    from ..command import ensure_env_manager as _ensure

    if _ensure():
        from ..command import runner

        return runner.env_manager
    print(
        "No conda, mamba or micromamba was found on PATH, and Metalite builds its tool\n"
        "environments with one of them. Install Miniconda or Miniforge, or point\n"
        "[settings] env_manager in metalite.toml at the executable. Nothing is installed\n"
        "automatically."
    )
    return None


#: The manager chosen for this run, so `_create_one` and the dry run print the same command.
_ACTIVE_MANAGER: Optional[str] = None


def active_manager() -> str:
    """The executable this run creates environments with."""
    if _ACTIVE_MANAGER:
        return _ACTIVE_MANAGER
    from ..command import runner

    return runner.env_manager


def _manager_name() -> str:
    return os.path.basename(active_manager())


def _env_create_steps(env: str, yaml: str, lock: Optional[str], force: bool) -> List[List[str]]:
    """The command lines that create *env*, for the manager in use."""
    manager = active_manager()
    name = os.path.basename(manager)
    if lock:
        # An explicit lockfile names every package build, so no solve is needed.
        steps = [[manager, "create", "-y", "-n", env, "--file", lock]]
        if name == "micromamba":
            steps = [[manager, "create", "-y", "-n", env, "-f", lock]]
    elif name == "conda":
        # `conda env create` has no -y (it never prompts); mamba's does.
        steps = [[manager, "env", "create", "-f", yaml]]
    else:
        steps = [[manager, "env", "create", "-y", "-f", yaml]]
    if force:
        steps.insert(0, [manager, "env", "remove", "-y", "-n", env])
    return steps


#: Lockfiles are per-platform: a build hash that exists for linux-64 does not for osx-arm64.
def lock_platform() -> str:
    """The conda platform tag for this machine, used in lockfile names."""
    machine = platform.machine().lower()
    system = platform.system().lower()
    arch = {"x86_64": "64", "amd64": "64", "aarch64": "aarch64", "arm64": "arm64"}.get(
        machine, machine
    )
    prefix = {"linux": "linux", "darwin": "osx", "windows": "win"}.get(system, system)
    return "%s-%s" % (prefix, arch)


def lock_path(module: str, plat: Optional[str] = None) -> str:
    """Where a module's lockfile lives: ``envs/locks/<module>.<platform>.lock``."""
    return os.path.join(envs_dir(), "locks", "%s.%s.lock" % (module, plat or lock_platform()))


#: Mirror URL prefixes that `conda list --explicit` reports when the machine's channels point at
#: a mirror, mapped back to the canonical host. A committed lockfile should be portable: created
#: with conda-forge on a Tsinghua mirror, its URLs must not require that mirror to be reachable.
_LOCK_URL_REWRITES = (
    (re.compile(r"^https?://[^/]+/anaconda/cloud/"), "https://conda.anaconda.org/"),
    (re.compile(r"^https?://[^/]+/anaconda/pkgs/"), "https://repo.anaconda.com/pkgs/"),
)


def canonical_lock_urls(text: str) -> str:
    """Rewrite mirror package URLs in a lockfile body to the canonical conda hosts."""
    lines = []
    for line in text.splitlines():
        for pattern, canonical in _LOCK_URL_REWRITES:
            if pattern.match(line):
                line = pattern.sub(canonical, line, count=1)
                break
        lines.append(line)
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


def write_lockfile(module: str, env: str, plat: Optional[str] = None) -> Optional[str]:
    """Write an exact-build lockfile for an existing env. Returns the path, or None.

    Uses ``conda list --explicit --md5``, which lists the URL and checksum of every installed
    package. ``conda create --file`` recreates the env from it without conda-lock, and changes
    are readable in a diff.
    """
    manager = shutil.which("conda") or shutil.which("mamba") or shutil.which("micromamba")
    if _ACTIVE_MANAGER:
        manager = _ACTIVE_MANAGER
    if not manager:
        return None
    try:
        out = subprocess.run(
            [manager, "list", "-n", env, "--explicit", "--md5"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=300,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0 or "@EXPLICIT" not in (out.stdout or ""):
        return None
    path = lock_path(module, plat)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    header = (
        "# Metalite lockfile for the %s module (%s).\n"
        "# Exact builds of every package in the %s environment, for reproducing a run.\n"
        "# Generated with:  metalite install-env %s --lock\n"
        "# Recreate with:  conda create -n %s --file %s\n"
        % (module, plat or lock_platform(), env, module, env, os.path.basename(path))
    )
    with open(path, "w") as fh:
        fh.write(header)
        fh.write(canonical_lock_urls(out.stdout or ""))
    return path


def _create_one(
    module: str, env: str, yaml: str, force: bool, log_dir: str, lock: Optional[str] = None
) -> Tuple[str, bool, str]:
    """Create one env, capturing its output to a log file. Returns (module, ok, log path).

    Output goes to a file because several builds run at once. The log path is reported on failure.
    """
    log = os.path.join(log_dir, "install-env-%s.log" % module)
    # A rebuild removes the env first: mamba 2.x's `env create` rejects --force ("The following
    # argument was not expected: --force"), and conda's does not force either.
    steps = _env_create_steps(env, yaml, lock, force)
    rc = 0
    with open(log, "w") as fh:
        for cmd in steps:
            fh.write("$ %s\n\n" % " ".join(cmd))
            fh.flush()
            rc = subprocess.call(cmd, stdout=fh, stderr=subprocess.STDOUT)
            if rc != 0 and "remove" not in cmd:
                break
    return module, rc == 0, log


def main(argv: List[str]) -> int:
    ap = make_parser(
        prog="metalite install-env",
        description="Create the per-module conda environments, several at a time.",
    )
    ap.add_argument("modules", nargs="*", help="modules whose envs to create")
    ap.add_argument(
        "--all",
        action="store_true",
        help="create every environment, including the optional ones (nn, checkm2). Several of "
        "these are large",
    )
    ap.add_argument(
        "--config",
        help="path to metalite.toml, whose [install] table decides the default set",
    )
    ap.add_argument(
        "--binners",
        metavar="LIST",
        help="learned binners for metalite-nn, comma separated: any of %s. Default: "
        "semibin on a CPU build, all three on a CUDA build" % ", ".join(NEURAL_BINNERS),
    )
    ap.add_argument("--no-test", action="store_true", help="don't verify envs after creating")
    ap.add_argument(
        "--force",
        action="store_true",
        help="recreate envs that already exist (default: leave them alone)",
    )
    ap.add_argument(
        "-t",
        "--threads",
        type=int,
        default=DEFAULT_PARALLEL_ENVS,
        help="how many environments to build at once (default %d). Each "
        "env solves and downloads independently. Use 1 for serial "
        "output that is easier to read." % DEFAULT_PARALLEL_ENVS,
    )
    ap.add_argument(
        "--lock",
        action="store_true",
        help="write an exact-build lockfile for each named module's existing "
        "environment into envs/locks/, instead of creating anything",
    )
    ap.add_argument(
        "--from-lock",
        action="store_true",
        help="create the environment(s) from their committed lockfiles instead "
        "of solving the yaml, which reproduces the exact builds",
    )
    ap.add_argument(
        "--log-dir",
        default=None,
        help="where to write per-env build logs (default: a temp directory)",
    )
    args = ap.parse_args(argv)
    # `--force` is also a global flag, which the CLI strips before this parser sees it, so check
    # both.
    force = args.force or runner.force

    settings = load_settings(args.config)
    set_configured_env_manager(settings.env_manager)
    if args.binners:
        chosen = [name.strip() for name in args.binners.replace(",", " ").split() if name.strip()]
        unknown = [name for name in chosen if name not in NEURAL_BINNERS]
        if unknown:
            print(
                "Unknown learned binner(s): %s\nKnown: %s"
                % (", ".join(unknown), ", ".join(NEURAL_BINNERS))
            )
            return 1
        settings.neural_binners = chosen
    # --all iterates env names, not modules, because several modules share an env.
    if args.all:
        modules = [env.removeprefix("metalite-") for env in sorted(known_envs())]
    elif args.modules:
        modules = args.modules
    else:
        # No names: what [install] says this machine needs, the same set `quickstart` builds.
        modules = [env.removeprefix("metalite-") for env in _default_envs(settings)]

    if args.lock:
        # Locking reads existing environments; it does not need mamba bootstrapped.
        rc = 0
        for module in modules:
            env = _resolve_or_explain(module)
            if env is None:
                rc = 1
                continue
            if not conda_env_exists(env):
                print("%s does not exist yet; create it before locking it." % env)
                rc = 1
                continue
            # Named after the env, not the name typed, so `--lock binning` and `--lock bins` write
            # the same file that --from-lock reads.
            path = write_lockfile(_env_spec(env, settings.neural_backend), env)
            if path:
                print("wrote %s" % path)
            else:
                print("could not lock %s (is conda on PATH?)" % env)
                rc = 1
        return rc

    manager = ensure_env_manager()
    if manager is None:
        return 1
    global _ACTIVE_MANAGER
    _ACTIVE_MANAGER = manager

    rc = 0
    todo = []
    # Envs already handled in this run, whether queued or skipped as existing, so a shared env is
    # reported once.
    seen_envs = set()
    for module in modules:
        env = _resolve_or_explain(module)
        if env is None:
            rc = 1
            continue
        yaml = _spec_yaml(env, settings)
        if not os.path.isfile(yaml):
            print("No env file for module '%s' (%s); skipping." % (module, yaml))
            rc = 1
            continue
        if env in seen_envs:
            # Modules sharing an env; building it twice at once would write one prefix twice.
            print("%s is already covered by this run; skipping (%s shares it)." % (env, module))
            continue
        seen_envs.add(env)
        if conda_env_exists(env) and not force:
            # Print the prefix: `conda_env_exists` searches every conda installation on the
            # machine, so the existing env may belong to a different conda.
            where = env_prefix(env)
            print(
                "%s already exists at %s; skipping (use --force to recreate)."
                % (env, where or "a location conda did not report")
            )
            if where and not prefix_in_active_root(where):
                print(
                    "    note: that prefix is not under the conda installation on your PATH, so "
                    "this environment was built by a different conda."
                )
            continue
        lock = None
        if args.from_lock:
            candidate = lock_path(_env_spec(env, settings.neural_backend))
            if os.path.isfile(candidate):
                lock = candidate
            else:
                print(
                    "No %s lockfile for %s; solving %s instead, so the builds may differ."
                    % (lock_platform(), env, os.path.basename(yaml))
                )
        todo.append((module, env, yaml, lock))
    if any(env == "metalite-nn" for _m, env, _y, _l in todo):
        print("  learned binners for metalite-nn: %s" % ", ".join(neural_binners(settings)))

    if todo and runner.dry_run:
        # The global --dry-run prints the commands without running them.
        for _module, env, yaml, lock in todo:
            for cmd in _env_create_steps(env, yaml, lock, force):
                print("[dry-run] %s" % " ".join(cmd))
        return rc

    if not todo:
        print("Nothing to create.")
    else:
        log_dir = args.log_dir or tempfile.mkdtemp(prefix="metalite-install-env-")
        os.makedirs(log_dir, exist_ok=True)
        workers = max(1, min(args.threads, len(todo)))
        print(
            "Creating %d environment(s) with %d worker(s). Logs: %s\n"
            % (len(todo), workers, log_dir)
        )
        for module, env, _yaml, _lock in todo:
            print("  queued  %s  (%s)" % (env, module))
        print()

        total = len(todo)
        #: Envs whose build has started and not finished, for the line printed after each one ends.
        building: List[str] = []
        building_lock = threading.Lock()

        def build(
            position: int,
            module: str,
            env: str,
            yaml: str,
            lock: Optional[str],
            rebuild: bool = False,
        ) -> Tuple[str, bool, str]:
            """Create one env, printing when it starts and how long it took.

            Solver output goes to the per-env log, and this step can be long (29 minutes for eleven
            environments), so start and finish lines show progress. Each line names its env, since
            workers interleave. Output is flushed because stdout is often a pipe (`tee`, `nohup`,
            CI).
            """
            print("  [%d/%d] %-22s solving..." % (position, total, env), flush=True)
            started = time.time()
            with building_lock:
                building.append(env)
            try:
                result = _create_one(module, env, yaml, force or rebuild, log_dir, lock)
            finally:
                with building_lock:
                    building.remove(env)
            _m, ok, log = result
            if ok:
                print(
                    "  [%d/%d] %-22s done in %s"
                    % (position, total, env, format_duration(time.time() - started)),
                    flush=True,
                )
            else:
                print(
                    "  [%d/%d] %-22s FAILED after %s   -> %s"
                    % (position, total, env, format_duration(time.time() - started), log),
                    flush=True,
                )
            return result

        def attempt(position: int, module: str, env: str, yaml: str, lock, rebuild=False) -> bool:
            try:
                return build(position, module, env, yaml, lock, rebuild)[1]
            except Exception as exc:  # noqa: BLE001 - keep building the other envs
                # build() did not print a result line in this case, so print one here.
                print("  FAILED  %s   -> %s" % (env, exc))
                return False

        queue = list(enumerate(todo, start=1))
        failed = []
        if workers > 1 and len(queue) > 1:
            # Parallel mamba processes share one package cache. The first build runs alone so the
            # channel indexes are downloaded once, not written by several processes at once.
            position, (m, e, y, lk) = queue.pop(0)
            if not attempt(position, m, e, y, lk):
                failed.append((position, (m, e, y, lk)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(attempt, i, m, e, y, lk): (i, (m, e, y, lk))
                for i, (m, e, y, lk) in queue
            }
            for future in concurrent.futures.as_completed(futures):
                if not future.result():
                    failed.append(futures[future])
                with building_lock:
                    line = still_building_line(building, total)
                if line:
                    print(line, flush=True)

        if failed and workers > 1:
            # Concurrent downloads into the shared package cache can leave a truncated index or a
            # missing archive; the same env usually builds when retried on its own.
            print(
                "\nRetrying %d environment(s) one at a time; builds running in parallel can "
                "collide in conda's package cache." % len(failed)
            )
            retried = []
            for position, (m, e, y, lk) in sorted(failed):
                if not attempt(position, m, e, y, lk, rebuild=env_prefix(e) is not None):
                    retried.append((position, (m, e, y, lk)))
            failed = retried
        if failed:
            rc = 1

    if not args.no_test:
        # Verify only names that resolved; otherwise `doctor` reports an unknown name as a
        # missing env. Module names are passed as typed; anything else (such as a 2.0.x alias
        # like "bin_refinement-checkm2", which doctor does not know) is passed as the resolved
        # env's base name.
        verifiable = []
        for name in modules:
            env = _env_for(name)
            if not env:
                continue
            verifiable.append(name if name in MODULE_ENVS else env.removeprefix("metalite-"))
        if verifiable:
            from .doctor import main as test_main

            print("\nVerifying the environment(s)...")
            if test_main(verifiable + ["--tools-only"]) != 0:
                rc = 1
    return rc
