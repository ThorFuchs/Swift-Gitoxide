#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
package="$root/Examples/SandboxReader"
output="$root/.build/gx07"
bundle="$output/GX07Reader.app"
product="GX07Reader"
mode="run"

case "${1:-}" in
    --build-only|--verify|--debug|--logs|--telemetry)
        mode="$1"
        shift
        ;;
esac
if [[ "${1:-}" == --prebuilt-bridge ]]; then
    shift
    if [[ ! -f "$root/Artifacts/CGitoxideBridge.artifactbundle/info.json" ]]; then
        echo 'Extract the verified CGitoxideBridge artifact bundle before using --prebuilt-bridge.' >&2
        exit 2
    fi
else
    export PATH="$(dirname "$(rustup which --toolchain 1.95.0 cargo)"):$PATH"
    make -C "$root" bridge
fi
build=(swift build --package-path "$package" --scratch-path "$output/swift" -c release)
"${build[@]}" --product "$product"
binary="$("${build[@]}" --show-bin-path)/$product"

stage="$(mktemp -d "$output/stage.XXXXXX")"
trap 'rm -rf "$stage"' EXIT
staged="$stage/$product.app"
mkdir -p "$staged/Contents/MacOS"
cp -X "$binary" "$staged/Contents/MacOS/$product"
cp -X "$package/Support/Info.plist" "$staged/Contents/Info.plist"
/usr/bin/codesign --force --sign - --entitlements "$package/Support/SandboxReader.entitlements" "$staged"
/usr/bin/codesign --verify --strict "$staged"
/usr/bin/codesign --display --xml --entitlements - "$staged" > "$stage/entitlements.plist"
python3 -B - "$stage/entitlements.plist" <<'PY'
import plistlib
from pathlib import Path
import sys

expected = {
    "com.apple.security.app-sandbox": True,
    "com.apple.security.files.user-selected.read-only": True,
    "com.apple.security.files.bookmarks.app-scope": True,
}
observed = plistlib.loads(Path(sys.argv[1]).read_bytes())
if observed != expected:
    sys.exit("The signed host does not have the requested read-only App Sandbox profile")
PY

if [[ "$mode" != --build-only ]]; then
    /usr/bin/pkill -x "$product" 2>/dev/null || true
fi
rm -rf "$bundle"
mv "$staged" "$bundle"

if [[ "$mode" == --build-only ]]; then
    printf '%s\n' "$bundle"
    exit 0
fi
launch=(/usr/bin/env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin /usr/bin/open -n "$bundle")
if [[ $# -eq 0 ]]; then
    "${launch[@]}"
else
    "${launch[@]}" --args "$@"
fi
case "$mode" in
    --verify|--debug)
        for _ in {1..5}; do
            if pid="$(/usr/bin/pgrep -n -x "$product")"; then
                if [[ "$mode" == --debug ]]; then
                    lldb -p "$pid"
                else
                    printf 'Running %s (%s)\n' "$product" "$pid"
                fi
                exit 0
            fi
            sleep 1
        done
        exit 1
        ;;
    --logs|--telemetry)
        /usr/bin/log stream --info --style compact --predicate \
            'subsystem == "io.github.ThorFuchs.SwiftGitoxide.SandboxReader"'
        ;;
esac
