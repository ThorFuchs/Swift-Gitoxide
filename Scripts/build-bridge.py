#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Package one local host slice. Never fetch dependencies or publish assets."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

root = Path(__file__).resolve().parents[1]
rust = root / "Rust"
os.chdir(rust)
version = subprocess.check_output(["rustc", "-vV"], text=True)
target = next(line.split(": ")[1] for line in version.splitlines() if line.startswith("host: "))
triple = {
    "aarch64-apple-darwin": "arm64-apple-macosx",
    "x86_64-apple-darwin": "x86_64-apple-macosx",
    "aarch64-unknown-linux-gnu": "aarch64-unknown-linux-gnu",
    "x86_64-unknown-linux-gnu": "x86_64-unknown-linux-gnu",
}.get(target)
if not triple:
    raise SystemExit(f"No bootstrap slice for {target}")
build = root / ".build" / "rust"
subprocess.run(["cargo", "build", "--locked", "--offline", "--release", "--target", target,
                "--target-dir", build], check=True)
archive = build / target / "release" / "libswift_gitoxide_bridge.a"
bundle = root / "Artifacts" / "CGitoxideBridge.artifactbundle"
bundle.mkdir(parents=True, exist_ok=True)
include = bundle / "include"
include.mkdir(exist_ok=True)
for name in ["CGitoxideBridge.h", "module.modulemap"]:
    shutil.copyfile(rust / "include" / name, include / name)
shutil.copyfile(archive, bundle / archive.name)
variant = {
    "path": archive.name,
    "supportedTriples": [triple],
    "staticLibraryMetadata": {"headerPaths": ["include"], "moduleMapPath": "include/module.modulemap"},
}
info = {"schemaVersion": "1.0", "artifacts": {
    "CGitoxideBridge": {"type": "staticLibrary", "version": "0.1.0", "variants": [variant]}
}}
(bundle / "info.json").write_text(json.dumps(info, indent=2) + "\n")
stamp = {"rustc": version, "target": target, "sha256": {
    str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
    for p in [rust / "Cargo.lock", rust / "Cargo.toml", *sorted((rust / "src").rglob("*.rs")),
              *sorted((rust / "include").glob("*")), bundle / archive.name] if p.is_file()
}}
(bundle / "provenance.json").write_text(json.dumps(stamp, indent=2, sort_keys=True) + "\n")
print(f"Built {bundle.name} for {triple}")
