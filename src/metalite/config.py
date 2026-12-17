"""Metalite configuration and environment preflight.

Configuration lives in a small TOML file (``metalite.toml``): database paths, a few
settings, and (optionally) overrides for any surfaced module constant. Resolution order
for the config file: an explicit ``--config`` path, then ``$METALITE_CONFIG``, then
``~/.metalite/config.toml``, then the packaged default. Values a user does not set fall
back to the in-code module defaults.

Also provides the preflight check, which reports missing tools, databases and conda envs before
a long run starts.
"""

from __future__ import annotations

import difflib
import os
import shutil
import subprocess
import sys
import tomllib as _toml
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from metalite.limits import LIMITS_KEYS, LimitsConfig, LimitsError, config_from_table, machine_gpus

# One conda env per workflow. Modules that run the same tools or run in sequence share an env, so
# the aligner/samtools stack is solved once. Every grouping below was solved against conda-forge +
# bioconda; CheckM2 is split from CheckM1 and GUNC because the solver found no common solution.
# Each envs/<name>.yaml describes its contents.
MODULE_ENVS: Dict[str, str] = {
    # One environment for the whole binning path: the classical and marker-based binners, the
    # aligners, SPAdes and GUNC. The learned binners are in metalite-nn and the default scorer in
    # metalite-checkm2; both are in OPTIONAL_ENVS.
    "binning": "metalite-core",
    "bin_refinement": "metalite-core",
    "reassemble_bins": "metalite-core",
}

#: Every env a full install builds, each listed once. Iterate this, not MODULE_ENVS, when building
#: or checking envs.
ALL_MODULE_ENVS = sorted(set(MODULE_ENVS.values()))

# Envs kept separate from the module envs, with the reason for each. Most are opt-in; the ones in
# DEFAULT_OPTIONAL_ENVS are used by a default run.
OPTIONAL_ENVS: Dict[str, str] = {
    # CheckM2 has no common solution with GUNC. It is the default bin scorer, so it is in
    # DEFAULT_OPTIONAL_ENVS.
    "checkm2": "metalite-checkm2",
    # The three pytorch-based binners share one environment. Its contents depend on the pytorch
    # build (see [install] neural_backend), not its name: `metalite-nn` is CPU or CUDA.
    "semibin2": "metalite-nn",
    "vamb": "metalite-nn",
    "comebin": "metalite-nn",
}

#: OPTIONAL_ENVS keys that a default run uses, and the modules whose default run uses each:
#: bin_refinement and reassemble_bins score bins with CheckM2. `quickstart` builds
#: these with those modules, and `doctor` counts a missing one as a failure. (The learned binners of
#: the default binning tier are added by quickstart from binning.DEFAULT_PRESET.)
DEFAULT_OPTIONAL_ENVS: Dict[str, Tuple[str, ...]] = {
    "checkm2": ("bin_refinement", "reassemble_bins"),
}

# Tools that live in an OPTIONAL_ENVS env, keyed like OPTIONAL_ENVS. `doctor` probes each tool
# inside the env that holds it, so these must not be listed under the module's own env.
OPTIONAL_ENV_TOOLS: Dict[str, List[str]] = {
    "checkm2": ["checkm2"],
    # The learned binners share one env, so every key probes all three and a partly built env
    # reports as broken. "SemiBin2" is the only entry point the 2.5.0 package installs. COMEBin's
    # entry point is the bash script run_comebin.sh; there is no "comebin" executable.
    "semibin2": ["SemiBin2", "vamb", "run_comebin.sh"],
    "vamb": ["SemiBin2", "vamb", "run_comebin.sh"],
    "comebin": ["SemiBin2", "vamb", "run_comebin.sh"],
}

# OPTIONAL_ENVS_BY_MODULE and OPTIONAL_TOOLS_BY_MODULE below re-key the two tables above by env
# base name, which is what a user types at `install-env` and `doctor`. Without them `doctor`
# reported an opt-in env as "0/0 tools OK" without probing it.
#: The module whose flag selects each opt-in env. Listed explicitly because the env names no
#: longer encode the module.
OPTIONAL_ENV_OWNERS: Dict[str, Optional[str]] = {
    "checkm2": "bin_refinement",
    "semibin2": "binning",
    "vamb": "binning",
    "comebin": "binning",
}

OPTIONAL_ENVS_BY_MODULE: Dict[str, str] = {
    name[len("metalite-") :]: name for name in OPTIONAL_ENVS.values()
}
OPTIONAL_TOOLS_BY_MODULE: Dict[str, List[str]] = {
    OPTIONAL_ENVS[flag][len("metalite-") :]: tools
    for flag, tools in OPTIONAL_ENV_TOOLS.items()
    if flag in OPTIONAL_ENVS
}

#: COMEBin's executable. It is an opt-in learned binner: its conda package depends on
#: checkm-genome, whose post-link downloads about 1.4 GB of CheckM1 data during the solve.
COMEBIN_TOOL = "run_comebin.sh"


def neural_backend(settings: Settings) -> str:
    """``"cpu"`` or ``"cuda"``: which nn build ``[install] neural_backend`` selects here."""
    return "cuda" if neural_spec(settings.neural_backend) == "nn-cuda" else "cpu"


