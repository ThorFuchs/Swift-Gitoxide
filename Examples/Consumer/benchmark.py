#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Measure validated release-consumer operations on disposable bare repositories."""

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
from parity_cases import ABSENT, IDENTITIES


SIZES = (256, 4096, 10000, 100000)
MAX_HISTORY = 1_000_000
INDEX_LIMIT = 512 * 1024
MAIN = "refs/heads/main"
MIB = 1024 * 1024
PAGE_PATH = "wide/0000"
PAGE_SIZE = 32
DEEP = tuple(f"d{i:02}" for i in range(16))
REPEATED = b"repeated fixture payload\n"
CANDIDATE_MESSAGE = b"GX06 one-file candidate\n"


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


def run_command(command, env, *, data=None, reject=False):
    # File-backed output avoids pipe backpressure while wait4 measures this one child.
    with tempfile.TemporaryFile(dir=env["HOME"]) as stdin, \
            tempfile.TemporaryFile(dir=env["HOME"]) as stdout, tempfile.TemporaryFile(dir=env["HOME"]) as stderr:
        if data is not None:
            stdin.write(data)
            stdin.seek(0)
        started = time.perf_counter_ns()
        child = subprocess.Popen(command, env=env, stdin=stdin, stdout=stdout, stderr=stderr, start_new_session=True)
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
        if child.returncode < 0 or bool(child.returncode) != reject:
            stderr.seek(0)
            diagnostic = stderr.read(4096).decode(errors="replace").strip()
            raise RuntimeError(f"{Path(command[0]).name} returned unexpected status {child.returncode}: {diagnostic}")
        stdout.seek(0)
        rss_bytes = usage.ru_maxrss if sys.platform == "darwin" else usage.ru_maxrss * 1024
        return stdout.read(), elapsed, rss_bytes


class FixtureGit:
    def __init__(self, executable, repo, env):
        self.executable = executable
        self.repo = repo
        self.env = env

    def command(self, *args):
        return [self.executable, "--no-replace-objects", "--git-dir", self.repo, "-c", "gc.auto=0", *args]

    def call(self, *args, data=None, reject=False):
        return run_command(self.command(*args), self.env, data=data, reject=reject)[0]

    def tip(self, reference=MAIN):
        return self.call("show-ref", "--hash", "--verify", reference).strip().decode()

    def refs(self):
        return self.call("for-each-ref", "--format=%(refname) %(objectname)")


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


def check_disk(root, files, budget, *, workload, commits, history_limit, samples):
    block = max(os.statvfs(root).f_frsize, 4096)
    loose_objects = files // 2 + files // 512 + 256
    if workload == "history":
        estimate = (commits + 256) * block + 41 * history_limit + 32 * MIB
    elif workload == "writes":
        # Two stores, edited paths/trees in both stores and Git's scratch index.
        estimate = (loose_objects + (samples + 1) * (len(DEEP) + 32)) * block * 2 + 192 * files + 32 * MIB
    else:
        estimate = loose_objects * block + 32 * MIB
    if estimate > budget or estimate > shutil.disk_usage(root).free:
        raise ValueError(f"fixture requires a disk allowance of at least {math.ceil(estimate / MIB)} MiB")


def storage_stats(git):
    counts = dict(line.split(b": ", 1) for line in git.call("count-objects", "-v").splitlines())
    return {
        "loose_objects": int(counts[b"count"]),
        "packed_objects": int(counts[b"in-pack"]),
        "packfiles": int(counts[b"packs"]),
        "allocated_bytes": allocated_bytes(git.repo),
    }


def measure(backend, operation, env, probes, *, verify=None):
    timings = []
    rss = []
    for index, (command, expected) in enumerate(probes):
        observed, elapsed, peak = run_command(command, env)
        if observed != expected:
            raise ValueError(f"{backend} {operation} sample {index + 1} returned unexpected data")
        if verify is not None:
            verify(index)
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


