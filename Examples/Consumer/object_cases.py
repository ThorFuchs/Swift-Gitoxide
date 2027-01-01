# SPDX-License-Identifier: Apache-2.0
"""GX02 release consumer fixtures. Git only reads the results."""

import hashlib
import struct
import subprocess
import zlib

from generated_git import inventory, object_id, object_path, write_object


def tree_data(entries):
    ordered = sorted(entries, key=lambda entry: entry[1] + (b"/" if entry[0] == b"40000" else b""))
    return b"".join(mode + b" " + name + b"\0" + bytes.fromhex(oid) for mode, name, oid in ordered)


def commit_data(tree, parents, message):
    ancestry = "".join(f"parent {parent}\n" for parent in parents)
    return (
        f"tree {tree}\n{ancestry}"
        "author Fixture Author <author@example.invalid> 1700000000 +0130\n"
        "committer Fixture Committer <committer@example.invalid> 1700000010 -0230\n\n"
    ).encode() + message


def pack_header(kind, length):
    byte = (kind << 4) | (length & 15)
    length >>= 4
    result = bytearray()
    while length:
        result.append(byte | 128)
        byte = length & 127
        length >>= 7
    result.append(byte)
    return bytes(result)


def offset_delta(distance):
    encoded = bytearray([distance & 127])
    while distance >= 128:
        distance = (distance >> 7) - 1
        encoded.append(128 | (distance & 127))
    return bytes(reversed(encoded))


def delta_size(size):
    result = bytearray()
    while size >= 128:
        result.append((size & 127) | 128)
        size >>= 7
    result.append(size)
    return bytes(result)


def write_pack(repo, objects, delta_entries):
    kinds = {"commit": 1, "tree": 2, "blob": 3}
    pack = bytearray(b"PACK" + struct.pack(">II", 2, len(objects)))
    records = {}
    for kind, body in objects:
        oid = object_id(kind, body)
        offset = len(pack)
        if oid in delta_entries:
            base, delta, reference_delta = delta_entries[oid]
            address = bytes.fromhex(base) if reference_delta else offset_delta(offset - records[base][0])
            entry = pack_header(7 if reference_delta else 6, len(delta)) + address + zlib.compress(delta)
        else:
            entry = pack_header(kinds[kind], len(body)) + zlib.compress(body)
        pack.extend(entry)
        records[oid] = (offset, zlib.crc32(entry))
    checksum = hashlib.sha1(pack).digest()
    pack.extend(checksum)
    name = repo / "objects" / "pack" / ("pack-" + checksum.hex())
    name.with_suffix(".pack").write_bytes(pack)

    oids = sorted(records)
    rows = [bytes.fromhex(oid) for oid in oids]
    fan = [sum(row[0] <= first for row in rows) for first in range(256)]
    index = b"\xfftOc" + struct.pack(">I256I", 2, *fan) + b"".join(rows)
    index += b"".join(struct.pack(">I", records[oid][1]) for oid in oids)
    index += b"".join(struct.pack(">I", records[oid][0]) for oid in oids) + checksum
    name.with_suffix(".idx").write_bytes(index + hashlib.sha1(index).digest())


def base_objects():
    keep = object_id("blob", b"keep\n")
    run = object_id("blob", b"keep run\n")
    nested = tree_data([(b"100755", b"run.sh", run), (b"100644", b"preserve.txt", keep)])
    tree = tree_data([(b"100644", b"keep.txt", keep), (b"100644", b"nested.txt", keep),
                      (b"40000", b"nested", object_id("tree", nested))])
    commit = commit_data(object_id("tree", tree), [], b"GX02 base\n")
    return [("blob", b"keep\n"), ("blob", b"keep run\n"), ("tree", nested), ("tree", tree), ("commit", commit)]


def expected_candidates():
    repeat = object_id("blob", b"same bytes\n")
    parent_root_tree = object_id("tree", tree_data([(b"100644", b"first.txt", repeat)]))
    parent_root = commit_data(parent_root_tree, [], b"New root\n")
    nested = tree_data([(b"100644", b"preserve.txt", object_id("blob", b"keep\n")),
                        (b"100755", b"run.sh", object_id("blob", b"new run\n"))])
    new = tree_data([(b"100644", b"repeated-a.txt", repeat), (b"100644", b"repeated-b.txt", repeat)])
    tree = tree_data([(b"40000", b"nested", object_id("tree", nested)),
                      (b"100644", b"nested.txt", object_id("blob", b"keep\n")),
                      (b"40000", b"new", object_id("tree", new))])
    return parent_root, tree, commit_data(
        object_id("tree", tree),
        [object_id(*base_objects()[-1]), object_id("commit", parent_root)], b"Candidate\n"
    )


