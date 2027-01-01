#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Build and validate local, unpublished SwiftPM distribution candidates."""

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import NamedTuple
import zipfile


class Target(NamedTuple):
    rust: str
    swift: str
    arch: str
    sdk: str = ""
    clang: str = ""
    platform: str = ""
    minimum: str = ""


PROFILES = {
    "macos": (
        Target("aarch64-apple-darwin", "arm64-apple-macosx", "arm64", "macosx", "arm64-apple-macos14.0", "MACOS", "14.0"),
        Target("x86_64-apple-darwin", "x86_64-apple-macosx", "x86_64", "macosx", "x86_64-apple-macos14.0", "MACOS", "14.0"),
    ),
    "ios": (
        Target("aarch64-apple-ios", "arm64-apple-ios", "arm64", "iphoneos", "arm64-apple-ios17.0", "IOS", "17.0"),
        Target("aarch64-apple-ios-sim", "arm64-apple-ios-simulator", "arm64", "iphonesimulator",
               "arm64-apple-ios17.0-simulator", "IOSSIMULATOR", "17.0"),
    ),
    "linux-gnu": (
        Target("aarch64-unknown-linux-gnu", "aarch64-unknown-linux-gnu", "aarch64"),
        Target("x86_64-unknown-linux-gnu", "x86_64-unknown-linux-gnu", "x86_64"),
    ),
}
TOOLCHAIN = "1.95.0"
ABI = 1
BUNDLE = "CGitoxideBridge.artifactbundle"
ARCHIVE = "libswift_gitoxide_bridge.a"
HEADER = "include/CGitoxideBridge.h"
SOURCE_PATHS = ("Rust", "Sources", "Package.swift", "LICENSE", "Scripts/distribution.py", "Documentation/GX01-dependencies.tsv")
ZIP_LIMIT = 256 * 1024 * 1024
ROOT = Path(__file__).resolve().parents[1]


def command(*args, env=None, capture=True, cwd=ROOT, stderr=None):
    result = subprocess.run(args, cwd=cwd, env=env, check=True, text=True,
                            stdout=subprocess.PIPE if capture else None, stderr=stderr)
    return result.stdout.strip() if capture else None


def require(condition, message):
    if not condition:
        raise ValueError(message)


def json_bytes(value):
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_hashes():
    tracked = command("git", "ls-files", "-z", "--", *SOURCE_PATHS).split("\0")
    paths = sorted(filter(None, tracked))
    require("Rust/Cargo.lock" in paths and "Package.swift" in paths, "expected a source checkout")
    return {path: sha(ROOT / path) for path in paths}


def interface(header):
    abi = re.search(rb"^#define SGX_ABI_VERSION (\d+)$", header, re.M)
    require(abi is not None and int(abi[1]) == ABI, "unsupported bridge ABI")
    api = sorted(name.decode() for name in set(re.findall(rb"^(?:void|u?int32_t) (sgx_\w+)\(", header, re.M)))
    require("sgx_abi_version" in api, "ABI probe missing from the header")
    mask = 0
    for bit in re.findall(rb"^#define SGX_FEATURE_\w+ (\d+)u$", header, re.M):
        mask |= int(bit)
    return {"abi": ABI, "features": mask, "symbols": api}


def producer_env(work, revision_time):
    env = os.environ.copy()
    toolchain_bin = Path(command("rustup", "which", "--toolchain", TOOLCHAIN, "rustc")).parent
    registry = Path(env.get("CARGO_HOME", Path.home() / ".cargo")).resolve() / "registry"
    require(registry.is_dir(), "Cargo registry cache missing. Run make fetch first")
    for key in list(env):
        if key.startswith(("CARGO_", "RUSTC_", "RUSTDOC_", "CC_", "CFLAGS_")) or key in {
            "RUSTC", "RUSTDOC", "RUSTFLAGS", "SDKROOT", "TOOLCHAINS", "MACOSX_DEPLOYMENT_TARGET",
            "IPHONEOS_DEPLOYMENT_TARGET", "CC", "CFLAGS", "AR", "RANLIB",
        }:
            del env[key]
    cargo_home = work / "cargo"
    cargo_home.mkdir()
    (cargo_home / "registry").symlink_to(registry, target_is_directory=True)
    roots = ((ROOT / "Rust", "/swift-gitoxide/Rust"), (registry.parent, "/cargo"), (cargo_home, "/cargo"))
    flags = ["--remap-path-scope=object"] + [f"--remap-path-prefix={path}={name}" for path, name in roots]
    env.update(CARGO_HOME=str(cargo_home), CARGO_INCREMENTAL="0", SOURCE_DATE_EPOCH=revision_time,
               CARGO_ENCODED_RUSTFLAGS="\x1f".join(flags),
               PATH=str(toolchain_bin) + os.pathsep + env["PATH"], LC_ALL="C", ZERO_AR_DATE="1")
    return env


