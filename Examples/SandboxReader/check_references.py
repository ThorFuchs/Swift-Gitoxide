#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run the external consumer's object and reference suites in App Sandbox."""

import argparse
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Consumer"))
from generated_git import inventory, make_bare_repository
from object_cases import run as run_object_cases
from reference_cases import commits, run as run_reference_cases


IDENTIFIER = "io.github.ThorFuchs.SwiftGitoxide.ReferenceQualification"
ENTITLEMENTS = {"com.apple.security.app-sandbox": True}
CONSUMER_ENV = {"PATH": "", "LC_ALL": "C"}


def signed_consumer(source, directory):
    bundle = directory / "GX07ReferenceQualification.app"
    executable = bundle / "Contents/MacOS/GitoxideConsumer"
    executable.parent.mkdir(parents=True)
    shutil.copyfile(source, executable)
    executable.chmod(0o755)
    info = {
        "CFBundleIdentifier": IDENTIFIER,
        "CFBundleExecutable": executable.name,
        "CFBundlePackageType": "APPL",
        "LSMinimumSystemVersion": "14.0",
    }
    (bundle / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
    profile = directory / "Sandbox.entitlements"
    profile.write_bytes(plistlib.dumps(ENTITLEMENTS))
    subprocess.run(
        ["/usr/bin/codesign", "--sign", "-", "--entitlements", profile, bundle], check=True,
    )
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", bundle], check=True)
    signed = subprocess.check_output(
        ["/usr/bin/codesign", "--display", "--xml", "--entitlements", "-", bundle],
        stderr=subprocess.DEVNULL,
    )
    if plistlib.loads(signed) != ENTITLEMENTS:
        raise RuntimeError("The signed consumer does not have the requested App Sandbox profile")
    return executable


def check_outside(executable, directory):
    outside = make_bare_repository(directory / "outside.git")
    base, _, _ = commits(outside)
    (outside / "refs/heads/main").write_text(base + "\n")
    before = inventory(outside)
    for arguments in ([outside], ["--refs", "create", outside, "refs/heads/proposal", base]):
        result = subprocess.run([executable, *arguments], env=CONSUMER_ENV, check=True,
                                timeout=15, text=True, capture_output=True)
        if result.stdout != "error accessDenied\n" or result.stderr:
            raise RuntimeError("The signed consumer did not deny an out-of-container operation")
    if inventory(outside) != before:
        raise RuntimeError("The signed consumer changed the out-of-container fixture")
    print("External fixture: reads and reference creation denied, inventory unchanged")


def check_inside(executable, directory):
    data = Path.home() / "Library" / "Containers" / IDENTIFIER / "Data"
    data = data.resolve(strict=True)
    temp = (data / "tmp").resolve(strict=True)
    if temp.parent != data or not temp.is_dir():
        raise RuntimeError("The App Sandbox container does not have a private temporary directory")
    oracle_home = directory / "oracle-home"
    oracle_home.mkdir()
    git_env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C",
        "HOME": str(oracle_home), "XDG_CONFIG_HOME": str(oracle_home), "GIT_CONFIG_NOSYSTEM": "1",
    }
    with tempfile.TemporaryDirectory(prefix="gx07-refs-", dir=temp) as path:
        root = Path(path).resolve()

        def fixture(name, **options):
            return make_bare_repository(root / name, **options)

        run_object_cases(executable, CONSUMER_ENV, "/usr/bin/git", git_env, fixture)
        run_reference_cases(executable, CONSUMER_ENV, "/usr/bin/git", git_env, fixture)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("consumer", type=Path, help="the release GitoxideConsumer executable")
    args = parser.parse_args()
    if sys.platform != "darwin" or os.geteuid() == 0:
        parser.error("The sandbox and ownership checks require macOS and a non-root user")
    with tempfile.TemporaryDirectory(prefix="gx07-ref-host-", dir="/private/tmp") as path:
        directory = Path(path)
        executable = signed_consumer(args.consumer.resolve(strict=True), directory)
        check_outside(executable, directory)
        check_inside(executable, directory)


if __name__ == "__main__":
    main()