def read_probes(executable, git, revision, files, samples, seed, swift_env):
    swift = [executable, "--benchmark"]
    repo = git.repo
    result = []
    expected_tip = (revision + "\n").encode()
    for backend, env, command in (
        ("swift", swift_env, [*swift, "tip", repo]),
        ("git", git.env, git.command("show-ref", "--hash", "--verify", MAIN)),
    ):
        result.append(measure(backend, "tip", env, [(command, expected_tip)] * (samples + 1)))

    raw_tree = git.call("ls-tree", "-z", f"{revision}:{PAGE_PATH}")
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
        git_probes = [git.command("cat-file", "blob", f"{revision}:{path}") for path in paths]
        result.append(measure("swift", operation, swift_env, zip(swift_probes, expected)))
        result.append(measure("git", operation, git.env, zip(git_probes, expected)))
    return result


def populate_history(repo, commits):
    content = write_object(repo, "blob", REPEATED)
    tree = write_object(repo, "tree", tree_data([(b"100644", b"history.txt", content)]))
    parents = []
    for index in range(commits):
        parents = [write_object(repo, "commit", commit_data(tree, parents, f"GX06 history {index}\n".encode()))]
    return parents[0]


def history_probes(executable, git, revision, commits, limit, samples, swift_env):
    arguments = ("rev-list", "--first-parent")
    if limit < commits and int(git.call(*arguments, "--count", revision)) != commits:
        raise ValueError("the generated history has an unexpected commit count")
    if limit < commits:
        arguments = (*arguments, f"--max-count={limit}")
    query = (*arguments, revision)
    expected = git.call(*query)
    if len(expected) != 41 * limit or not expected.startswith((revision + "\n").encode()):
        raise ValueError("Git returned an unexpected first-parent history")

    swift_query = [executable, "--benchmark", "history", git.repo, revision, str(limit)]
    return [
        measure("swift", "first_parent", swift_env, [(swift_query, expected)] * (samples + 1)),
        measure("git", "first_parent", git.env, [(git.command(*query), expected)] * (samples + 1)),
    ]


def create_candidate_probes(executable, git, witness, revision, files, samples, swift_env):
    path = "/".join(fixture_path(files - 1, files))
    witness.call("read-tree", revision)
    candidates = []
    edits = []
    for index in range(samples + 1):
        edit = f"GX06 one-file edit {index}\n".encode()
        blob = witness.call("hash-object", "-w", "--stdin", data=edit).strip().decode()
        witness.call("update-index", "--cacheinfo", f"100644,{blob},{path}")
        tree = witness.call("write-tree").strip().decode()
        oid = witness.call("commit-tree", tree, "-p", revision, data=CANDIDATE_MESSAGE).strip().decode()
        edits.append(edit)
        candidates.append(oid)
    if len(set(candidates)) != len(candidates):
        raise ValueError("candidate inputs did not generate distinct commits")

    def verify_candidate(index):
        oid = candidates[index]
        if git.call("cat-file", "commit", oid) != witness.call("cat-file", "commit", oid):
            raise ValueError("the candidate differs from the Git-generated commit")
        if git.call("cat-file", "blob", f"{oid}:{path}") != edits[index]:
            raise ValueError("the candidate blob differs from the requested edit")

    before = git.refs()
    probes = [
        ([executable, "--benchmark", "candidate", git.repo, revision, path, edit.decode()], (oid + "\n").encode())
        for edit, oid in zip(edits, candidates)
    ]
    result = measure("swift", "one_file_candidate", swift_env, probes, verify=verify_candidate)
    if git.refs() != before or witness.refs() != before:
        raise ValueError("candidate creation published a reference")
    return result, candidates


