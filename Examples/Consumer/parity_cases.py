# SPDX-License-Identifier: Apache-2.0
"""Cross-read a synthetic Git history and check conditional writes against Git."""

import os
import subprocess

from generated_git import inventory


MAIN = "refs/heads/main"
PROPOSAL = "refs/heads/proposal"
ABSENT = "0" * 40
BINARY_PATH = "octets-π.bin"
IDENTITIES = {
    "GIT_AUTHOR_NAME": "Fixture Author",
    "GIT_AUTHOR_EMAIL": "author@example.invalid",
    "GIT_AUTHOR_DATE": "1700000000 +0130",
    "GIT_COMMITTER_NAME": "Fixture Committer",
    "GIT_COMMITTER_EMAIL": "committer@example.invalid",
    "GIT_COMMITTER_DATE": "1700000010 -0230",
}


def run(executable, env, git, git_env, fixture):
    def oracle(repo, *args, data=None, reject=False):
        result = subprocess.run(
            [git, "--no-replace-objects", "--git-dir", str(repo), "-c", "core.filesRefLockTimeout=0", *args],
            input=data, env=git_env | IDENTITIES, capture_output=True, timeout=15,
        )
        assert (result.returncode != 0) == reject, (args, result.returncode, result.stderr)
        return result.stdout

    def swift(repo, group, operation, *args):
        result = subprocess.run(
            [executable, group, operation, str(repo), *args],
            env=env, capture_output=True, check=True, timeout=20,
        )
        assert not result.stderr, result.stderr
        return result.stdout.rstrip(b"\n")

    def blob(repo, contents):
        return oracle(repo, "hash-object", "-w", "--stdin", data=contents).strip().decode()

    def tree(repo, entries):
        records = []
        for mode, oid, path in entries:
            kind = "tree" if mode == "040000" else "blob"
            records.append(f"{mode} {kind} {oid}\t{path}\0".encode())
        return oracle(repo, "mktree", "-z", data=b"".join(records)).strip().decode()

    def commit(repo, tree_id, message, *parents):
        parent_args = [arg for parent in parents for arg in ("-p", parent)]
        return oracle(repo, "commit-tree", tree_id, *parent_args, data=message).strip().decode()

    def seed(repo):
        keep = blob(repo, b"keep\n")
        octets = blob(repo, bytes(range(256)))
        initial_run = blob(repo, b"keep run\n")
        nested = tree(repo, [("100755", initial_run, "run.sh"), ("100644", keep, "preserve.txt")])
        top = tree(repo, [("040000", nested, "nested"), ("100644", keep, "nested.txt"),
                          ("100644", octets, BINARY_PATH), ("100644", keep, "keep.txt")])
        base = commit(repo, top, b"GX05 base\n")
        oracle(repo, "update-ref", "--no-deref", MAIN, base, ABSENT)
        return base, keep, octets

    swift_repo = fixture("gx05-swift.git")
    git_repo = fixture("gx05-git.git")
    base, keep, octets = seed(git_repo)
    assert seed(swift_repo) == (base, keep, octets)
    oracle(swift_repo, "pack-refs", "--all")

    repeated = blob(git_repo, b"same bytes\n")
    root_tree = tree(git_repo, [("100644", repeated, "first.txt")])
    root = commit(git_repo, root_tree, b"New root\n")
    updated = blob(git_repo, b"new run\n")
    nested = tree(git_repo, [("100755", updated, "run.sh"), ("100644", keep, "preserve.txt")])
    new = tree(git_repo, [("100644", repeated, "repeated-b.txt"), ("100644", repeated, "repeated-a.txt")])
    candidate_tree = tree(git_repo, [("040000", new, "new"), ("040000", nested, "nested"),
                                     ("100644", keep, "nested.txt"), ("100644", octets, BINARY_PATH)])
    candidate = commit(git_repo, candidate_tree, b"Candidate\n", base, root)
    assert commit(git_repo, candidate_tree, b"Candidate\n", base, root) == candidate
    assert swift(swift_repo, "--objects", "candidate", base) == f"candidate {candidate} {root}".encode()

    for repo in (swift_repo, git_repo):
        assert oracle(repo, "for-each-ref", "--format=%(refname)".encode().decode()) == MAIN.encode() + b"\n"
        assert oracle(repo, "show-ref", "--hash", "--verify", MAIN).strip() == base.encode()
    before = [inventory(repo) for repo in (swift_repo, git_repo)]
    for revision in (base, root, candidate):
        assert oracle(swift_repo, "cat-file", "commit", revision) == oracle(git_repo, "cat-file", "commit", revision)
        expected = git_snapshot(oracle, git_repo, revision)
        for repo in (swift_repo, git_repo):
            actual = swift(repo, "--objects", "snapshot", revision)
            assert actual == expected, (revision, expected, actual)
    for tree_id in (root_tree, candidate_tree, nested, new):
        assert oracle(swift_repo, "cat-file", "tree", tree_id) == oracle(git_repo, "cat-file", "tree", tree_id)

    assert [inventory(repo) for repo in (swift_repo, git_repo)] == before

    check_references(oracle, swift, swift_repo, git_repo, base, root, candidate)

    alias = "refs/heads/alias"
    oracle(git_repo, "symbolic-ref", alias, MAIN)
    assert oracle(git_repo, "show-ref", "--hash", "--verify", alias).strip() == base.encode()
    assert swift(git_repo, "--refs", "read", alias) == b"error symbolicReference"

    symlink_tree = tree(git_repo, [("120000", blob(git_repo, b"nested/run.sh"), "link")])
    symlink_commit = commit(git_repo, symlink_tree, b"Symlink mode\n", base)
    assert oracle(git_repo, "ls-tree", symlink_commit).startswith(b"120000 blob ")
    assert swift(git_repo, "--objects", "tree-error", symlink_commit) == b"error unsupportedTreeMode"
    print("GX05 Git parity passed (bidirectional objects and refs, typed rejections and Git scope differences)")