def optional_env_tools(env_base: str, settings: Settings) -> List[str]:
    """Tools to probe in an optional env on this machine.

    ``metalite-nn`` holds only the learned binners selected for it (``[install] neural_binners``),
    so the probe list is the executables of that selection.
    """
    if env_base == "nn":
        return neural_tool_names(settings)
    return list(OPTIONAL_TOOLS_BY_MODULE.get(env_base, []))


# External tools each module invokes (used by the preflight check).
MODULE_TOOLS: Dict[str, List[str]] = {
    # bowtie2 is not used: in the aligner benchmark it cost as much as bwa and agreed with it less
    # well than minimap2.
    "binning": [
        "metabat2",
        "run_MaxBin.pl",
        "concoct",
        "quickbin.sh",
        "minimap2",
        "bwa",
        "bwa-mem2",
        "samtools",
    ],
    # GUNC runs by default unless --skip-gunc; DAS Tool is an alternative consolidator.
    "bin_refinement": ["gunc"],
    "reassemble_bins": ["spades.py", "bwa", "samtools", "minimap2"],
}

# Database keys and which module(s) use them.
DB_KEYS = {
    "CHECKM2DB": "bin_refinement / reassemble_bins (CheckM2 DIAMOND reference database)",
    "GUNC_DB": "bin_refinement (GUNC reference database, unless --skip-gunc)",
}

# Databases only an opt-in code path needs. `metalite check` counts an absent one as a failure
# only when that path was requested.
OPTIONAL_DB_KEYS = {
    "GUNC_DB",
}

#: Database keys whose values are files, not directories. Both GUNC_DB and CHECKM2DB
#: point directly to their respective DIAMOND ``.dmnd`` database files.
FILE_DB_KEYS = {"GUNC_DB", "CHECKM2DB"}


@dataclass(frozen=True)
class DbNeed:
    """One database a module reads, and the flags that decide whether it is needed.

    A need with neither *when* nor *skip* is required: the module cannot run without it. *when*
    names the flag that turns the need on (``--run-checkm``); *skip* names the flags that let the module
    run without it (``--skip-gunc``). *path_flag* passes the path on the command line instead of
    the config. *fallback* is a key the module uses when this one is unset. *warn_only* means the
    module warns and carries on when the key is unset; *note* says what it does then.
    """

    key: str
    when: str = ""
    skip: Tuple[str, ...] = ()
    path_flag: str = ""
    fallback: str = ""
    warn_only: bool = False
    note: str = ""


#: Databases each module reads, with the flags that make each one needed or not. `check`, `doctor`
#: and `batch`'s preflight read this table. A module that is absent reads no database.
MODULE_DB_NEEDS: Dict[str, Tuple[DbNeed, ...]] = {
    "bin_refinement": (
        # Required: CheckM2 is the only scorer, and there is no fallback to a second tool.
        DbNeed("CHECKM2DB", skip=("--skip-checkm",)),
        DbNeed("GUNC_DB", skip=("--skip-gunc",)),
    ),
    "reassemble_bins": (DbNeed("CHECKM2DB", skip=("--skip-checkm",)),),
    "binning": (DbNeed("CHECKM2DB", when="--run-checkm"),),
}

#: Config key -> the environment variable its tool reads. The runner sets these in every tool's
#: environment from the loaded config, so a rebuilt conda env (which drops ``conda env config
#: vars``) still sees them. The config value replaces one already set in the user's shell, because
#: the config is what `check` and `doctor` report.
DB_ENV_VARS: Dict[str, str] = {
    "CHECKM2DB": "CHECKM2DB",
}


class ConfigError(Exception):
    """The config file cannot be used as written."""


@dataclass
class Settings:
    databases: Dict[str, str] = field(default_factory=dict)
    #: The per-module default thread count, or None when unset, in which case the ``[limits]``
    #: budget applies. None (not 1) keeps "unset" distinct from "one thread".
    threads: Optional[int] = None
    use_conda_envs: bool = True
    #: Path to the mamba or conda executable, for when neither is on PATH (a non-login shell or a
    #: batch job). Empty means PATH, $MAMBA_EXE, $CONDA_EXE and the usual install locations.
    env_manager: str = ""
    #: Where modules put temporary space. Empty means inside the run's output directory. On a
    #: cluster /tmp is often small and node-local, and metaSPAdes intermediates can reach hundreds
    #: of GB. See metalite.scratch.
    scratch_dir: str = ""
    #: Where bin scores are kept between runs (see metalite.scorecache). None means unset, and
    #: the default under ~/.metalite applies; an empty string turns the shared cache off.
    score_cache_dir: Optional[str] = None
    #: Set true to skip the pre-flight disk-space estimate.
    skip_space_check: bool = False
    #: Set true to make a failed disk-space estimate stop the run instead of warning. Useful on
    #: shared filesystems.
    strict_space_check: bool = False
    #: Seconds of silence before a step prints a progress heartbeat; 0 turns heartbeats off. None
    #: means unset, and :data:`metalite.logfilter.HEARTBEAT_SECONDS` applies.
    heartbeat_seconds: Optional[float] = None
    #: How long a step must run before a low CPU-utilisation warning, and the fraction of its thread
    #: grant below which it warns. 0 seconds turns the warning off. None means the default in
    #: :mod:`metalite.usage`.
    low_utilisation_after_seconds: Optional[float] = None
    low_utilisation_fraction: Optional[float] = None
    #: The run's resource budget: threads, memory, disk ceiling, GPUs. ``threads`` is capped to
    #: it, and `batch` divides it among concurrent samples. See metalite.limits.
    limits: LimitsConfig = field(default_factory=LimitsConfig)
    overrides: Dict[str, Dict[str, object]] = field(default_factory=dict)
    #: ``[install] neural``: build the pytorch environment.
    install_neural: bool = True
    #: ``[install] checkm2``: build the CheckM2 environment.
    install_checkm2: bool = True
    #: ``[install] neural_backend``: which pytorch spec ``metalite-nn`` is built from.
    neural_backend: str = "auto"
    #: ``[install] neural_binners``: learned binners to install; empty means the backend default.
    neural_binners: List[str] = field(default_factory=list)

    def db(self, key: str) -> str:
        return self.databases.get(key, "")

    def module_override(self, module: str) -> Dict[str, object]:
        return self.overrides.get(module, {})


