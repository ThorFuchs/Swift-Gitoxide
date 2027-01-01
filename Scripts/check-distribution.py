#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise the extracted macOS artifact in a clean Swift-only package."""

import argparse
import copy
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile

from distribution import ABI, ARCHIVE, BUNDLE, HEADER, PROFILES, ROOT, TOOLCHAIN, command, json_bytes, require, sha, validate_archive


def must_fail(check, reason):
    try:
        check()
    except ValueError as error:
        require(reason in str(error), f"wrong negative result: {error}")
        print(f"Rejected {reason}")
        return
    raise ValueError(f"accepted invalid asset: {reason}")


def rejection_checks(archive, checksum, revision, work):
    def validate(file, digest):
        return validate_archive(file, digest, "macos", revision)

    invalid = "0" * 64 if checksum != "0" * 64 else "1" * 64
    must_fail(lambda: validate(archive, invalid), "asset checksum mismatch")
    with zipfile.ZipFile(archive) as original:
        def altered(label, change, reason):
            path = work / f"{label}.zip"
            with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as output:
                for member in original.infolist():
                    payload = change(member.filename, original.read(member.filename))
                    if payload is not None:
                        output.writestr(copy.copy(member), payload)
            must_fail(lambda: validate(path, sha(path)), reason)

        def wrong_inputs(name, payload):
            if name.endswith("/provenance.json"):
                value = json.loads(payload)
                value["inputs"]["Rust/Cargo.lock"] = "0" * 64
                return json_bytes(value)
            return payload

        def omit_slice(name, payload):
            return None if name == f"{BUNDLE}/x86_64-apple-darwin/{ARCHIVE}" else payload

        def wrong_abi(name, payload):
            return payload.replace(b"#define SGX_ABI_VERSION 1", b"#define SGX_ABI_VERSION 99") if name == f"{BUNDLE}/{HEADER}" else payload

        altered("stale", wrong_inputs, "stale source inputs")
        altered("missing-slice", omit_slice, "missing or unexpected asset entry")
        altered("wrong-abi", wrong_abi, "unsupported bridge ABI")


def link_probe(target, library, include, out, env, features):
    """The second archive is deliberately a plain Rust staticlib."""
    directory = out / target.arch
    directory.mkdir()
    rust = directory / "second.rs"
    rust.write_text('''#[no_mangle]
pub extern "C" fn gx04_second_rust(value: u32) -> u32 {
    let data = std::hint::black_box(vec![value, 1]);
    data.into_iter().sum()
}
''')
    second = directory / "libSecondRust.a"
    command("rustup", "run", TOOLCHAIN, "rustc", "--crate-type", "staticlib", "--target", target.rust,
            "--crate-name", "gx04_second", rust, "-o", second)
    host = directory / "host.c"
    host.write_text(f'''#include "CGitoxideBridge.h"
extern uint32_t gx04_second_rust(uint32_t);
int main(void) {{
    return sgx_abi_version() == {ABI} && sgx_bridge_features_v1() == {features}
        && gx04_second_rust(41) == 42 ? 0 : 1;
}}
''')
    sdk = command("xcrun", "--sdk", "macosx", "--show-sdk-path", env=env)
    executable = directory / "link-probe"
    command("xcrun", "clang", "-target", target.clang, "-isysroot", sdk, "-I", include, host,
            f"-Wl,-force_load,{library}", f"-Wl,-force_load,{second}", "-o", executable, env=env)
    command("/usr/bin/arch", "-" + target.arch, executable, env=env)
    return executable.stat().st_size