def git_snapshot(oracle, repo, revision):
    headers, separator, message = oracle(repo, "cat-file", "commit", revision).partition(b"\n\n")
    assert separator
    result = [line for line in headers.splitlines() if line.startswith((b"tree ", b"parent "))]
    result.append(b"message " + message.hex().encode())
    listing = oracle(repo, "ls-tree", "-r", "-t", "-z", revision)
    for row in listing.split(b"\0")[:-1]:
        metadata, path = row.split(b"\t", 1)
        mode, kind, oid = metadata.split()
        result.append(b"entry " + b" ".join((mode.lstrip(b"0"), kind, oid, path.hex().encode())))
        if kind == b"blob":
            contents = oracle(repo, "cat-file", "blob", oid.decode())
            result.append(b"blob " + contents.hex().encode())
    return b"\n".join(result)


def check_references(oracle, swift, swift_repo, git_repo, base, root, candidate):
    def mutate_git(target, expected, *, reject=False):
        oracle(git_repo, "update-ref", "--no-deref", PROPOSAL, target, expected, reject=reject)

    def verify_both(target):
        for repo in (swift_repo, git_repo):
            assert oracle(repo, "show-ref", "--hash", "--verify", PROPOSAL).strip() == target.encode()
            assert swift(repo, "--refs", "read", PROPOSAL) == f"observed {target}".encode()

    oracle(git_repo, "show-ref", "--hash", "--verify", PROPOSAL, reject=True)
    assert swift(swift_repo, "--refs", "read", PROPOSAL) == b"observed -"
    assert swift(swift_repo, "--refs", "create", PROPOSAL, candidate) == f"ok - {candidate}".encode()
    mutate_git(candidate, ABSENT)
    verify_both(candidate)

    before = [inventory(repo) for repo in (swift_repo, git_repo)]
    assert swift(swift_repo, "--refs", "create", PROPOSAL, candidate) == f"error alreadyExists {candidate}".encode()
    mutate_git(candidate, ABSENT, reject=True)
    assert swift(swift_repo, "--refs", "swap", PROPOSAL, base, root) == f"error staleBase {candidate}".encode()
    mutate_git(root, base, reject=True)

    for repo in (swift_repo, git_repo):
        lock = repo / (PROPOSAL + ".lock")
        lock.write_bytes(b"fixture lock\n")
        try:
            if repo == swift_repo:
                assert swift(repo, "--refs", "create", PROPOSAL, candidate) == b"error referenceBusy"
                assert swift(repo, "--refs", "swap", PROPOSAL, candidate, root) == b"error referenceBusy"
            else:
                mutate_git(candidate, ABSENT, reject=True)
                mutate_git(root, candidate, reject=True)
            assert lock.read_bytes() == b"fixture lock\n"
        finally:
            lock.unlink()

    invalid = "refs/heads/../bad"
    oracle(git_repo, "check-ref-format", invalid, reject=True)
    assert swift(swift_repo, "--refs", "create", invalid, candidate) == b"error invalidReferenceName"
    if os.geteuid() != 0:
        mode = git_repo.stat().st_mode & 0o777
        git_repo.chmod(0)
        try:
            oracle(git_repo, "show-ref", "--hash", "--verify", PROPOSAL, reject=True)
            assert swift(git_repo, "--refs", "read", PROPOSAL) == b"error accessDenied"
        finally:
            git_repo.chmod(mode)
    else:
        print("GX05 denied-path case skipped for root")

    assert [inventory(repo) for repo in (swift_repo, git_repo)] == before
    assert swift(swift_repo, "--refs", "swap", PROPOSAL, candidate, root) == f"ok {candidate} {root}".encode()
    mutate_git(root, candidate)
    verify_both(root)
