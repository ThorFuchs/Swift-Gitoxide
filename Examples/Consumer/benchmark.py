#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Measure validated release-consumer reads on disposable bare repositories."""

import argparse
from collections import defaultdict
from contextlib import contextmanager, suppress
import json
import math
import os
from pathlib import Path
import platform
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from generated_git import write_object
from object_cases import commit_data, tree_data


SIZES = (256, 4096, 10000, 100000)
MAIN = "refs/heads/main"
MIB = 1024 * 1024
PAGE_PATH = "wide/0000"
PAGE_SIZE = 32
DEEP = tuple(f"d{i:02}" for i in range(16))
REPEATED = b"repeated fixture payload\n"


@contextmanager
def time_budget(seconds):
    def expired(_signal, _frame):
        raise TimeoutError("benchmark exceeded its time budget")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def run_command(command, env):
    # File-backed output avoids pipe backpressure while wait4 measures this one child.
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        started = time.perf_counter_ns()
        child = subprocess.Popen(command, env=env, stdout=stdout, stderr=stderr, start_new_session=True)
        try:
            _, status, usage = os.wait4(child.pid, 0)
        except BaseException:
            with suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)
            _, status, _ = os.wait4(child.pid, 0)
            child.returncode = os.waitstatus_to_exitcode(status)
            raise
        elapsed = time.perf_counter_ns() - started
        child.returncode = os.waitstatus_to_exitcode(status)
        if child.returncode:
            stderr.seek(0)
            diagnostic = stderr.read(4096).decode(errors="replace").strip()
            raise RuntimeError(f"{Path(command[0]).name} exited with {child.returncode}: {diagnostic}")
        stdout.seek(0)
        rss_bytes = usage.ru_maxrss if sys.platform == "darwin" else usage.ru_maxrss * 1024
        return stdout.read(), elapsed, rss_bytes


def fixture_path(index, files):
    if index < files // 2:
        directory = ("wide", f"{index // 8192:04}")
    else:
        directory = ("deep", *DEEP, f"{(index - files // 2) // 512:04}")
    return (*directory, f"f{index:06}.txt")


def contents(index):
    return f"distinct fixture payload {index:06}\n".encode() if index % 2 else REPEATED


def populate(repo, files):
    repeated = write_object(repo, "blob", REPEATED)
    directories = defaultdict(list)
    for index in range(files):
        path = fixture_path(index, files)
        blob = write_object(repo, "blob", contents(index)) if index % 2 else repeated
        directories[path[:-1]].append((b"100644", path[-1].encode(), blob))
        for depth in range(len(path) - 1):
            directories.setdefault(path[:depth], [])

    for path in sorted(directories, key=len, reverse=True):
        oid = write_object(repo, "tree", tree_data(directories[path]))
        if path:
            directories[path[:-1]].append((b"40000", path[-1].encode(), oid))
        else:
            return write_object(repo, "commit", commit_data(oid, [], b"GX06 read fixture\n"))
    raise AssertionError("fixture has no root tree")


def allocated_bytes(root):
    return 512 * (root.stat().st_blocks + sum(item.stat().st_blocks for item in root.rglob("*")))