def find_config(explicit: Optional[str] = None) -> Optional[str]:
    """Locate the metalite.toml to use, or None if only in-code defaults apply."""
    candidates = [
        explicit,
        os.environ.get("METALITE_CONFIG"),
        os.path.expanduser("~/.metalite/config.toml"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


#: The keys ``[settings]`` understands. Any other key is reported as an error.
SETTINGS_KEYS = {
    "threads": "default thread count for every module",
    "use_conda_envs": "run tools inside the metalite-* conda envs (true) or off PATH (false)",
    "scratch_dir": "where modules put temporary space",
    "env_manager": "path to the conda/mamba executable to use and find envs with (default: "
    "the running Metalite's conda root, else PATH)",
    "score_cache_dir": "where bin scores are kept between runs (empty to turn this off)",
    "skip_space_check": "skip the pre-flight disk-space estimate",
    "strict_space_check": "let a failed disk-space estimate stop the run, not just warn",
    "heartbeat_seconds": "seconds of silence before a step says it is still running (0 for never)",
    "low_utilisation_after_seconds": "how long a step must run before its core usage is worth "
    "warning about (0 for never)",
    "low_utilisation_fraction": "the share of its thread grant a step has to keep busy to avoid "
    "that warning",
}

#: The top-level tables a config may contain.
CONFIG_TABLES = {
    "settings": "global defaults - see SETTINGS_KEYS",
    "databases": "database paths - see DB_KEYS",
    "limits": "the run's resource budget - see metalite.limits.LIMITS_KEYS",
    "modules": "per-module option overrides, e.g. [modules.binning]",
    "install": "which optional conda environments to build - see INSTALL_KEYS",
}

#: The keys ``[install]`` understands: which optional environments `install-env` and `quickstart`
#: build, and which pytorch build the neural one gets. The core environment is always built.
INSTALL_KEYS = {
    "neural": "build metalite-nn, the environment for the learned binners (true)",
    "checkm2": "build metalite-checkm2, the default bin scorer (true)",
    "neural_backend": "'auto' (CUDA on a machine with a GPU), 'cpu' or 'cuda': which pytorch spec "
    "metalite-nn is built from",
    "neural_binners": "learned binners to install in metalite-nn: any of semibin, vamb, comebin. "
    "Default: semibin (CPU build) or all three (CUDA build)",
}

#: Accepted ``[install] neural_backend`` values.
NEURAL_BACKENDS = ("auto", "cpu", "cuda")

#: The learned binners ``metalite-nn`` can hold, and the conda dependency each one adds.
#: They are opt-in: the CPU build installs SemiBin2 only (VAMB and, more importantly, COMEBin
#: would be extra), the CUDA build installs all three.
NEURAL_BINNERS: Tuple[str, ...] = ("semibin", "vamb", "comebin")
NEURAL_BINNER_DEPS: Dict[str, Tuple[str, ...]] = {
    # bioconda package names: `semibin`, `vamb` and `comebin` (not "combebin").
    "semibin": ("semibin >=2.6",),
    "vamb": ("vamb >=4.1",),
    "comebin": ("comebin >=1.1.0",),
}

#: The executable each learned binner installs, for `doctor`/`check`.
NEURAL_BINNER_TOOLS: Dict[str, str] = {
    "semibin": "SemiBin2",
    "vamb": "vamb",
    "comebin": COMEBIN_TOOL,
}


def neural_spec(backend: str = "auto") -> str:
    """The yaml basename that builds ``metalite-nn``: ``nn-cpu`` or ``nn-cuda``.

    ``auto`` picks the CUDA build on a machine with a visible GPU, the CPU one otherwise. The
    environment is called ``metalite-nn`` either way, so no other name has to change.
    """
    if backend not in NEURAL_BACKENDS:
        backend = "auto"
    if backend == "auto":
        backend = "cuda" if machine_gpus() > 0 else "cpu"
    return "nn-cuda" if backend == "cuda" else "nn-cpu"


def default_neural_binners(settings: Settings) -> List[str]:
    """Learned binners a fresh nn env gets when ``[install] neural_binners`` is unset.

    SemiBin2 only on a CPU build: VAMB and (more importantly) COMEBin are opt-in there, because
    COMEBin's conda package pulls ~1.4 GB of CheckM1 data during the solve. A CUDA build gets all
    three, since it exists to train the learned binners.
    """
    if neural_backend(settings) == "cuda":
        return list(NEURAL_BINNERS)
    return ["semibin"]


def neural_binners(settings: Settings) -> List[str]:
    """The learned binners selected for the nn env, in canonical order."""
    chosen = settings.neural_binners or default_neural_binners(settings)
    return [binner for binner in NEURAL_BINNERS if binner in chosen]


def neural_deps(settings: Settings) -> List[str]:
    """The conda dependency lines the selected learned binners add to the nn spec."""
    deps: List[str] = []
    for binner in neural_binners(settings):
        deps.extend(NEURAL_BINNER_DEPS[binner])
    return deps


def neural_tool_names(settings: Settings) -> List[str]:
    """Executables ``doctor``/``check`` should find in the nn env for the selected binners."""
    return [NEURAL_BINNER_TOOLS[binner] for binner in neural_binners(settings)]


def _did_you_mean(name: str, known: Iterable[str]) -> str:
    """`` (did you mean 'x'?)`` for the closest known name, or "" if nothing is close."""
    matches = difflib.get_close_matches(name, list(known), n=1, cutoff=0.6)
    return " (did you mean %r?)" % matches[0] if matches else ""


#: Database keys that are recognised but no longer used, with what to use instead. They come from
#: older configs, so they produce a note and do not stop a run.
RETIRED_DB_KEYS: Dict[str, str] = {}


def check_config(data: Dict[str, Any], path: str = "") -> Tuple[List[str], List[str]]:
    """Check a parsed config. Returns ``(problems, notes)``.

    *problems* stop a run; *notes* are printed and ignored.

    * An unknown table, or an unknown ``[settings]`` or ``[limits]`` key, is a problem, reported
      with a did-you-mean suggestion. ``[limits]`` values are validated as well.
    * An unknown or retired ``[databases]`` key is a note. That table is open so that locally
      patched modules can add keys, and retired keys are harmless.

    All findings are returned together.
    """
    problems: List[str] = []
    notes: List[str] = []
    where = " in %s" % path if path else ""
    for table in data:
        if table not in CONFIG_TABLES:
            problems.append(
                "unknown table [%s]%s%s. Known tables: %s"
                % (table, where, _did_you_mean(table, CONFIG_TABLES), ", ".join(CONFIG_TABLES))
            )
    settings = data.get("settings")
    if isinstance(settings, dict):
        for key in settings:
            if key not in SETTINGS_KEYS:
                problems.append(
                    "unknown key 'settings.%s'%s%s. Known keys: %s"
                    % (key, where, _did_you_mean(key, SETTINGS_KEYS), ", ".join(SETTINGS_KEYS))
                )
    limits = data.get("limits")
    if isinstance(limits, dict):
        for key in limits:
            if key not in LIMITS_KEYS:
                problems.append(
                    "unknown key 'limits.%s'%s%s. Known keys: %s"
                    % (key, where, _did_you_mean(key, LIMITS_KEYS), ", ".join(LIMITS_KEYS))
                )
        try:
            config_from_table(limits)
        except LimitsError as exc:
            # The message names the key; put the file name in front of it.
            problems.append("%s%s" % (("%s: " % path) if path else "", exc))
    install = data.get("install")
    if isinstance(install, dict):
        for key in install:
            if key not in INSTALL_KEYS:
                problems.append(
                    "unknown key 'install.%s'%s%s. Known keys: %s"
                    % (key, where, _did_you_mean(key, INSTALL_KEYS), ", ".join(INSTALL_KEYS))
                )
        backend = install.get("neural_backend")
        if backend is not None and backend not in NEURAL_BACKENDS:
            problems.append(
                "install.neural_backend must be one of %s, got %r"
                % (", ".join(NEURAL_BACKENDS), backend)
            )
        chosen = install.get("neural_binners")
        if chosen is not None:
            if not isinstance(chosen, list) or not all(isinstance(b, str) for b in chosen):
                problems.append(
                    "install.neural_binners must be a list of names, e.g. " '["semibin", "vamb"]'
                )
            else:
                unknown = [b for b in chosen if b not in NEURAL_BINNERS]
                if unknown:
                    problems.append(
                        "install.neural_binners: unknown %s. Known: %s"
                        % (", ".join(unknown), ", ".join(NEURAL_BINNERS))
                    )
    databases = data.get("databases")
    if isinstance(databases, dict):
        known = set(DB_KEYS) | OPTIONAL_DB_KEYS
        for key in databases:
            if key in known:
                continue
            if key in RETIRED_DB_KEYS:
                notes.append(
                    "%r%s is no longer used: %s. You can delete the line."
                    % (key, where, RETIRED_DB_KEYS[key])
                )
                continue
            suggestion = _did_you_mean(key, known)
            if suggestion:  # close to a real key, so probably a typo rather than a custom key
                notes.append(
                    "%r%s is not a database key Metalite reads%s - it will be ignored."
                    % (key, where, suggestion)
                )
    return problems, notes


def load_settings(explicit: Optional[str] = None, strict: bool = True) -> Settings:
    """Load Settings from the resolved config file (or defaults if none found).

    With *strict* (the default), unknown tables or ``[settings]`` keys raise ConfigError. Pass
    ``strict=False`` to load the config anyway.
    """
    path = find_config(explicit)
    if not path:
        return Settings()
    with open(path, "rb") as fh:
        data = _toml.load(fh)
    problems, notes = check_config(data, path)
    for note in notes:
        # Notes are printed once and do not fail the load.
        print("NOTE: %s" % note, file=sys.stderr)
    if problems and strict:
        raise ConfigError(
            "\n".join(
                ["%d problem(s) in your Metalite config:" % len(problems)]
                + ["  - " + p for p in problems]
            )
        )
    try:
        limits = config_from_table(dict(data.get("limits", {})))
    except LimitsError:
        # Only reachable with strict=False, after the problem was reported. Use the conservative
        # default budget.
        limits = LimitsConfig()
    configured_threads = data.get("settings", {}).get("threads")
    settings_table = data.get("settings", {})

    def optional_float(key: str) -> Optional[float]:
        """A numeric setting, or None when it is absent.

        0 turns these settings off, so an absent key stays None and the in-code default applies.
        """
        value = settings_table.get(key)
        return None if value is None else float(value)

    return Settings(
        databases=dict(data.get("databases", {})),
        threads=int(configured_threads) if configured_threads is not None else None,
        use_conda_envs=bool(data.get("settings", {}).get("use_conda_envs", True)),
        scratch_dir=str(data.get("settings", {}).get("scratch_dir", "") or ""),
        env_manager=str(settings_table.get("env_manager", "") or ""),
        score_cache_dir=(
            None
            if settings_table.get("score_cache_dir") is None
            else str(settings_table.get("score_cache_dir"))
        ),
        skip_space_check=bool(data.get("settings", {}).get("skip_space_check", False)),
        strict_space_check=bool(data.get("settings", {}).get("strict_space_check", False)),
        heartbeat_seconds=optional_float("heartbeat_seconds"),
        low_utilisation_after_seconds=optional_float("low_utilisation_after_seconds"),
        low_utilisation_fraction=optional_float("low_utilisation_fraction"),
        limits=limits,
        overrides={k: dict(v) for k, v in data.get("modules", {}).items()},
        install_neural=bool(data.get("install", {}).get("neural", True)),
        install_checkm2=bool(data.get("install", {}).get("checkm2", True)),
        neural_backend=str(data.get("install", {}).get("neural_backend", "auto")),
        neural_binners=list(data.get("install", {}).get("neural_binners") or []),
    )


def _running_conda_env_prefix() -> Optional[str]:
    """``sys.prefix`` when Metalite's Python runs from a conda env, else None.

    A plain virtualenv has no ``conda-meta``, so a pip-only install does not claim to own a
    conda root.
    """
    prefix = os.path.normpath(os.path.abspath(sys.prefix))
    if os.path.isdir(os.path.join(prefix, "conda-meta")):
        return prefix
    return None


def running_conda_root() -> Optional[str]:
    """The conda root that holds the environment running Metalite, or None.

    ``metalite install-env`` builds the tool environments beside the Metalite environment, so
    this root's ``envs`` directory is the first place :func:`env_dirs` looks. A shared Metalite
    then finds ``metalite-core`` for every user, whatever conda is on that user's PATH.
    """
    prefix = _running_conda_env_prefix()
    if not prefix:
        return None
    parent = os.path.dirname(prefix)
    if os.path.basename(parent) == "envs":
        return os.path.dirname(parent)
    if os.path.isdir(os.path.join(prefix, "envs")):
        return prefix  # running from the base env: it is the root
    return None


def _running_envs_dirs() -> List[str]:
    """Directories of envs beside the running Metalite, known without asking conda."""
    prefix = _running_conda_env_prefix()
    if not prefix:
        return []
    parent = os.path.dirname(prefix)
    if os.path.basename(parent) == "envs":
        return [parent]
    if os.path.isdir(os.path.join(prefix, "envs")):
        return [os.path.join(prefix, "envs")]
    # A `--prefix` env: sibling tool envs may sit in the same directory of envs.
    return [parent]


def conda_root_of_manager(exe: str) -> Optional[str]:
    """The conda root a manager executable belongs to (``<root>/bin/conda``), or None."""
    if not exe:
        return None
    path = shutil.which(exe) if os.sep not in exe else exe
    if not path:
        return None
    path = os.path.normpath(os.path.abspath(os.path.expanduser(path)))
    parent = os.path.dirname(path)
    if os.path.basename(parent) not in ("bin", "condabin"):
        return None
    root = os.path.dirname(parent)
    if os.path.isdir(os.path.join(root, "conda-meta")) or os.path.isdir(os.path.join(root, "envs")):
        return root
    return None


def conda_root_of_prefix(prefix: str) -> Optional[str]:
    """The conda root of a named env prefix (``<root>/envs/<name>``), or None."""
    normalized = os.path.normpath(os.path.abspath(os.path.expanduser(prefix)))
    parent = os.path.dirname(normalized)
    if os.path.basename(parent) == "envs":
        return os.path.dirname(parent)
    return None


def _manager_candidates() -> List[str]:
    """Conda-family managers to ask about environments, most relevant first.

    The manager of the conda root running Metalite comes first: it owns the tool environments,
    so a shared install does not depend on the caller's own conda being on PATH or installed.
    Then the explicitly configured manager and ``$MAMBA_EXE``/``$CONDA_EXE`` (which the runner
    honours too), then whatever conda/mamba/micromamba is on PATH. Duplicates are dropped.
    """
    from .command import _configured_env_manager

    candidates: List[str] = []
    root = running_conda_root()
    if root:
        for sub in ("bin/mamba", "bin/conda", "condabin/conda", "condabin/mamba"):
            candidates.append(os.path.join(root, sub))
    for explicit in (_configured_env_manager, os.environ.get("MAMBA_EXE", "")):
        if explicit:
            candidates.append(explicit)
    if os.environ.get("CONDA_EXE", ""):
        candidates.append(os.environ["CONDA_EXE"])
    for prog in ("conda", "mamba", "micromamba"):
        found = shutil.which(prog)
        if found:
            candidates.append(found)
    seen: Set[str] = set()
    unique: List[str] = []
    for candidate in candidates:
        key = os.path.normpath(candidate)
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    return unique


def _known_env_dirs() -> List[str]:
    """Environment directories implied by what is running and where managers live.

    Paths only: no conda subprocess. These cover the usual layout (``<root>/envs/<name>``), so
    the per-command prefix lookup is cheap and works for another user's shared install.
    """
    dirs: List[str] = list(_running_envs_dirs())
    for exe in _manager_candidates():
        root = conda_root_of_manager(exe)
        if root:
            dirs.append(os.path.join(root, "envs"))
    for var in ("MAMBA_ROOT_PREFIX", "CONDA_ROOT"):
        value = os.environ.get(var, "")
        if value:
            dirs.append(os.path.join(os.path.normpath(os.path.expanduser(value)), "envs"))
    prefix = os.environ.get("CONDA_PREFIX", "")
    if prefix:
        normalized = os.path.normpath(prefix)
        dirs.append(os.path.join(normalized, "envs"))
        if os.path.basename(os.path.dirname(normalized)) == "envs":
            dirs.append(os.path.dirname(normalized))
    seen: Set[str] = set()
    unique: List[str] = []
    for d in dirs:
        if d not in seen:
            seen.add(d)
            unique.append(d)
    return unique


def env_dirs() -> List[str]:
    """Directories conda/mamba keep environments in, most authoritative first.

    The conda root holding the running Metalite comes first (no subprocess needed), then the
    roots of the managers Metalite may use, then whatever ``conda env list`` reports, because
    envs can live anywhere ``envs_dirs`` points. The default install locations are added only
    when no env manager answered; adding them otherwise can pick up envs from a second conda
    installation that the manager cannot enter.
    """
    dirs = _known_env_dirs()
    candidates = _manager_candidates()
    listed = False
    for exe in candidates:
        try:
            out = subprocess.run(
                [exe, "env", "list"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if getattr(out, "returncode", 0) not in (0, None):
            continue
        listed = True
        for line in (out.stdout or "").splitlines():
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            path = line.replace("*", " ").split()[-1]
            if not os.path.isdir(path):
                continue
            parent = os.path.dirname(path)
            if os.path.basename(parent) == "envs":
                # A named env under a conda root: its parent is a directory of envs.
                dirs.append(parent)
            else:
                # Either the base env (the root itself) or an env made with `--prefix`.
                # A prefix env outside `envs` is found by name through `listed_env_prefixes`.
                dirs.append(os.path.join(path, "envs"))
        break

    if not listed:
        # No env manager answered: fall back to the default install locations.
        for guess in (
            "~/miniforge3/envs",
            "~/miniconda3/envs",
            "~/mambaforge/envs",
            "~/anaconda3/envs",
            "~/micromamba/envs",
        ):
            dirs.append(os.path.expanduser(guess))

    seen = set()
    unique: List[str] = []
    for d in dirs:
        if d not in seen:
            seen.add(d)
            unique.append(d)
    return unique


#: Environment names from Metalite 2.0.x, which had one env per tool. They are mapped to the
#: current envs because the 2.0.x documentation and error messages use them.
LEGACY_ENV_ALIASES: Dict[str, str] = {
    "bin_refinement-checkm2": "metalite-checkm2",
    "bin_refinement-gunc": "metalite-core",
    "bin_refinement-dastool": "metalite-core",
    "binning-semibin2": "metalite-nn",
    "binning-vamb": "metalite-nn",
    "binning-comebin": "metalite-nn",
    # Environment names from the five-env layout.
    "metawrap2-bins": "metalite-core",
    "metawrap2-reads": "metalite-core",
    "metawrap2-binqc": "metalite-core",
    "metawrap2-learned": "metalite-nn",
    # Bare base names from the five-env layout, which users type at install-env.
    "bins": "metalite-core",
    "reads": "metalite-core",
    "binqc": "metalite-core",
    "learned": "metalite-nn",
}


def legacy_module_for(name: str) -> Optional[str]:
    """The module a 2.0.x env name belonged to, when that module still exists.

    The 2.0.x names are ``<module>-<tool>`` (``bin_refinement-checkm2``), so the module is the
    part before the first dash. `check` and `doctor` use it to find the module's tools and
    databases.
    """
    if name not in LEGACY_ENV_ALIASES:
        return None
    module = name.split("-", 1)[0]
    return module if module in MODULE_ENVS else None


#: ENV_REGISTRIES (below) lists every registry that maps a name onto a conda env:
#:
#: * ``MODULE_ENVS`` is keyed by module (``binning``).
#: * ``OPTIONAL_ENVS`` is keyed by tool (``semibin2``, ``vamb``, ``comebin``) and is
#:   what ``optional_env_for`` reads at run time.
#: * ``OPTIONAL_ENVS_BY_MODULE`` is keyed by env base name (``nn``, ``checkm2``).
#: * ``LEGACY_ENV_ALIASES`` is keyed by the 2.0.x per-tool env name.
#:
#: The keys of ``OPTIONAL_ENVS`` and ``OPTIONAL_ENVS_BY_MODULE`` differ (``semibin2`` is only in
#: the first), so name resolution must read all of them.
def tools_for_name(name: str) -> List[str]:
    """The executables to verify when a user asks about *name*.

    A module's tools come from MODULE_TOOLS; a tool or opt-in env's come from OPTIONAL_ENV_TOOLS; a
    2.0.x alias defers to the module it belonged to. Empty only when nothing is known to check,
    which the caller should report as such rather than as success.
    """
    if name in MODULE_TOOLS:
        return list(MODULE_TOOLS[name])
    if name in OPTIONAL_ENV_TOOLS:
        return list(OPTIONAL_ENV_TOOLS[name])
    if name in OPTIONAL_TOOLS_BY_MODULE:
        return list(OPTIONAL_TOOLS_BY_MODULE[name])
    module = legacy_module_for(name)
    if module:
        return list(MODULE_TOOLS.get(module, []))

    # An env base name ("core", "nn", "checkm2"): return the union of tools over
    # every module that uses that env.
    env = resolve_env_name(name)
    if env:
        shared: List[str] = []
        for module, module_env in MODULE_ENVS.items():
            if module_env != env:
                continue
            for tool in MODULE_TOOLS.get(module, []):
                if tool not in shared:
                    shared.append(tool)
        if shared:
            return shared
    return []


#: Order is precedence: a module name wins over a tool name, which wins over an env base name,
#: which wins over a 2.0.x alias. Declared here, after all four dicts above exist.
ENV_REGISTRIES: Tuple[Mapping[str, str], ...] = (
    MODULE_ENVS,
    OPTIONAL_ENVS,
    OPTIONAL_ENVS_BY_MODULE,
    LEGACY_ENV_ALIASES,
)


def resolve_env_name(name: str) -> Optional[str]:
    """The conda env *name* refers to, or None if it refers to nothing.

    Accepted names:

    * a module - ``binning`` -> ``metalite-core``
    * a tool with its own env - ``semibin2`` -> ``metalite-nn``
    * an env's own base name - ``core`` -> ``metalite-core``
    * an opt-in env - ``nn`` -> ``metalite-nn``
    * a 2.0.x per-tool env name - ``bin_refinement-checkm2`` -> ``metalite-checkm2``

    Every command that maps a name to an env uses this, so all of them reject unknown names the
    same way.
    """
    for registry in ENV_REGISTRIES:
        found = registry.get(name)
        if found:
            return found
    prefixed = "metalite-%s" % name
    if prefixed in known_envs():
        return prefixed
    return None


def known_envs() -> Set[str]:
    """Every conda env name this package can create or use."""
    return {env for registry in ENV_REGISTRIES for env in registry.values()}


def installable_names() -> List[str]:
    """Every name the env commands accept, for an error message that can be acted on."""
    names = {key for registry in ENV_REGISTRIES for key in registry}
    names |= {env.removeprefix("metalite-") for env in known_envs()}
    return sorted(names)


def explain_unknown_name(name: str) -> List[str]:
    """Lines to print for a name that resolves to nothing, including a near-miss suggestion."""
    options = installable_names()
    lines = ["'%s' is not a module or an environment." % name]
    close = difflib.get_close_matches(name, options, n=1)
    if close:
        lines.append("Did you mean '%s'?" % close[0])
    lines.append("Known names: %s" % ", ".join(options))
    return lines


def listed_env_prefixes() -> Dict[str, str]:
    """Basename to prefix for every env the installed env manager lists.

    ``conda env list`` reports a prefix per env, and an env created with ``--prefix`` can sit in a
    directory that holds nothing else and is named anything at all. Such an env has no directory
    of envs to search, so it is matched on the last component of its own path, which is the name
    ``mamba env create --prefix .../metalite-core`` gives it. Envs whose basename collides keep
    the first the manager listed, which is the order :func:`env_dirs` prefers too.
    """
    found: Dict[str, str] = {}
    for exe in _manager_candidates():
        try:
            out = subprocess.run(
                [exe, "env", "list"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if getattr(out, "returncode", 0) not in (0, None):
            continue
        for line in (out.stdout or "").splitlines():
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            path = os.path.normpath(line.replace("*", " ").split()[-1])
            if not os.path.isdir(path):
                continue
            if os.path.isdir(os.path.join(path, "envs")):
                # A conda root, listed because its base env is one. Its directory name is not an
                # env name - conda calls that env `base` - so mapping it here would answer yes to
                # a name like `miniforge3`.
                continue
            found.setdefault(os.path.basename(path), path)
        if found:
            break
    return found


def conda_env_exists(env: str) -> bool:
    """True if a conda env named *env* exists, wherever the env manager keeps it.

    Two ways an env can be found, because conda offers two ways to make one. A named env lives in
    some directory of envs, which :func:`env_dirs` enumerates. An env made with ``--prefix`` lives
    wherever it was put and is listed by prefix, which :func:`listed_env_prefixes` matches by its
    last path component.

    The running Metalite's own conda root is searched first, so a shared Metalite finds the tool
    envs built beside it even when the invoking user's conda is elsewhere or absent. Beyond that
    this includes other conda installations the active managers report. An env outside the active
    root is usable only by prefix, so callers that run in it must use :func:`env_prefix` and
    ``-p <prefix>``; :meth:`metalite.command.CommandRunner.env_prefix` does that.
    """
    return env_prefix(env) is not None


def check_databases(settings: Settings) -> List[Tuple[str, str, bool, str]]:
    """Return (key, value, present, used_by) for each known database key.

    ``present`` means the configured path exists *and has the right kind*: the DIAMOND databases
    (``FILE_DB_KEYS``) are single files, so a directory of the right name is reported as missing
    rather than usable.
    """
    results = []
    for key, used_by in DB_KEYS.items():
        value = settings.db(key)
        if not value:
            present = False
        elif key in FILE_DB_KEYS:
            present = os.path.isfile(value)
        else:
            present = os.path.exists(value)
        results.append((key, value, present, used_by))
    return results


def env_prefix(env: str) -> Optional[str]:
    """Where a conda env lives, or None if it does not exist.

    The fast path checks directories implied by the running Metalite and the managers (no
    subprocess), so a per-command lookup costs nothing. Only when the env is not there does it
    ask the manager(s) for their envs_dirs; a `--prefix` env listed by a manager is the last
    fallback.
    """
    for directory in _known_env_dirs():
        candidate = os.path.join(directory, env)
        if os.path.isdir(candidate):
            return candidate
    for directory in env_dirs():
        candidate = os.path.join(directory, env)
        if os.path.isdir(candidate):
            return candidate
    return listed_env_prefixes().get(env)


def active_conda_root() -> Optional[str]:
    """The conda/mamba installation that ``-n <name>`` resolves names against, or None.

    ``MAMBA_ROOT_PREFIX`` and ``CONDA_ROOT`` name it outright; otherwise it is derived from
    ``CONDA_PREFIX``, the active env: ``<root>/envs/<name>`` for a named env, the root itself for
    base. Used to flag envs that belong to a different conda installation.
    """
    for var in ("MAMBA_ROOT_PREFIX", "CONDA_ROOT"):
        value = os.environ.get(var, "")
        if value:
            return os.path.normpath(os.path.expanduser(value))
    prefix = os.environ.get("CONDA_PREFIX", "")
    if not prefix:
        return None
    prefix = os.path.normpath(prefix)
    parent = os.path.dirname(prefix)
    if os.path.basename(parent) == "envs":
        return os.path.dirname(parent)
    return prefix


def prefix_in_active_root(prefix: str) -> bool:
    """Whether *prefix* lives under the active conda root, so that ``-n`` could have found it.

    True when there is no active root to compare against.
    """
    root = active_conda_root()
    if not root:
        return True
    prefix = os.path.normpath(prefix)
    return prefix == root or prefix.startswith(root + os.sep)


def tool_in_env(tool: str, env: str) -> Optional[bool]:
    """Whether *tool* is executable inside *env*, or None if the env does not exist.

    Looks for ``<prefix>/bin/<tool>`` instead of running ``mamba run -n env which``, which would
    cost one conda activation per tool.
    """
    prefix = env_prefix(env)
    if prefix is None:
        return None
    return os.access(os.path.join(prefix, "bin", tool), os.X_OK)


def check_tools(modules: List[str]) -> List[Tuple[str, str, bool]]:
    """Return (tool, module, reachable) for the tools used by the given modules.

    *reachable* means reachable the way the run will look for it: inside the module's conda env
    when envs are in use, on PATH otherwise. A missing env yields False with no PATH fallback,
    matching what the run does.
    """
    settings = load_settings()
    results = []
    seen = set()
    for module in modules:
        env = MODULE_ENVS.get(module) if settings.use_conda_envs else None
        for tool in MODULE_TOOLS.get(module, []):
            if (tool, module) in seen:
                continue
            seen.add((tool, module))
            if env:
                in_env = tool_in_env(tool, env)
                reachable = bool(in_env)
            else:
                reachable = shutil.which(tool) is not None
            results.append((tool, module, reachable))
    return results
