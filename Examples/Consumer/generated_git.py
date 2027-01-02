# SPDX-License-Identifier: Apache-2.0
"""Synthetic Git objects and read-only inventory for the independent test oracle."""

import hashlib
import os
import stat
import zlib


BARE_CONFIG = b"[core]\n\trepositoryformatversion = 0\n\tbare = true\n"


def make_bare_repository(repo, *, loose=None, packed=None, config=BARE_CONFIG):
    (repo / "objects" / "info").mkdir(parents=True)
    (repo / "objects" / "pack").mkdir()
    (repo / "refs" / "heads").mkdir(parents=True)
    # Tests must read main directly, even though HEAD names another branch.
    (repo / "HEAD").write_bytes(b"ref: refs/heads/other\n")
    (repo / "config").write_bytes(config)
    if loose is not None:
        (repo / "refs" / "heads" / "main").write_bytes(loose)
    if packed is not None:
        (repo / "packed-refs").write_bytes(packed)
    return repo


def raw_object(kind, body):
    return f"{kind} {len(body)}\0".encode() + body


def object_id(kind, body):
    return hashlib.sha1(raw_object(kind, body)).hexdigest()


def object_path(repo, oid):
    return repo / "objects" / oid[:2] / oid[2:]


def write_object(repo, kind, body):
    raw = raw_object(kind, body)
    oid = hashlib.sha1(raw).hexdigest()
    path = object_path(repo, oid)
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(zlib.compress(raw))
    return oid


def inventory(root):
    entries = {}
    for path in root.rglob("*"):
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            data = os.readlink(path)
        elif stat.S_ISREG(mode):
            data = hashlib.sha256(path.read_bytes()).hexdigest()
        else:
            data = None
        entries[path.relative_to(root)] = (mode, data)
    return entries
