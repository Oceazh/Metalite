"""Memory and CPU limits come from the process's own cgroup, not just the mount root.

Slurm and container runtimes put the limit on a job/pod cgroup (or an ancestor), while the
cgroup mount root reports "max" (or the cgroup v1 sentinel) and ``SC_PHYS_PAGES`` reports the
host's RAM. Reading only ``/sys/fs/cgroup/memory.max`` measured a 100 GB container on a 1 TB
host as 1 TB, sized QuickBin's Java heap at 645 GB, and the JVM then died at startup against
the 100 GB limit.
"""

from __future__ import annotations

import pytest

from metalite import limits

GIB = 1024**3
#: machine_memory_bytes as it was before conftest's autouse machine fixture replaced it.
_REAL_MACHINE_MEMORY = limits.machine_memory_bytes


@pytest.fixture
def cgroup(tmp_path, monkeypatch):
    """A private cgroup tree and /proc stand-ins. The host reports 1 TiB of RAM."""
    root = tmp_path / "sys" / "cgroup"
    (root / "unified").mkdir(parents=True)
    (root / "memory").mkdir()
    (root / "cpu").mkdir()
    proc = tmp_path / "proc"
    proc.mkdir()
    monkeypatch.setattr(limits, "_CGROUP_ROOT", str(root))
    monkeypatch.setattr(limits, "_PROC_CGROUP", str(proc / "cgroup"))
    monkeypatch.setattr(limits, "_PROC_MOUNTINFO", str(proc / "mountinfo"))
    monkeypatch.setattr(limits, "_physical_memory_bytes", lambda: 1024 * GIB)
    monkeypatch.setattr(limits, "machine_memory_bytes", _REAL_MACHINE_MEMORY)
    write_mountinfo(proc, root)
    return root, proc


def write_mountinfo(proc, root, v2=None, v1_memory=None, v1_cpu=None):
    """Write a mountinfo with cgroup v2 and v1 controller mounts under *root*."""
    lines = ["30 24 0:28 / %s rw,nosuid - tmpfs tmpfs rw" % root]
    if v2:
        lines.append("31 30 0:29 / %s rw,nosuid - cgroup2 cgroup2 rw,nsdelegate" % v2)
    if v1_memory:
        lines.append("32 30 0:30 / %s rw,nosuid - cgroup cgroup rw,memory" % v1_memory)
    if v1_cpu:
        lines.append("33 30 0:31 / %s rw,nosuid - cgroup cgroup rw,cpu,cpuacct" % v1_cpu)
    (proc / "mountinfo").write_text("\n".join(lines) + "\n")


@pytest.fixture
def hybrid(cgroup):
    """The common hybrid layout: v2 under unified/, v1 controllers beside it."""
    root, proc = cgroup
    write_mountinfo(proc, root, root / "unified", root / "memory", root / "cpu")
    return root, proc


def _leaf(root, rel, kind="unified"):
    path = root / kind / rel.strip("/")
    path.mkdir(parents=True, exist_ok=True)
    return path


# ── memory ───────────────────────────────────────────────────────────────────────────────


def test_a_cgroup_v2_leaf_limit_is_used(hybrid):
    root, proc = hybrid
    leaf = _leaf(root, "job_1/step_0")
    (leaf / "memory.max").write_text("%d\n" % (100 * GIB))
    (root / "unified" / "memory.max").write_text("max\n")
    (proc / "cgroup").write_text("0::/job_1/step_0\n")
    assert limits.machine_memory_bytes() == 100 * GIB


def test_a_cgroup_v1_leaf_limit_is_used(hybrid):
    root, proc = hybrid
    leaf = _leaf(root, "job_1/step_0", kind="memory")
    (leaf / "memory.limit_in_bytes").write_text("%d\n" % (100 * GIB))
    (root / "memory" / "memory.limit_in_bytes").write_text("9223372036854771712\n")
    (proc / "cgroup").write_text("13:memory:/job_1/step_0\n0::/job_1/step_0\n")
    assert limits.machine_memory_bytes() == 100 * GIB


def test_a_standard_cgroup_v2_mount_at_the_root_works(cgroup):
    """A plain container: cgroup2 is mounted at /sys/fs/cgroup and /proc/self/cgroup says /."""
    root, proc = cgroup
    write_mountinfo(proc, root, v2=root, v1_memory=root / "memory", v1_cpu=root / "cpu")
    (root / "memory.max").write_text("%d\n" % (100 * GIB))
    (proc / "cgroup").write_text("0::/\n")
    assert limits.machine_memory_bytes() == 100 * GIB


def test_the_smallest_limit_from_leaf_to_root_wins(hybrid):
    root, proc = hybrid
    leaf = _leaf(root, "job_1/step_0")
    (leaf / "memory.max").write_text("%d\n" % (100 * GIB))
    (root / "unified" / "job_1" / "memory.max").write_text("%d\n" % (64 * GIB))
    (root / "unified" / "memory.max").write_text("max\n")
    (proc / "cgroup").write_text("0::/job_1/step_0\n")
    assert limits.machine_memory_bytes() == 64 * GIB


def test_unlimited_markers_and_host_ram_are_ignored(hybrid):
    root, proc = hybrid
    leaf = _leaf(root, "job_1/step_0", kind="memory")
    (leaf / "memory.limit_in_bytes").write_text("9223372036854771712\n")
    (root / "memory" / "memory.limit_in_bytes").write_text("9223372036854771712\n")
    (root / "unified" / "memory.max").write_text("max\n")
    (proc / "cgroup").write_text("13:memory:/job_1/step_0\n0::/job_1/step_0\n")
    assert limits.machine_memory_bytes() == 1024 * GIB  # the host total


