# Swift-Gitoxide

A Swift 6 package for local Git operations backed by a Rust static library.

The public Swift module reads local bare SHA-1 repositories through Gitoxide, builds immutable commit candidates, and conditionally publishes a single direct branch. Build the host artifact locally from the pinned Rust sources.

## Run from a clean checkout

Use Swift 6.4, Rust 1.95.0 (Cargo, rustfmt and Clippy), Python 3.9 or newer, Make and Git for the test oracle. The manifest declares Swift tools 6.2. See the [GX01 qualification record](Documentation/GX01.md) for tested versions and platforms.

```sh
rustup toolchain install 1.95.0 --profile minimal --component rustfmt --component clippy
export PATH="$(dirname "$(rustup which --toolchain 1.95.0 cargo)"):$PATH"
make fetch
make check
```

`make fetch` prepares the Cargo cache from `Rust/Cargo.lock`. `make check` runs Rust tests, builds the local SwiftPM artifact bundle, runs Swift Testing, executes a separate release-mode consumer and checks Rust formatting and lints. The Rust build and checks use `--locked --offline`.

Run `make bridge` **before** opening in Xcode or invoking `swift test` directly. Rebuild the bridge after Rust or header changes. The artifact is generated locally and excluded from Git. The [GX04 distribution guide](Documentation/GX04.md) covers building reproducible multi-target candidates and consuming them without Rust.

```swift
import SwiftGitoxide

let tip = try GitRepository.mainTip(at: "/absolute/path/to/repository.git")
print(tip)
```

The path must name the bare directory itself and use symlink-free absolute components. The operation returns the recorded object ID. Callers need separate checks for object existence and ancestry. The [pinned release consumer](Examples/Consumer/README.md) records the exact checkout, public signatures and observed errors.

GX02 reads object headers, commit metadata, paths and tree pages at explicit commit IDs. Candidate creation writes loose objects and returns an unattached commit ID. See the [object and candidate profile](Documentation/GX02.md).

GX03 publishes an existing commit with `createOnly` or `compareAndSwap`. The caller must reconcile an unknown publication outcome before another mutation. See the [conditional publication profile](Documentation/GX03.md).

## Design

The Swift target owns public value types and typed errors. A versioned C interface separates it from the Rust engine. Explicit bare repository reads, immutable candidate creation, and conditional writes to a single direct reference have separate entry points.

Read the [bridge blueprint](Documentation/Bridge.md), [contributor instructions](AGENTS.md) and [first session brief](Documentation/Start.md).

Run the [GX06 repository benchmarks](Documentation/GX06.md) to measure validated reads, history traversal and conditional writes on repeatable synthetic fixtures.
Run the [GX07 sandbox reader](Documentation/GX07.md) to exercise read-only access to a bare repository selected in macOS.

## Qualification plan

| Issue | Deliverable |
|---|---|
| [GX01 · #1](https://github.com/ThorFuchs/Swift-Gitoxide/issues/1) | Pin gix and open one isolated bare repository from Swift |
| [GX02 · #2](https://github.com/ThorFuchs/Swift-Gitoxide/issues/2) | Read objects and build immutable candidate commits |
| [GX03 · #3](https://github.com/ThorFuchs/Swift-Gitoxide/issues/3) | Enforce create-only references and conditional publication under contention |
| [GX04 · #4](https://github.com/ThorFuchs/Swift-Gitoxide/issues/4) | Make the Rust-to-Swift binary distribution reproducible |
| [GX05 · #5](https://github.com/ThorFuchs/Swift-Gitoxide/issues/5) | Verify backend compatibility in a standalone Swift consumer |
| [GX06 · #6](https://github.com/ThorFuchs/Swift-Gitoxide/issues/6) | Measure large repositories and long histories with repeatable fixtures |
| [GX07 · #7](https://github.com/ThorFuchs/Swift-Gitoxide/issues/7) | Qualify the embedded bridge in a sandboxed macOS consumer |

## License

[Apache License 2.0](LICENSE). See [third-party policy](THIRD-PARTY.md) before adding or distributing dependencies.
