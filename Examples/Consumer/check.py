#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise the release consumer against disposable, independently generated Git data."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from benchmark import smoke as run_benchmark_smoke
from generated_git import inventory, write_object
from object_cases import run as run_object_cases
from parity_cases import run as run_parity_cases
from reference_cases import run as run_reference_cases


CONFIG = b"[core]\n\trepositoryformatversion = 0\n\tbare = true\n"


def run(executable, root):
    home = root / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("[core]\n\tbare = false\n[include]\n\tpath = missing\n")
    env = {"PATH": "", "HOME": str(home), "XDG_CONFIG_HOME": str(home), "LC_ALL": "C"}

    def check(cases, overrides=None):
        command = [executable, *(str(path) for path, _ in cases)]
        result = subprocess.run(command, env=env | (overrides or {}), check=True,
                                timeout=20, text=True, capture_output=True)
        expected = [outcome for _, outcome in cases]
        if result.stdout.splitlines() != expected or result.stderr:
            raise AssertionError(f"Expected {expected!r}, got {result.stdout!r} and {result.stderr!r}")

    def fixture(name, *, loose=None, packed=None, config=CONFIG):
        repo = root / name
        (repo / "objects" / "info").mkdir(parents=True)
        (repo / "objects" / "pack").mkdir()
        (repo / "refs" / "heads").mkdir(parents=True)
        # HEAD deliberately names another branch. The operation must read main.
        (repo / "HEAD").write_bytes(b"ref: refs/heads/other\n")
        (repo / "config").write_bytes(config)
        if loose is not None:
            (repo / "refs" / "heads" / "main").write_bytes(loose)
        if packed is not None:
            (repo / "packed-refs").write_bytes(packed)
        return repo

    repository = fixture("loose résumé.git")
    blob = write_object(repository, "blob", b"GX01 generated fixture\n")
    tree = write_object(repository, "tree", b"100644 sample.txt\0" + bytes.fromhex(blob))
    identity = "Example <fixture@example.invalid> 1700000000 +0000"
    commit = write_object(repository, "commit", (
        f"tree {tree}\nauthor {identity}\ncommitter {identity}\n\nGX01\n"
    ).encode())
    (repository / "refs" / "heads" / "main").write_text(commit + "\n")

    oid = commit.encode()
    search_only = fixture("search-only-parent/selected.git", loose=oid + b"\n")
    packed = b"# pack-refs with: peeled fully-peeled sorted \n" + oid + b" refs/heads/main\n"
    packed_repo = fixture("packed.git", packed=packed)
    (packed_repo / "refs" / "heads").rmdir()
    loose_wins = fixture("loose-wins.git", loose=oid, packed=packed.replace(oid, b"1" * 40))
    for path in (packed_repo, loose_wins):
        shutil.copytree(repository / "objects", path / "objects", dirs_exist_ok=True)
    inert = fixture("inert.git", loose=oid, config=CONFIG + (
        b"[core]\n\thooksPath = /invalid\n[filter \"sample\"]\n\tsmudge = unavailable\n"
        b"[remote \"origin\"]\n\turl = invalid://no-network\n"
    ))
    (inert / "refs" / "replace").mkdir()
    (inert / "refs" / "replace" / commit).write_bytes(b"1" * 40 + b"\n")

    absent = fixture("absent.git")
    symbolic = fixture("symbolic.git", loose=b"ref: refs/heads/other\n", packed=packed)
    (symbolic / "refs" / "heads" / "other").write_bytes(oid + b"\n")
    non_bare = fixture("non-bare.git", loose=oid, config=CONFIG.replace(b"true", b"false"))
    checkout = root / "checkout"
    checkout.mkdir()
    (checkout / ".git").write_text("gitdir: ../packed.git\n")
    (repository / "nested").mkdir()
    (root / "alias.git").symlink_to(repository, target_is_directory=True)
    (root / "ancestor").symlink_to(root, target_is_directory=True)

    case_list = [(path, f"tip {commit}") for path in (repository, packed_repo, loose_wins, inert)]
    case_list += [
        ("relative.git", "error invalidRepositoryPath"),
        ("/" + "é" * 2048, "error resourceLimitExceeded"),
        (absent, "error referenceNotFound"),
        (symbolic, "error symbolicReference"),
        (non_bare, "error notBareRepository"),
        (checkout, "error pathRedirection"),
        (checkout / ".git", "error notBareRepository"),
        (root / "missing.git", "error repositoryNotFound"),
        (repository / "nested", "error notBareRepository"),
        (root / "alias.git", "error pathRedirection"),
        (root / "ancestor" / repository.name, "error pathRedirection"),
        (fixture("malformed.git", loose=oid + b" junk\n", packed=packed), "error malformedReference"),
        (fixture("null.git", loose=b"0" * 40), "error malformedReference"),
        (fixture("packed-malformed.git", packed=packed + b"bad\n"), "error malformedReference"),
        (fixture("packed-duplicate.git", packed=packed + oid + b" refs/heads/main\n"),
         "error malformedReference"),
        (fixture("sha256.git", config=CONFIG.replace(b"= 0", b"= 1")
                 + b"[extensions]\n\tobjectFormat = sha256\n"), "error unsupportedObjectFormat"),
        (fixture("reftable.git", config=CONFIG.replace(b"= 0", b"= 1")
                 + b"[extensions]\n\trefStorage = reftable\n"), "error unsupportedRepositoryFormat"),
        (fixture("unknown-extension.git", config=CONFIG + b"[extensions]\n\tunknown = true\n"),
         "error unsupportedRepositoryFormat"),
        (fixture("bad-config.git", config=CONFIG + b"[invalid"), "error unsafeRepositoryConfiguration"),
        (fixture("include.git", config=CONFIG + b"[InClUdE]\n\tpath = ../home/.gitconfig\n"),
         "error unsafeRepositoryConfiguration"),
        (fixture("includeif.git", config=CONFIG + b"[includeIf \"gitdir:**\"]\n\tpath = missing\n"),
         "error unsafeRepositoryConfiguration"),
        (fixture("worktree.git", config=CONFIG + b"[core]\n\tWorkTree = ../checkout\n"),
         "error unsafeRepositoryConfiguration"),
        (fixture("large-ref.git", loose=b"x" * 1025), "error resourceLimitExceeded"),
        (fixture("large-config.git", config=b" " * (64 * 1024 + 1)), "error resourceLimitExceeded"),
        (fixture("large-packed.git", packed=b" " * (1024 * 1024 + 1)), "error resourceLimitExceeded"),
    ]
    for marker in ("commondir", "gitdir", "config.worktree", "worktrees",
                   "objects/info/alternates", "objects/info/http-alternates"):
        repo = fixture(f"marker-{marker.rsplit('/', 1)[-1]}.git", loose=oid)
        (repo / marker).write_text(str(repository) + "\n")
        case_list.append((repo, "error pathRedirection"))
    for entry in ("HEAD", "config", "objects", "objects/info", "objects/pack", "refs", "refs/heads",
                  "refs/heads/main", "packed-refs"):
        repo = fixture(f"link-{entry.replace('/', '-')}.git", loose=oid, packed=packed)
        target = repo / entry
        target.rename(target.with_name(target.name + "-original"))
        target.symlink_to(repository / entry)
        case_list.append((repo, "error pathRedirection"))
    hard_link = fixture("hard-link.git")
    os.link(hard_link / "HEAD", hard_link / "head-alias")
    case_list.append((hard_link, "error pathRedirection"))
    fifo = fixture("fifo.git")
    os.mkfifo(fifo / "refs" / "heads" / "main")
    case_list.append((fifo, "error pathRedirection"))

    before = inventory(root)
    check(case_list)
    environment_cases = {
        "GIT_DIR": str(repository), "GIT_WORK_TREE": str(checkout), "GIT_COMMON_DIR": str(repository),
        "GIT_OBJECT_DIRECTORY": str(repository / "objects"),
        "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(repository / "objects"), "GIT_NAMESPACE": "elsewhere",
        "GIT_REPLACE_REF_BASE": "refs/custom/", "GIT_CONFIG_GLOBAL": str(home / ".gitconfig"),
        "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_PARAMETERS": "'core.bare=false'",
    }
    for name, value in environment_cases.items():
        check([(repository, "error environmentOverride"), (absent, "error environmentOverride")],
              {name: value})
    if os.geteuid() != 0:
        entry = repository / "config"
        mode = entry.stat().st_mode
        entry.chmod(0)
        try:
            check([(repository, "error accessDenied")])
        finally:
            entry.chmod(mode)
        if sys.platform == "darwin":
            parent = search_only.parent
            mode = parent.stat().st_mode
            try:
                parent.chmod(0o111)
                check([(search_only, f"tip {commit}")])
                parent.chmod(0)
                check([(search_only, "error accessDenied")])
            finally:
                parent.chmod(mode)
    if inventory(root) != before:
        raise AssertionError("Consumer changed a fixture file, its mode or the directory inventory")

    git = shutil.which("git")
    if git is None:
        raise RuntimeError("Git is required for the independent test oracle")
    git_env = env | {"GIT_CONFIG_NOSYSTEM": "1", "HOME": str(root / "no-home"),
                     "XDG_CONFIG_HOME": str(root / "no-home")}
    for path in (repository, packed_repo, loose_wins):
        observed = subprocess.check_output(
            [git, "--git-dir", str(path), "show-ref", "--hash", "--verify", "refs/heads/main"],
            env=git_env, text=True, timeout=10,
        ).strip()
        if observed != commit:
            raise AssertionError(f"Git read {observed!r}, expected {commit!r}")
    kind = subprocess.check_output([git, "--git-dir", str(repository), "cat-file", "-t", commit],
                                   env=git_env, text=True, timeout=10).strip()
    if kind != "commit":
        raise AssertionError(f"Git reported object kind {kind!r}, expected 'commit'")
    print(f"SwiftGitoxide release consumer passed ({len(case_list)} fixture cases, "
          f"{len(environment_cases)} environment overrides, Git oracle and unchanged inventory)")
    run_object_cases(executable, env, git, git_env, fixture)
    run_reference_cases(executable, env, git, git_env, fixture)
    run_parity_cases(executable, env, git, git_env, fixture)
    run_benchmark_smoke(executable, git, root)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="swift-gitoxide-consumer-") as temporary:
        run(str(Path(sys.argv[1]).resolve()), Path(temporary).resolve())