def publication_probes(executable, git, witness, revision, candidates, swift_env):
    references = [f"refs/heads/gx06-proposal-{index:03}" for index in range(len(candidates))]
    previous = [revision, *candidates[:-1]]
    swift = [executable, "--refs"]
    measurements = []
    for backend, repo, env in (("swift", git, swift_env), ("git", witness, witness.env)):
        if backend == "swift":
            creates = [
                ([*swift, "create", repo.repo, ref, oid], f"ok - {oid}\n".encode())
                for ref, oid in zip(references, candidates)
            ]
            swaps = [
                ([*swift, "swap", repo.repo, MAIN, old, target], f"ok {old} {target}\n".encode())
                for old, target in zip(previous, candidates)
            ]
        else:
            creates = [
                (repo.command("update-ref", "--no-deref", ref, oid, ABSENT), b"")
                for ref, oid in zip(references, candidates)
            ]
            swaps = [
                (repo.command("update-ref", "--no-deref", MAIN, target, old), b"")
                for old, target in zip(previous, candidates)
            ]

        def verify_create(index):
            if repo.tip(references[index]) != candidates[index]:
                raise ValueError("create-only published an unexpected target")

        def verify_swap(index):
            if repo.tip() != candidates[index]:
                raise ValueError("compare-and-swap published an unexpected target")

        measurements.append(measure(backend, "create_only", env, creates, verify=verify_create))
        if repo.tip() != revision:
            raise ValueError("create-only changed the base branch")
        measurements.append(measure(backend, "compare_and_swap", env, swaps, verify=verify_swap))

    expected_refs = {MAIN: candidates[-1], **dict(zip(references, candidates))}
    expected = b"".join(f"{name} {oid}\n".encode() for name, oid in sorted(expected_refs.items()))
    duplicate = run_command([*swift, "create", git.repo, references[-1], candidates[-1]], swift_env)[0]
    stale = run_command([*swift, "swap", git.repo, MAIN, revision, candidates[0]], swift_env)[0]
    if duplicate != f"error alreadyExists {candidates[-1]}\n".encode():
        raise ValueError("the Swift writer accepted an identical duplicate")
    if stale != f"error staleBase {candidates[-1]}\n".encode():
        raise ValueError("the Swift writer accepted a stale base")
    witness.call("update-ref", "--no-deref", references[-1], candidates[-1], ABSENT, reject=True)
    witness.call("update-ref", "--no-deref", MAIN, candidates[0], revision, reject=True)
    for repo in (git, witness):
        if repo.refs() != expected or any(repo.repo.rglob("*.lock")):
            raise ValueError("the published references or final lock inventory differ from the expected state")
    return measurements


def write_probes(executable, git, revision, files, samples, swift_env):
    root = git.repo.parent
    witness_repo = root / "git-witness.git"
    shutil.copytree(git.repo, witness_repo)
    witness_env = git.env | IDENTITIES | {"GIT_INDEX_FILE": str(root / "witness.index")}
    witness = FixtureGit(git.executable, witness_repo, witness_env)
    result, candidates = create_candidate_probes(executable, git, witness, revision, files, samples, swift_env)
    publications = publication_probes(executable, git, witness, revision, candidates, swift_env)
    return [result, *publications], {
        "candidates": len(candidates),
        "candidate_objects": candidates,
        "create_only_writes_per_backend": len(candidates),
        "compare_and_swap_writes_per_backend": len(candidates),
        "final_main": candidates[-1],
        "swift_final_storage": storage_stats(git),
        "git_final_storage": storage_stats(witness),
    }


