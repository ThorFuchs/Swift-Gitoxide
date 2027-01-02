#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise path rejections in a disposable copy of the signed sandbox reader."""

import argparse
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
import uuid


HERE = Path(__file__).resolve().parent
ENTITLEMENTS = HERE / "Support" / "SandboxReader.entitlements"
EXECUTABLE = Path("Contents/MacOS/GX07Reader")
ENVIRONMENT = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"}


def make_repository(parent):
    output = subprocess.check_output(
        [sys.executable, "-B", str(HERE / "make_fixture.py"), "--parent", str(parent)], text=True
    )
    return Path(output.strip())


def verify_signature(bundle):
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", bundle], check=True)
    observed = subprocess.check_output(
        ["/usr/bin/codesign", "--display", "--xml", "--entitlements", "-", bundle],
        stderr=subprocess.DEVNULL,
    )
    if plistlib.loads(observed) != plistlib.loads(ENTITLEMENTS.read_bytes()):
        raise RuntimeError("The reader does not have the expected sandbox entitlements")


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def wait_for_line(events, marker, description):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        lines = os.pread(events.fileno(), 64 * 1024, 0).decode(errors="replace").splitlines()
        for line in lines:
            if marker in line:
                return line
        time.sleep(0.1)
    raise RuntimeError(f"Timed out waiting for {description}")


def probe(bundle, path, session, events, description, expected):
    reader = subprocess.Popen(
        [bundle / EXECUTABLE, "--probe", path, "--bookmark-test", session],
        env=ENVIRONMENT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        line = wait_for_line(events, f"GX07Reader[{reader.pid}:", description)
        outcome = line.rsplit(f"Bookmark {session}: ", 1)[-1]
        if outcome != expected:
            raise RuntimeError(f"{description}: expected {expected!r}, received {outcome!r}")
        print(f"{description}: {outcome}")
    finally:
        stop(reader)


def check(source, root, events):
    verify_signature(source)
    bundle = root / "GX07PathProbe.app"
    subprocess.run(["/usr/bin/ditto", source, bundle], check=True)
    resources = bundle / "Contents/Resources"
    valid = make_repository(resources)
    outside = make_repository(root)

    linked_parent = resources / "linked-parent"
    linked_parent.symlink_to(valid.parent.name, target_is_directory=True)

    linked_head = resources / "linked-head.git"
    shutil.copytree(valid, linked_head)
    (linked_head / "HEAD").rename(linked_head / "original-head")
    (linked_head / "HEAD").symlink_to("original-head")

    redirected = resources / "redirected.git"
    shutil.copytree(valid, redirected)
    (redirected / "commondir").write_text(f"../{valid.parent.name}/{valid.name}\n")

    denied_parent = resources / "denied-parent"
    denied = denied_parent / "Selected.git"
    shutil.copytree(valid, denied)

    subprocess.run(
        ["/usr/bin/codesign", "--force", "--sign", "-", "--entitlements", ENTITLEMENTS, bundle],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    verify_signature(bundle)

    session = str(uuid.uuid4()).upper()
    predicate = ("subsystem == 'io.github.ThorFuchs.SwiftGitoxide.SandboxReader' AND "
                 f"eventMessage BEGINSWITH 'Bookmark {session}: unscoped probe'")
    stream = subprocess.Popen(
        ["/usr/bin/log", "stream", "--style", "compact", "--predicate", predicate],
        env=ENVIRONMENT, stdout=events, stderr=subprocess.STDOUT,
    )
    try:
        wait_for_line(events, "Filtering the log data", "the unified log stream")
        cases = (
            ("Embedded repository", valid, "unscoped probe succeeded"),
            ("Missing repository", resources / "missing.git", "unscoped probe: repositoryNotFound"),
            ("External repository without selection", outside, "unscoped probe: accessDenied"),
            ("Symlinked ancestor", linked_parent / valid.name, "unscoped probe: pathRedirection"),
            ("Symlinked HEAD", linked_head, "unscoped probe: pathRedirection"),
            ("Redirected storage", redirected, "unscoped probe: pathRedirection"),
            ("Searchable ancestor", denied, "unscoped probe succeeded"),
        )
        for description, path, expected in cases:
            probe(bundle, path, session, events, description, expected)

        mode = denied_parent.stat().st_mode & 0o777
        denied_parent.chmod(0)
        try:
            probe(bundle, denied, session, events, "Denied ancestor search", "unscoped probe: accessDenied")
        finally:
            denied_parent.chmod(mode)
        verify_signature(bundle)
    finally:
        stop(stream)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, help="GX07Reader.app built with script/build_and_run.sh --build-only")
    args = parser.parse_args()
    if sys.platform != "darwin" or os.geteuid() == 0:
        parser.error("The sandbox and search-permission checks require macOS and a non-root user")
    if not (args.bundle / EXECUTABLE).is_file():
        parser.error("The input bundle must contain GX07Reader")
    with tempfile.TemporaryDirectory(prefix="gx07-paths-", dir="/private/tmp") as directory:
        with tempfile.TemporaryFile(dir=directory) as events:
            check(args.bundle.resolve(), Path(directory), events)


if __name__ == "__main__":
    main()