def cargo(env, *args):
    return command("rustup", "run", TOOLCHAIN, "cargo", *args, env=env)


def manifest(revision):
    return {"schemaVersion": "1.2", "artifacts": {"CGitoxideBridge": {
        "type": "staticLibrary", "version": revision["version"], "variants": [
            {"path": f'{item["target"]}/{ARCHIVE}', "supportedTriples": [item["triple"]],
             "staticLibraryMetadata": {"headerPaths": ["include"], "moduleMapPath": "include/module.modulemap"}}
            for item in revision["slices"]
        ],
    }}}


def elf_machines(archive):
    """Inspect ELF member headers without depending on a GNU host linker."""
    machines = set()
    with archive.open("rb") as file:
        require(file.read(8) == b"!<arch>\n", "expected a regular ar archive")
        while member := file.read(60):
            require(len(member) == 60 and member[58:] == b"`\n", "invalid ar member")
            size = int(member[48:58])
            start = file.tell()
            name = member[:16].strip()
            name_size = int(name[3:]) if name.startswith(b"#1/") else 0
            require(0 <= name_size <= size, "invalid ar member name")
            file.seek(start + name_size)
            ident = file.read(min(20, size - name_size))
            if ident.startswith(b"\x7fELF"):
                require(len(ident) == 20 and ident[4:6] == b"\x02\x01", "expected 64-bit little-endian ELF")
                machines.add(int.from_bytes(ident[18:20], "little"))
            file.seek(start + size + size % 2)
    return machines


def apple_prelink(target, raw, output, exports, work, env):
    work.mkdir()
    export_list = work / "exports.txt"
    export_list.write_text("".join(f"_{name}\n" for name in exports))
    sdk = command("xcrun", "--sdk", target.sdk, "--show-sdk-path", env=env)
    sdk_version = command("xcrun", "--sdk", target.sdk, "--show-sdk-version", env=env)
    obj = work / "CGitoxideBridge.o"
    command("xcrun", "--sdk", target.sdk, "clang", "-target", target.clang, "-isysroot", sdk,
            "-r", "-nostdlib", "-Wl,-all_load", f"-Wl,-exported_symbols_list,{export_list}", raw, "-o", obj, env=env)
    # Apple ld inserts a debug map with absolute archive paths even in release builds.
    command("xcrun", "strip", "-S", obj, env=env)
    command("xcrun", "libtool", "-static", "-D", "-o", output, obj, env=env)
    arch = command("xcrun", "lipo", "-archs", output, env=env)
    require(arch == target.arch, f"wrong archive architecture for {target.rust}")
    symbols = sorted(line for line in command("xcrun", "nm", "-gjU", obj, env=env).splitlines() if line.startswith("_"))
    require(symbols == ["_" + name for name in exports], f"wrong C exports for {target.rust}")
    commands = command("xcrun", "otool", "-l", obj, env=env)
    build = re.search(r"LC_BUILD_VERSION\s+cmdsize\s+\d+\s+platform\s+(\S+)\s+minos\s+(\S+)\s+sdk\s+(\S+)", commands)
    platform_ids = {"MACOS": "1", "IOS": "2", "IOSSIMULATOR": "7"}
    require(build and build[1] in (target.platform, platform_ids[target.platform])
            and build[2] == target.minimum and build[3] == sdk_version,
            f"unexpected deployment target or SDK for {target.rust}")
    imports = sorted({line for line in command("xcrun", "nm", "-uj", obj, env=env).splitlines() if line.startswith("_")})
    return {"format": "Mach-O", "platform": target.platform, "minimum": build[2], "sdk": build[3],
            "exports": symbols, "undefined": imports,
            "clang": command("xcrun", "clang", "--version", env=env).splitlines()[0]}


def build_slice(target, bundle, work, env, exports):
    rust = ROOT / "Rust" / "Cargo.toml"
    build = work / "target"
    command("rustup", "run", TOOLCHAIN, "cargo", "build", "--manifest-path", rust,
            "--locked", "--offline", "--release", "--target", target.rust, "--target-dir", build,
            env=env, capture=False)
    raw = build / target.rust / "release" / ARCHIVE
    output = bundle / target.rust / ARCHIVE
    output.parent.mkdir()
    if target.sdk:
        inspection = apple_prelink(target, raw, output, exports, work / target.rust, env)
    else:
        shutil.copyfile(raw, output)
        machine = {"aarch64": 183, "x86_64": 62}[target.arch]
        require(elf_machines(output) == {machine}, f"wrong ELF architecture for {target.rust}")
        inspection = {"format": "ELF", "machine": machine}
    return {"target": target.rust, "triple": target.swift, "bytes": output.stat().st_size, "inspection": inspection}