def benchmark(executable, git, root, *, files, storage, samples, seed, disk_bytes,
              workload="reads", commits=256, history_limit=None):
    limit = commits if history_limit is None else history_limit
    check_disk(root, files, disk_bytes, workload=workload, commits=commits, history_limit=limit, samples=samples)
    repo = root / "fixture.git"
    home = root / "home"
    home.mkdir()
    swift_env = {"PATH": "", "HOME": str(home), "XDG_CONFIG_HOME": str(home), "LC_ALL": "C"}
    git_env = swift_env | {"GIT_CONFIG_NOSYSTEM": "1"}

    fixture = FixtureGit(git, repo, git_env)
    fixture.call("init", "--bare", "--template=", "--initial-branch=main", "--object-format=sha1")
    if workload == "history":
        revision = populate_history(repo, commits)
        details = {"files": 1, "synthetic_commits": commits, "commits_per_sample": limit}
    else:
        revision = populate(repo, files)
        details = {
            "files": files, "distinct_blobs": files // 2 + 1, "wide_directory_entries": min(files // 2, 8192),
            "deep_file_components": len(DEEP) + 3,
        }
    fixture.call("update-ref", "--no-deref", MAIN, revision, ABSENT)
    if storage == "packed":
        pack_options = () if workload == "reads" else ("--depth=16",)
        fixture.call("repack", "-ad", *pack_options)
        if workload == "writes":
            fixture.call("pack-refs", "--all")
    stats = storage_stats(fixture)
    if allocated_bytes(root) > disk_bytes:
        raise ValueError("fixture exceeds its disk allowance")
    if storage == "packed":
        if stats["loose_objects"] or stats["packed_objects"] == 0:
            raise ValueError("packed fixture contains loose objects or has an empty pack")
    elif stats["packed_objects"] or stats["loose_objects"] == 0:
        raise ValueError("loose fixture contains packed objects or is empty")

    result = {
        "workload": workload,
        "fixture": {
            "storage": storage, "commit": revision, "allocation_unit_bytes": os.statvfs(repo).f_frsize, **details, **stats,
        },
    }
    if workload == "writes":
        measurements, publication = write_probes(executable, fixture, revision, files, samples, swift_env)
        result["publication"] = publication
        if allocated_bytes(root) > disk_bytes:
            raise ValueError("write benchmark exceeded its disk allowance")
    else:
        if workload == "history":
            measurements = history_probes(executable, fixture, revision, commits, limit, samples, swift_env)
        else:
            measurements = read_probes(executable, fixture, revision, files, samples, seed, swift_env)
        if fixture.tip() != revision or storage_stats(fixture) != stats:
            raise ValueError("read benchmark changed the repository")
    result["measurements"] = measurements
    return result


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
        for workload, storage in (("history", "loose"), ("writes", "packed")):
            work = root / f"gx06-smoke-{workload}"
            work.mkdir()
            result = benchmark(executable, git, work, files=256, storage=storage, samples=2, seed=6,
                               disk_bytes=128 * MIB, workload=workload, commits=32, history_limit=16)
            if workload == "history" and result["fixture"]["commits_per_sample"] != 16:
                raise ValueError("benchmark smoke did not verify the bounded history")
            if workload == "writes" and result["publication"]["compare_and_swap_writes_per_backend"] != 3:
                raise ValueError("benchmark smoke did not verify every publication")
    if len(revisions) != 1:
        raise ValueError("loose and packed benchmarks used different fixture commits")
    print("GX06 benchmark smoke passed (loose and packed reads, bounded history, candidates and publication)")


def version(tool):
    path = shutil.which(tool)
    if path is not None:
        return subprocess.check_output([path, "--version"], text=True, timeout=10).strip()
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path, help="release-mode GitoxideConsumer")
    parser.add_argument("--workload", choices=("reads", "history", "writes"), default="reads")
    parser.add_argument("--files", type=int, choices=SIZES, help="read or write fixture width (default 256)")
    parser.add_argument("--commits", type=int, help="history fixture length (default 256)")
    parser.add_argument("--history-limit", type=int, help="maximum commits to visit per history sample (default full history)")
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
    files = 256 if args.files is None else args.files
    commits = 256 if args.commits is None else args.commits
    limit = commits if args.history_limit is None else args.history_limit
    if args.workload == "history":
        if args.files is not None or not 1 <= limit <= commits <= MAX_HISTORY:
            parser.error("history requires 1–1,000,000 commits and a traversal limit within the fixture")
        # A v2 pack index has 28 bytes per object here, a fanout table and fixed overhead.
        if args.storage == "packed" and 28 * (commits + 2) + 1072 > INDEX_LIMIT:
            parser.error("use loose storage for this history to stay within the bridge's pack-index budget")
    elif args.commits is not None or args.history_limit is not None:
        parser.error("--commits and --history-limit require --workload history")
    elif args.storage == "packed" and files > 10000:
        parser.error("use loose storage above 10,000 files to stay within the bridge's pack-index budget")
    git = shutil.which("git")
    if git is None:
        parser.error("Git is required for the independent oracle")

    with tempfile.TemporaryDirectory(prefix="swift-gitoxide-benchmark-", dir=args.tmp_dir) as directory:
        with time_budget(args.seconds):
            result = benchmark(args.executable.resolve(strict=True), git, Path(directory).resolve(),
                               files=files, storage=args.storage, samples=args.samples,
                               seed=args.seed, disk_bytes=args.disk_mib * MIB, workload=args.workload,
                               commits=commits, history_limit=limit)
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