def clean_build(work, package, target, info, with_link_probe):
    home = work / f"home-{target.arch}"
    home.mkdir()
    tmp = home / "tmp"
    tmp.mkdir()
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(home), "TMPDIR": str(tmp), "LC_ALL": "C",
           "CLANG_MODULE_CACHE_PATH": str(home / "clang-cache"),
           "SWIFTPM_MODULECACHE_OVERRIDE": str(home / "clang-cache")}
    for executable in ("cargo", "rustc", "rustup", "brew"):
        require(shutil.which(executable, path=env["PATH"]) is None, f"unexpected {executable} in consumer PATH")
    require(not (package / "Rust").exists(), "Rust sources present in the consumer checkout")
    consumer = package / "Examples/Consumer"
    args = ("/usr/bin/swift", "build", "--package-path", consumer, "--scratch-path", work / f"swift-{target.arch}",
            "--triple", target.swift + target.minimum, "--build-system", "native", "-c", "release")
    command(*args, "--product", "GitoxideConsumer", env=env, capture=False, cwd=consumer)
    executable = Path(command(*args, "--show-bin-path", env=env, cwd=consumer)) / "GitoxideConsumer"
    require(command("xcrun", "lipo", "-archs", executable, env=env) == target.arch, "unexpected consumer architecture")
    linkage = command("xcrun", "otool", "-L", executable, env=env).splitlines()[1:]
    dependencies = [line.strip().split()[0] for line in linkage]
    require(all(dep.startswith(("/usr/lib/", "/System/Library/", "@rpath/libswift")) for dep in dependencies),
            "unexpected non-system consumer linkage")
    # Repository fixtures require hard links and a Unix filesystem, even if the build output is on exFAT.
    with tempfile.TemporaryDirectory(prefix="gx04-fixtures-", dir="/private/tmp") as fixtures:
        fixtures_env = env | {"TMPDIR": fixtures}
        command("/usr/bin/python3", "-B", consumer / "check.py", executable,
                env=fixtures_env, capture=False, cwd=consumer)
    report = {"arch": target.arch, "swift": command("/usr/bin/swift", "--version", env=env, cwd=consumer),
              "consumerBytes": executable.stat().st_size, "dynamicDependencies": dependencies, "consumerPath": env["PATH"]}
    if with_link_probe:
        bundle = package / "Artifacts" / BUNDLE
        report["probeBytes"] = link_probe(target, bundle / target.rust / ARCHIVE, bundle / "include",
                                          work, env, info["bridge"]["features"])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--checksum", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--with-link-probe", action="store_true", help="also build and link a second Rust staticlib on the producer")
    args = parser.parse_args()
    require(sys.platform == "darwin", "run this consumer check on macOS")
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=False)
    package = args.output / "Swift-Gitoxide"
    package.mkdir()
    info = validate_archive(args.archive, args.checksum, "macos", args.revision, package / "Artifacts")
    rejection_checks(args.archive, args.checksum, args.revision, args.output)
    shutil.copyfile(ROOT / "Package.swift", package / "Package.swift")
    shutil.copytree(ROOT / "Sources/SwiftGitoxide", package / "Sources/SwiftGitoxide")
    # The package manifest declares a test target, so retain its layout as well.
    shutil.copytree(ROOT / "Tests", package / "Tests")
    shutil.copytree(ROOT / "Examples/Consumer", package / "Examples/Consumer",
                    ignore=shutil.ignore_patterns(".build", ".swiftpm", "__pycache__", "._*"))
    architectures = [target for target in PROFILES["macos"] if target.arch == platform.machine()
                     or subprocess.run(["/usr/bin/arch", "-" + target.arch, "/usr/bin/true"], capture_output=True).returncode == 0]
    for target in PROFILES["macos"]:
        if target not in architectures:
            print(f"No execution environment for macOS {target.arch}")
    require(architectures, "no executable macOS slice")
    results = [clean_build(args.output, package, target, info, args.with_link_probe) for target in architectures]
    (args.output / "consumer-report.json").write_bytes(json_bytes(results))
    print("Clean SwiftPM consumer verified for " + ", ".join(item["arch"] for item in results))
    if args.with_link_probe:
        print("Second Rust static library linked and ran on each verified architecture")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        sys.exit(f"Consumer check failed: {error}")
