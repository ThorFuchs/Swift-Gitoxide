# Pinned GX01 release consumer

The [GX02 consumer pin](GX02.md) covers object reads and unpublished commit candidates.
The [GX03 consumer pin](GX03.md) covers create-only, exact-base publication and lost replies.
The [GX05 parity suite](GX05.md) cross-checks both object and reference operations with Git CLI.

This SwiftPM executable imports `SwiftGitoxide` and validates the public read contract against synthetic bare repositories. The pin fixes both the consumer source and the library it builds, including `Rust/Cargo.lock`. The consumer uses a path dependency within that detached source checkout so the bridge can be built locally.

On macOS arm64, use Swift 6.4.2, Rust 1.95.0, Make, Python 3.9 or newer and Git. The evidence run used Python 3.15.3 and Git 2.56.0. From a directory where you can create a checkout, run the following commands.

```sh
revision=c551f5bb1f57466b2038b239fe5973c3e513abee
git init swift-gitoxide-gx01
cd swift-gitoxide-gx01
git fetch --depth 1 https://github.com/ThorFuchs/Swift-Gitoxide.git "$revision"
git switch --detach "$revision"

rustup toolchain install 1.95.0 --profile minimal --component rustfmt --component clippy
export PATH="$(dirname "$(rustup which --toolchain 1.95.0 cargo)"):$PATH"
make fetch
make check
```

Use `make consumer` after fetching to run just the standalone release executable and fixture harness. The harness runs the consumer with an empty `PATH` and calls Git separately to check the reference targets and a generated commit. The pinned run covers 46 fixture cases, ten environment overrides and one access-denied case on non-root hosts. It checks modes, file contents and directory inventory before and after the consumer runs.

## Swift contract exercised by the pin

| Declaration | Release consumer evidence |
| --- | --- |
| `GitRepository.mainTip(at path: String) throws(GitoxideError) -> GitObjectID` | Compiles against an explicitly typed `@Sendable` function value. Handles the result as `Result<GitObjectID, GitoxideError>` and checks concurrent calls for the same result. Loose and packed `refs/heads/main` succeed. |
| `GitObjectID.init(hex: String) throws` | A canonical SHA-1 object name round-trips. The uppercase input throws `GitoxideError.invalidObjectID`. |
| `GitObjectID.bytes: [UInt8]` and `GitObjectID.description: String` | The decoded identifier has 20 bytes and describes the original lowercase hexadecimal name. |

The harness exercises these repository errors through the public module.

| Input | Observed `GitoxideError` |
| --- | --- |
| Relative path or excessive UTF-8 input | `invalidRepositoryPath`, `resourceLimitExceeded` |
| Missing root, non-bare root, child of a bare repository | `repositoryNotFound`, `notBareRepository` |
| Redirected storage, symlink, hard link, special file or denied config access | `pathRedirection`, `accessDenied` |
| Invalid config, include, worktree directive or explicit Git environment override | `unsafeRepositoryConfiguration`, `environmentOverride` |
| Non-SHA-1 repository or unsupported extension or ref storage | `unsupportedObjectFormat`, `unsupportedRepositoryFormat` |
| Missing, symbolic, malformed or duplicate main ref | `referenceNotFound`, `symbolicReference`, `malformedReference` |
| Config, loose ref or packed refs beyond its byte budget | `resourceLimitExceeded` |

`incompatibleBridge`, `bridgeFailure` and `repositoryIO` are public defensive outcomes without fault-injection coverage in GX01. See the [qualified repository profile and GX02 handoff](../../Documentation/GX01.md).
