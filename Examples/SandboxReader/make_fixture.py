#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Create a disposable bare SHA-1 fixture for the local sandbox proof."""

import argparse
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Consumer"))
from generated_git import write_object
from object_cases import commit_data, tree_data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", type=Path, default=Path(".build/gx07-fixtures"))
    parser.add_argument("--replacement", action="store_true", help="generate a different valid repository for replacement tests")
    args = parser.parse_args()
    args.parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="selection-", dir=args.parent)).resolve()
    repo = root / "Selected.git"
    for relative in ("objects/info", "objects/pack", "refs/heads"):
        (repo / relative).mkdir(parents=True)
    (repo / "config").write_bytes(b"[core]\n\trepositoryformatversion = 0\n\tbare = true\n")
    (repo / "HEAD").write_bytes(b"ref: refs/heads/main\n")
    name = b"replacement.txt" if args.replacement else b"proof.txt"
    contents = b"GX07 replacement fixture\n" if args.replacement else b"GX07 sandbox fixture\n"
    blob = write_object(repo, "blob", contents)
    tree = write_object(repo, "tree", tree_data([(b"100644", name, blob)]))
    commit = write_object(repo, "commit", commit_data(tree, [], b"GX07 selected bare repository\n"))
    (repo / "refs/heads/main").write_text(commit + "\n")
    print(repo)


if __name__ == "__main__":
    main()