def all_packages(env, targets, notices):
    rust = ROOT / "Rust" / "Cargo.toml"
    meta = json.loads(cargo(env, "metadata", "--manifest-path", rust, "--locked", "--offline", "--format-version", "1"))
    packages = {(package["name"], package["version"]): package for package in meta["packages"] if package["source"]}
    root = next(package for package in meta["packages"] if package["id"] in meta["workspace_members"])
    with (ROOT / "Documentation/GX01-dependencies.tsv").open() as details:
        reviewed = {(row["package"], row["version"]): row for row in csv.DictReader(details, delimiter="\t")}
    selected = {}
    for target in targets:
        tree = cargo(env, "tree", "--manifest-path", rust, "--locked", "--offline", "--target", target.rust,
                     "--prefix", "none", "-e", "normal,build", "--format", "{p}|{f}")
        for line in tree.splitlines():
            node = re.match(r"([^ ]+) v([^| ]+)[^|]*\|(.*)", line.removesuffix(" (*)"))
            if node and (node[1], node[2]) in packages:
                selected.setdefault((node[1], node[2]), {}).setdefault(target.rust, set()).update(filter(None, node[3].split(",")))
    rows = []
    for key, features in sorted(selected.items()):
        package = packages[key]
        require(key in reviewed, f"unreviewed crate: {key[0]} {key[1]}")
        source = Path(package["manifest_path"]).parent
        files = [source / name for name in reviewed[key]["notice_inputs"].split(", ")]
        require(all(file.is_file() for file in files), f"missing reviewed notices for {key[0]} {key[1]}")
        destination = notices / "crates" / f"{key[0]}-{key[1]}"
        destination.mkdir(parents=True)
        for file in files:
            shutil.copyfile(file, destination / file.name)
        rows.append({"name": key[0], "version": key[1], "source": package["source"],
                     "declaredLicense": package["license"], "selectedLicense": reviewed[key]["selected_license"],
                     "features": {target: sorted(values) for target, values in sorted(features.items())},
                     "buildScript": any("custom-build" in target["kind"] for target in package["targets"]),
                     "notices": sorted(f"{destination.relative_to(notices.parent)}/{file.name}" for file in files)})
    return root["version"], rows


def record_audit(args, bundle):
    database = command("git", "-C", args.advisory_db, "rev-parse", "HEAD")
    raw = command(args.cargo_audit, "audit", "--file", ROOT / "Rust/Cargo.lock", "--db", args.advisory_db,
                  "--no-fetch", "--json")
    report = json.loads(raw)
    (bundle / "advisories.json").write_bytes(json_bytes({
        "databaseRevision": database, "scanner": command(args.cargo_audit, "--version"),
        "lockfileSha256": sha(ROOT / "Rust/Cargo.lock"), "vulnerabilities": report["vulnerabilities"],
        "warnings": report["warnings"],
    }))