def test_a_limit_above_host_ram_does_not_raise_the_total(hybrid):
    root, proc = hybrid
    leaf = _leaf(root, "job_1")
    (leaf / "memory.max").write_text("%d\n" % (2048 * GIB))
    (proc / "cgroup").write_text("0::/job_1\n")
    assert limits.machine_memory_bytes() == 1024 * GIB


def test_the_old_root_level_files_still_work(cgroup):
    root, _proc = cgroup
    (root / "memory.max").write_text("%d\n" % (64 * GIB))
    assert limits.machine_memory_bytes() == 64 * GIB


def test_the_default_budget_and_an_explicit_ceiling_follow_the_cgroup_limit(hybrid):
    root, proc = hybrid
    leaf = _leaf(root, "job_1")
    (leaf / "memory.max").write_text("%d\n" % (100 * GIB))
    (proc / "cgroup").write_text("0::/job_1\n")
    assert limits.resolve().memory_gb == pytest.approx(80.0)
    assert limits.resolve(limits.LimitsConfig(max_memory_gb=100)).memory_gb == pytest.approx(100.0)
    assert limits.resolve(limits.LimitsConfig(max_memory_fraction=1.0)).memory_gb == pytest.approx(
        100.0
    )


# ── CPU ──────────────────────────────────────────────────────────────────────────────────


def test_cpu_quota_from_the_v2_leaf_cgroup(hybrid):
    root, proc = hybrid
    leaf = _leaf(root, "job_1/step_0")
    (leaf / "cpu.max").write_text("300000 100000\n")
    (root / "unified" / "cpu.max").write_text("max 100000\n")
    (proc / "cgroup").write_text("0::/job_1/step_0\n")
    assert limits._cgroup_cpu_quota() == 3


def test_cpu_quota_takes_the_strictest_ancestor(hybrid):
    root, proc = hybrid
    leaf = _leaf(root, "job_1/step_0")
    (leaf / "cpu.max").write_text("400000 100000\n")
    (root / "unified" / "job_1" / "cpu.max").write_text("200000 100000\n")
    (root / "unified" / "cpu.max").write_text("max 100000\n")
    (proc / "cgroup").write_text("0::/job_1/step_0\n")
    assert limits._cgroup_cpu_quota() == 2


def test_cpu_quota_from_a_v1_leaf_cgroup(hybrid):
    root, proc = hybrid
    leaf = _leaf(root, "job_1/step_0", kind="cpu")
    (leaf / "cpu.cfs_quota_us").write_text("250000\n")
    (leaf / "cpu.cfs_period_us").write_text("100000\n")
    (root / "cpu" / "cpu.cfs_quota_us").write_text("-1\n")
    (root / "cpu" / "cpu.cfs_period_us").write_text("100000\n")
    (proc / "cgroup").write_text("2:cpu,cpuacct:/job_1/step_0\n")
    assert limits._cgroup_cpu_quota() == 3  # 2.5 cores, rounded up


def test_no_finite_cpu_quota_returns_none(hybrid):
    root, proc = hybrid
    (root / "unified" / "cpu.max").write_text("max 100000\n")
    (root / "cpu" / "cpu.cfs_quota_us").write_text("-1\n")
    (root / "cpu" / "cpu.cfs_period_us").write_text("100000\n")
    (proc / "cgroup").write_text("0::/\n")
    assert limits._cgroup_cpu_quota() is None


def test_the_cgroup_tree_path_is_resolved_under_the_mount(hybrid):
    """The path in /proc/self/cgroup is relative to its mount, not to /sys/fs/cgroup."""
    root, proc = hybrid
    (proc / "cgroup").write_text("0::/job_1/step_0\n13:memory:/job_1/step_0\n")
    dirs = limits._cgroup_dirs("memory")
    assert str(root / "unified" / "job_1" / "step_0") in dirs
    assert str(root / "memory" / "job_1" / "step_0") in dirs
    assert str(root / "unified") in dirs
    assert str(root / "memory") in dirs


def test_mount_paths_with_spaces_are_unescaped(tmp_path, monkeypatch):
    root = tmp_path / "cg root"
    (root / "unified").mkdir(parents=True)
    proc = tmp_path / "proc"
    proc.mkdir()
    monkeypatch.setattr(limits, "_CGROUP_ROOT", str(root))
    monkeypatch.setattr(limits, "_PROC_CGROUP", str(proc / "cgroup"))
    monkeypatch.setattr(limits, "_PROC_MOUNTINFO", str(proc / "mountinfo"))
    monkeypatch.setattr(limits, "_physical_memory_bytes", lambda: 1024 * GIB)
    monkeypatch.setattr(limits, "machine_memory_bytes", _REAL_MACHINE_MEMORY)
    escaped = str(root).replace(" ", "\\040")
    (proc / "mountinfo").write_text(
        "31 30 0:29 / %s/unified rw,nosuid - cgroup2 cgroup2 rw,nsdelegate\n" % escaped
    )
    leaf = root / "unified" / "job_1"
    leaf.mkdir(parents=True)
    (leaf / "memory.max").write_text("%d\n" % (100 * GIB))
    (proc / "cgroup").write_text("0::/job_1\n")
    assert limits.machine_memory_bytes() == 100 * GIB