def check_disk(root, files, budget):
    # One allocation unit per distinct small blob plus room for trees, indexes and packing.
    block = max(os.statvfs(root).f_frsize, 4096)
    estimate = (files // 2 + files // 512 + 256) * block + 32 * MIB
    if estimate > budget or estimate > shutil.disk_usage(root).free:
        raise ValueError(f"fixture requires a disk allowance of at least {math.ceil(estimate / MIB)} MiB")


def storage_stats(git_call, repo):
    counts = dict(line.split(b": ", 1) for line in git_call("count-objects", "-v").splitlines())
    return {
        "loose_objects": int(counts[b"count"]),
        "packed_objects": int(counts[b"in-pack"]),
        "packfiles": int(counts[b"packs"]),
        "allocated_bytes": allocated_bytes(repo),
    }


def measure(backend, operation, env, probes):
    timings = []
    rss = []
    for command, expected in probes:
        observed, elapsed, peak = run_command(command, env)
        if observed != expected:
            raise ValueError(f"{backend} {operation} returned unexpected data")
        timings.append(elapsed)
        rss.append(peak)
    repeated = sorted(timings[1:])
    return {
        "backend": backend,
        "operation": operation,
        "first_process_ns": timings[0],
        "repeat_process_ns": timings[1:],
        "p50_ns": repeated[math.ceil(0.50 * len(repeated)) - 1],
        "p95_ns": repeated[math.ceil(0.95 * len(repeated)) - 1],
        "peak_rss_bytes": max(rss),
    }


def read_probes(executable, repo, revision, files, samples, seed, git_command, git_call, swift_env, git_env):
    swift = [executable, "--benchmark"]
    result = []
    expected_tip = (revision + "\n").encode()
    for backend, env, command in (
        ("swift", swift_env, [*swift, "tip", repo]),
        ("git", git_env, git_command("show-ref", "--hash", "--verify", MAIN)),
    ):
        result.append(measure(backend, "tip", env, [(command, expected_tip)] * (samples + 1)))

    raw_tree = git_call("ls-tree", "-z", f"{revision}:{PAGE_PATH}")
    entries = raw_tree.split(b"\0")[:-1]
    if len(entries) != min(files // 2, 8192):
        raise ValueError("unexpected fixture directory width")
    for pages in (1, 2):
        limit = PAGE_SIZE * pages
        more = b"true" if len(entries) > limit else b"false"
        expected = b"".join(row + b"\n" for row in entries[:limit]) + b"more " + more + b"\n"
        command = [*swift, "pages", repo, revision, PAGE_PATH, str(pages)]
        result.append(measure("swift", f"first_{pages}_pages", swift_env, [(command, expected)] * (samples + 1)))

    rng = random.Random(seed)
    for operation, indexes in (
        ("repeated_blob", [files - 1] * (samples + 1)),
        ("random_blob", rng.sample(range(files), samples + 1)),
    ):
        paths = ["/".join(fixture_path(index, files)) for index in indexes]
        expected = [contents(index) for index in indexes]
        swift_probes = [[*swift, "blob", repo, revision, path] for path in paths]
        git_probes = [git_command("cat-file", "blob", f"{revision}:{path}") for path in paths]
        result.append(measure("swift", operation, swift_env, zip(swift_probes, expected)))
        result.append(measure("git", operation, git_env, zip(git_probes, expected)))
    return result


def benchmark(executable, git, root, *, files, storage, samples, seed, disk_bytes):
    check_disk(root, files, disk_bytes)
    repo = root / "fixture.git"
    home = root / "home"
    home.mkdir()
    swift_env = {"PATH": "", "HOME": str(home), "XDG_CONFIG_HOME": str(home), "LC_ALL": "C"}
    git_env = swift_env | {"GIT_CONFIG_NOSYSTEM": "1"}

    def git_command(*args):
        return [git, "--no-replace-objects", "--git-dir", repo, "-c", "gc.auto=0", *args]

    def git_call(*args):
        return run_command(git_command(*args), git_env)[0]

    git_call("init", "--bare", "--template=", "--initial-branch=main", "--object-format=sha1")
    revision = populate(repo, files)
    git_call("update-ref", "--no-deref", MAIN, revision, "0" * 40)
    if storage == "packed":
        git_call("repack", "-ad")
    stats = storage_stats(git_call, repo)
    if stats["allocated_bytes"] > disk_bytes:
        raise ValueError("fixture exceeds its disk allowance")
    if storage == "packed":
        if stats["loose_objects"] or stats["packed_objects"] == 0:
            raise ValueError("packed fixture contains loose objects or has an empty pack")
    elif stats["packed_objects"] or stats["loose_objects"] == 0:
        raise ValueError("loose fixture contains packed objects or is empty")

    measurements = read_probes(executable, repo, revision, files, samples, seed, git_command, git_call, swift_env, git_env)
    if git_call("show-ref", "--hash", "--verify", MAIN).strip() != revision.encode():
        raise ValueError("benchmark changed the repository tip")
    if storage_stats(git_call, repo) != stats:
        raise ValueError("benchmark changed the object store")
    return {
        "fixture": {
            "files": files, "storage": storage, "commit": revision, "distinct_blobs": files // 2 + 1,
            "wide_directory_entries": min(files // 2, 8192),
            "deep_file_components": len(DEEP) + 3,
            "allocation_unit_bytes": os.statvfs(repo).f_frsize,
            **stats,
        },
        "measurements": measurements,
    }


def smoke(executable, git, root):
    revisions = set()
    with time_budget(60):
        for storage in ("loose", "packed"):
            work = root / f"gx06-smoke-{storage}"
            work.mkdir()
            result = benchmark(executable, git, work, files=256, storage=storage, samples=2, seed=6, disk_bytes=128 * MIB)
            revisions.add(result["fixture"]["commit"])
            if len(result["measurements"]) != 8:
                raise ValueError("benchmark smoke did not exercise all read probes")
    if len(revisions) != 1:
        raise ValueError("loose and packed benchmarks used different fixture commits")
    print("GX06 benchmark smoke passed (256 files, loose and packed reads)")


def version(tool):
    path = shutil.which(tool)
    if path is not None:
        return subprocess.check_output([path, "--version"], text=True, timeout=10).strip()
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path, help="release-mode GitoxideConsumer")
    parser.add_argument("--files", type=int, choices=SIZES, default=256)
    parser.add_argument("--storage", choices=("loose", "packed"), default="loose")
    parser.add_argument("--samples", type=int, default=20, help="repeated samples after the first child process")
    parser.add_argument("--seed", type=int, default=6)
    parser.add_argument("--disk-mib", type=int, default=512)
    parser.add_argument("--seconds", type=int, default=180, help="time budget for fixture construction and measurements")
    parser.add_argument("--tmp-dir", type=Path)
    parser.add_argument("--swiftpm-flags", default="", help="record extra flags used to build the consumer")
    args = parser.parse_args()
    if not 2 <= args.samples <= 100 or args.disk_mib < 1 or args.seconds < 1:
        parser.error("use 2–100 repeated samples and positive disk and time budgets")
    if args.storage == "packed" and args.files > 10000:
        parser.error("use loose storage above 10,000 files to stay within the bridge's pack-index budget")
    git = shutil.which("git")
    if git is None:
        parser.error("Git is required for the independent oracle")

    with tempfile.TemporaryDirectory(prefix="swift-gitoxide-benchmark-", dir=args.tmp_dir) as directory:
        with time_budget(args.seconds):
            result = benchmark(args.executable.resolve(strict=True), git, Path(directory).resolve(),
                               files=args.files, storage=args.storage, samples=args.samples,
                               seed=args.seed, disk_bytes=args.disk_mib * MIB)
    report = {
        "schema_version": 1,
        "host": {"os": platform.platform(), "architecture": platform.machine(), "logical_cpus": os.cpu_count()},
        "tools": {"git": version("git"), "swift": version("swift"), "rustc": version("rustc"), "python": platform.python_version()},
        "configuration": {"build": "release", "swiftpm_flags": args.swiftpm_flags, "seed": args.seed,
                          "repeated_samples": args.samples, "disk_budget_bytes": args.disk_mib * MIB,
                          "time_budget_seconds": args.seconds},
        **result,
    }
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f"Benchmark failed: {error}")