def pack_zip(bundle, output):
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(bundle.rglob("*")):
            if path.is_file():
                member = zipfile.ZipInfo(path.relative_to(bundle.parent).as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
                member.create_system = 3
                member.external_attr = (stat.S_IFREG | 0o644) << 16
                archive.writestr(member, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)


def build(args):
    require(not command("git", "status", "--porcelain"), "build from a clean source checkout")
    revision = command("git", "rev-parse", "HEAD")
    revision_time = command("git", "show", "-s", "--format=%ct", "HEAD")
    source = source_hashes()
    args.output.resolve().mkdir(parents=True, exist_ok=True)
    targets = PROFILES[args.profile]
    with tempfile.TemporaryDirectory(prefix="gx04-", dir=args.output.resolve()) as temp:
        work = Path(temp)
        env = producer_env(work, revision_time)
        bundle = work / BUNDLE
        notices = bundle / "Notices"
        notices.mkdir(parents=True)
        shutil.copyfile(ROOT / "LICENSE", notices / "Swift-Gitoxide-LICENSE")
        shutil.copytree(ROOT / "Rust/include", bundle / "include")
        api = interface((bundle / HEADER).read_bytes())
        tool = command("rustup", "run", TOOLCHAIN, "rustc", "-vV", env=env)
        require(tool.startswith(f"rustc {TOOLCHAIN} "), "unexpected Rust toolchain")
        # Cargo's graph records only dependencies used by the selected targets.
        version, dependencies = all_packages(env, targets, notices)
        sysroot = Path(command("rustup", "run", TOOLCHAIN, "rustc", "--print", "sysroot", env=env))
        rust_docs = sysroot / "share/doc/rust"
        shutil.copytree(rust_docs / "licenses", notices / "rust/licenses")
        shutil.copyfile(rust_docs / "COPYRIGHT-library.html", notices / "rust/COPYRIGHT-library.html")
        (bundle / "dependencies.json").write_bytes(json_bytes(dependencies))
        record_audit(args, bundle)
        slices = [build_slice(target, bundle, work, env, api["symbols"]) for target in targets]
        info = {"profile": args.profile, "version": version, "revision": revision, "rustc": tool,
                "cargo": cargo(env, "--version"), "bridge": api, "inputs": source, "slices": slices}
        (bundle / "info.json").write_bytes(json_bytes(manifest(info)))
        info["files"] = {p.relative_to(bundle).as_posix(): sha(p) for p in sorted(bundle.rglob("*")) if p.is_file()}
        (bundle / "provenance.json").write_bytes(json_bytes(info))
        require(not command("git", "status", "--porcelain") and source == source_hashes(), "sources changed during build")
        archive = args.output.resolve() / f"CGitoxideBridge-{version}-{args.profile}.artifactbundle.zip"
        pack_zip(bundle, archive)
        archive.with_suffix(".zip.sha256").write_text(sha(archive) + "\n")
        print(f"{archive.name} {sha(archive)}")


def validate_archive(path, checksum, profile, expected_revision=None, destination=None):
    require(re.fullmatch(r"[0-9a-f]{64}", checksum) and sha(path) == checksum, "asset checksum mismatch")
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        require(len(members) <= 1024 and sum(item.file_size for item in members) <= ZIP_LIMIT, "asset exceeds extraction budget")
        paths = {item.filename for item in members}
        require(len(paths) == len(members), "duplicate archive path")
        for item in members:
            name = PurePosixPath(item.filename)
            require(name.parts[0:1] == (BUNDLE,) and len(name.parts) > 1 and ".." not in name.parts
                    and name.as_posix() == item.filename and "\\" not in item.filename
                    and stat.S_ISREG(item.external_attr >> 16), "invalid archive path or file type")

        def contents(name):
            return archive.read(f"{BUNDLE}/{name}")

        info = json.loads(contents("provenance.json"))
        targets = PROFILES[profile]
        require(info["profile"] == profile and [(item["target"], item["triple"]) for item in info["slices"]]
                == [(target.rust, target.swift) for target in targets], "missing or unexpected target slice")
        require(expected_revision is None or info["revision"] == expected_revision, "unexpected source revision")
        require(info["inputs"] == source_hashes(), "stale source inputs")
        require(json.loads(contents("info.json")) == manifest(info), "invalid SwiftPM manifest")
        require(paths == {f"{BUNDLE}/{name}" for name in [*info["files"], "provenance.json"]}, "missing or unexpected asset entry")
        require(info["bridge"] == interface(contents(HEADER)), "bridge ABI mismatch")
        for target in targets:
            require(f"{target.rust}/{ARCHIVE}" in info["files"], "missing target archive")
        for file, digest in info["files"].items():
            require(hashlib.sha256(contents(file)).hexdigest() == digest, f"asset entry checksum mismatch: {file}")
        if destination is not None:
            require(not destination.exists(), "extraction destination already exists")
            destination.mkdir(parents=True)
            archive.extractall(destination)
    return info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    builder = commands.add_parser("build")
    builder.add_argument("--output", type=Path, required=True)
    builder.add_argument("--profile", choices=PROFILES, required=True)
    builder.add_argument("--cargo-audit", type=Path, required=True)
    builder.add_argument("--advisory-db", type=Path, required=True)
    verify = commands.add_parser("verify")
    verify.add_argument("archive", type=Path)
    verify.add_argument("--checksum", required=True)
    verify.add_argument("--profile", choices=PROFILES, required=True)
    verify.add_argument("--revision")
    verify.add_argument("--extract", type=Path)
    args = parser.parse_args()
    if args.action == "build":
        build(args)
    else:
        info = validate_archive(args.archive, args.checksum, args.profile, args.revision, args.extract)
        print(f"Verified {args.archive.name} for ABI {info['bridge']['abi']} and source {info['revision']}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        sys.exit(f"Distribution check failed: {error}")
