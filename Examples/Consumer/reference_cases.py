# SPDX-License-Identifier: Apache-2.0
"""Exercise conditional publication with independent processes and a Git oracle."""

import subprocess
import time

from generated_git import inventory, object_id, write_object


MAIN = "refs/heads/main"


def commits(repo):
    tree = write_object(repo, "tree", b"")
    signature = "Fixture <fixture@example.invalid> 1700000000 +0000"

    def commit(message, parent=None):
        ancestry = f"parent {parent}\n" if parent else ""
        body = f"tree {tree}\n{ancestry}author {signature}\ncommitter {signature}\n\n{message}\n"
        return write_object(repo, "commit", body.encode())

    base = commit("Base")
    return base, commit("Candidate A", base), commit("Candidate B", base)


def run(executable, env, git, git_env, fixture):
    def command(operation, repo, reference, *ids):
        return [executable, "--refs", operation, str(repo), reference, *ids]

    def call(operation, repo, reference, *ids):
        result = subprocess.run(command(operation, repo, reference, *ids), env=env,
                                check=True, timeout=15, text=True, capture_output=True)
        assert not result.stderr, result.stderr
        return result.stdout.strip()

    def show_ref(repo, reference=MAIN):
        return subprocess.check_output(
            [git, "--git-dir", str(repo), "show-ref", "--hash", "--verify", reference],
            env=git_env, text=True, timeout=10,
        ).strip()

    def launch(operation, repo, reference, *ids):
        return subprocess.Popen(command(operation, repo, reference, *ids), env=env, text=True,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def race(operation, repo, reference, left, right):
        contenders = [launch(operation, repo, reference, *ids) for ids in (left, right)]
        try:
            for child in contenders:
                child.stdin.write("go\n")
                child.stdin.flush()
            outcomes = []
            for child in contenders:
                reply, stderr = child.communicate(timeout=15)
                assert child.returncode == 0 and not stderr, (child.returncode, stderr)
                outcomes.append(reply.strip())
            assert sum(outcome.startswith("ok ") for outcome in outcomes) == 1, outcomes
            assert not list(repo.rglob("*.lock")), outcomes
            return outcomes
        finally:
            for child in contenders:
                if child.poll() is None:
                    child.kill()
                    child.communicate(timeout=5)

    loose = fixture("gx03-loose.git")
    base, first, second = commits(loose)
    (loose / "config").write_bytes((loose / "config").read_bytes() + b"\tlogallrefupdates = true\n")
    log = loose / "logs" / MAIN
    log.parent.mkdir(parents=True)
    log.write_bytes(b"existing reflog bytes\n")
    assert call("read", loose, MAIN) == "observed -"
    assert call("swap", loose, MAIN, base, first) == "error referenceNotFound"
    assert call("create", loose, MAIN, base) == f"ok - {base}"
    assert show_ref(loose) == base

    # An identical request must see lock contention before it can classify a duplicate.
    main_lock = loose / (MAIN + ".lock")
    main_lock.write_bytes(b"independent holder\n")
    assert call("create", loose, MAIN, base) == "error referenceBusy"
    assert call("swap", loose, MAIN, base, first) == "error referenceBusy"
    assert main_lock.read_bytes() == b"independent holder\n"
    main_lock.unlink()
    packed_lock = loose / "packed-refs.lock"
    packed_lock.touch()
    assert call("create", loose, MAIN, base) == "error referenceBusy"
    packed_lock.unlink()

    unchanged = inventory(loose)
    assert call("create", loose, MAIN, base) == f"error alreadyExists {base}"
    assert call("create", loose, MAIN, first) == f"error alreadyExists {base}"
    assert call("swap", loose, MAIN, second, first) == f"error staleBase {base}"
    assert call("swap", loose, MAIN, base, base) == f"ok {base} {base}"
    assert call("cancel-create", loose, "refs/heads/cancelled", base) == "error cancelled"
    assert call("create", loose, "refs/heads/non-commit", object_id("tree", b"")) == "error unexpectedObjectType"
    for name in ("main", "refs/tags/example", "refs/heads/../bad", "refs/heads/main.lock"):
        assert call("create", loose, name, first) == "error invalidReferenceName"
    assert inventory(loose) == unchanged

    (loose / "refs/heads/symbolic").write_text(f"ref: {MAIN}\n")
    (loose / "refs/heads/redirect").symlink_to(loose / MAIN)
    (loose / "refs/heads/malformed").write_bytes(b"corrupt loose reference\n")
    assert call("swap", loose, "refs/heads/symbolic", base, first) == "error symbolicReference"
    assert call("create", loose, "refs/heads/redirect", first) == "error pathRedirection"
    assert call("swap", loose, "refs/heads/malformed", base, first) == "error malformedReference"
    assert show_ref(loose) == base
    assert log.read_bytes() == b"existing reflog bytes\n"

    packed = fixture("gx03-packed.git")
    base, first, second = commits(packed)
    packed_bytes = f"# pack-refs with: peeled sorted \n{base} {MAIN}\n".encode()
    (packed / "packed-refs").write_bytes(packed_bytes)
    (packed / "refs/heads").rmdir()
    assert call("read", packed, MAIN) == f"observed {base}"
    assert call("create", packed, MAIN, base) == f"error alreadyExists {base}"
    assert call("swap", packed, MAIN, second, first) == f"error staleBase {base}"
    assert call("create", packed, MAIN + "/child", first) == "error referenceConflict"
    assert call("swap", packed, MAIN, base, first) == f"ok {base} {first}"
    assert show_ref(packed) == first
    assert (packed / "packed-refs").read_bytes() == packed_bytes
    assert call("create", packed, "refs/heads/topic/nested", first) == f"ok - {first}"
    assert call("create", packed, "refs/heads/topic", first) == "error referenceConflict"
    assert show_ref(packed, "refs/heads/topic/nested") == first

    identical = fixture("gx03-race-create.git")
    base, first, second = commits(identical)
    outcomes = race("race-create", identical, MAIN, (base,), (base,))
    assert f"ok - {base}" in outcomes
    assert any(reply in ("error referenceBusy", f"error alreadyExists {base}") for reply in outcomes)
    assert show_ref(identical) == base
    assert call("create", identical, MAIN, base) == f"error alreadyExists {base}"

    competing = fixture("gx03-race-swap.git")
    base, first, second = commits(competing)
    (competing / MAIN).write_text(base + "\n")
    outcomes = race("race-swap", competing, MAIN, (base, first), (base, second))
    winner = show_ref(competing)
    assert winner in (first, second) and f"ok {base} {winner}" in outcomes
    assert any(reply in ("error referenceBusy", f"error staleBase {winner}") for reply in outcomes)
    assert call("swap", competing, MAIN, base, first) == f"error staleBase {winner}"

    interrupted = fixture("gx03-reply-loss.git")
    base, first, second = commits(interrupted)
    (interrupted / MAIN).write_text(base + "\n")
    before = launch("hold-before-swap", interrupted, MAIN, base, first)
    before.kill()
    assert before.communicate(timeout=5) == ("", "")
    assert show_ref(interrupted) == base
    assert call("read", interrupted, MAIN) == f"observed {base}"
    after = launch("hold-reply", interrupted, MAIN, base, first)
    try:
        # Git observes publication while stdout has no acknowledgement. The Swift
        # worker waits on its reply gate, which this test deliberately never opens.
        deadline = time.monotonic() + 15
        while show_ref(interrupted) == base and after.poll() is None and time.monotonic() < deadline:
            time.sleep(0.03)
        assert show_ref(interrupted) == first and after.poll() is None
    finally:
        if after.poll() is None:
            after.kill()
        reply, stderr = after.communicate(timeout=5)
    assert after.returncode != 0 and reply == "" and stderr == ""
    # No retry is inferred from a missing reply. Reconcile with a fresh process.
    assert call("read", interrupted, MAIN) == f"observed {first}"
    assert show_ref(interrupted) == first
    assert not list(interrupted.rglob("*.lock"))
    print("GX03 release consumer passed (identical duplicate under lock, exact-base races, and lost-reply reconciliation)")