def run(executable, env, git, git_env, fixture):
    def consumer(operation, repo, oid, result):
        call = subprocess.run([executable, "--objects", operation, str(repo), oid],
                              env=env, check=True, timeout=30, text=True, capture_output=True)
        if call.stdout.strip() != result or call.stderr:
            raise AssertionError(f"{operation}: expected {result!r}, got {call.stdout!r} and {call.stderr!r}")

    def oracle(repo, *arguments):
        return subprocess.check_output([git, "--git-dir", str(repo), *arguments], env=git_env, timeout=15)

    objects = base_objects()
    base = object_id(*objects[-1])
    keep, run_oid = (object_id(*entry) for entry in objects[:2])
    tree_oid = object_id(*objects[-2])
    loose = fixture("gx02-loose.git", loose=base.encode() + b"\n")
    for kind, body in objects:
        write_object(loose, kind, body)
    packed = fixture("gx02-pack-ofs.git", loose=base.encode() + b"\n")
    packed_ref = fixture("gx02-pack-ref.git", loose=base.encode() + b"\n")
    # Copy the first four bytes of the base blob and append a five-byte literal.
    delta = b"\x05\x09\x90\x04\x05 run\n"
    write_pack(packed, objects, {run_oid: (keep, delta, False)})
    write_pack(packed_ref, objects, {run_oid: (keep, delta, True)})
    for repo in (loose, packed, packed_ref):
        before = inventory(repo)
        consumer("reads", repo, base, f"reads {run_oid} {tree_oid}")
        assert inventory(repo) == before
        assert oracle(repo, "cat-file", "blob", run_oid) == b"keep run\n"
        assert oracle(repo, "cat-file", "tree", tree_oid) == objects[-2][1]
        assert oracle(repo, "cat-file", "commit", base) == objects[-1][1]

    consumer("header-error", loose, "1" * 40, "error objectNotFound")
    corrupt = object_path(loose, run_oid)
    corrupt.write_bytes(zlib.compress(b"blob 8\0bad"))
    consumer("header-error", loose, run_oid, "error corruptObject")
    corrupt.write_bytes(zlib.compress(b"blob 2097153\0"))
    consumer("header-error", loose, run_oid, "error resourceLimitExceeded")
    corrupt.unlink()
    corrupt.symlink_to(object_path(loose, keep))
    consumer("header-error", loose, run_oid, "error pathRedirection")
    bad_tree = write_object(loose, "tree", tree_data([(b"120000", b"symlink", keep)]))
    bad_commit = write_object(loose, "commit", commit_data(bad_tree, [], b"Invalid mode\n"))
    consumer("tree-error", loose, bad_commit, "error unsupportedTreeMode")
    deep_pack = fixture("gx02-deep-pack.git")
    chain = [("blob", b"x" * length) for length in range(1, 35)]
    deltas = {}
    for previous, current in zip(chain, chain[1:]):
        size = len(current[1])
        deltas[object_id(*current)] = (object_id(*previous), bytes([size - 1, size, size]) + current[1], False)
    write_pack(deep_pack, chain, deltas)
    consumer("header-error", deep_pack, object_id(*chain[-1]), "error resourceLimitExceeded")
    large_pack = fixture("gx02-large-delta-target.git")
    large_blob = ("blob", b"x" * (2 * 1024 * 1024 + 1))
    # The indicated result length exceeds the decoder's object budget. It is
    # rejected from the delta header, before applying the incomplete program.
    large_delta = b"\x05" + delta_size(len(large_blob[1]))
    write_pack(large_pack, [objects[0], large_blob], {object_id(*large_blob): (keep, large_delta, False)})
    consumer("header-error", large_pack, object_id(*large_blob), "error resourceLimitExceeded")

    before = inventory(packed)
    consumer("rejected", packed, base, "rejected")
    assert inventory(packed) == before

    parent_root, expected_tree, commit = expected_candidates()
    root_id = object_id("commit", parent_root)
    candidate = object_id("commit", commit)
    consumer("candidate", packed, base, f"candidate {candidate} {root_id}")
    assert oracle(packed, "cat-file", "commit", root_id) == parent_root
    assert oracle(packed, "cat-file", "commit", candidate) == commit
    assert oracle(packed, "cat-file", "tree", object_id("tree", expected_tree)) == expected_tree
    updated = object_id("blob", b"new run\n")
    repeated = object_id("blob", b"same bytes\n")
    expected_files = [("100644", keep, "nested.txt"), ("100644", keep, "nested/preserve.txt"),
                      ("100755", updated, "nested/run.sh"), ("100644", repeated, "new/repeated-a.txt"),
                      ("100644", repeated, "new/repeated-b.txt")]
    expected_listing = b"".join(f"{mode} blob {oid}\t{path}\0".encode() for mode, oid, path in expected_files)
    assert oracle(packed, "ls-tree", "-r", "-z", candidate) == expected_listing
    assert oracle(packed, "cat-file", "blob", updated) == b"new run\n"
    assert oracle(packed, "cat-file", "blob", repeated) == b"same bytes\n"
    assert oracle(packed, "show-ref", "--hash", "--verify", "refs/heads/main").decode().strip() == base
    assert oracle(packed, "for-each-ref", "--format=%(refname)").splitlines() == [b"refs/heads/main"]
    after = inventory(packed)
    assert all(after.get(path) == record for path, record in before.items())
    assert all(path.parts[0] == "objects" and "sgx-tmp-" not in str(path) for path in after.keys() - before.keys())
    print("GX02 release consumer passed (loose, OFS_DELTA and REF_DELTA reads, typed failures, deterministic candidates and unchanged refs)")
