# Swift-Gitoxide

A Swift 6 package for local Git operations backed by a Rust static library.

**Bootstrap stage.** Today the public Swift module parses canonical Git object names through the compiled Rust bridge. Repository access starts in [GX01](https://github.com/ThorFuchs/Swift-Gitoxide/issues/1). This snapshot has no gix dependency and ships no prebuilt releases.

## Run from a clean checkout

Use Swift 6.4, Rust 1.94 or newer (Cargo, rustfmt and Clippy), Python 3 and Make. The initial local build was exercised on Apple Silicon. The manifest uses Swift tools 6.2. Older compiler compatibility and additional platform slices need separate qualification.

```sh
make check
```

This runs the Rust tests, builds the local SwiftPM artifact bundle, runs Swift Testing, executes a separate release-mode consumer and checks Rust formatting and lints. The bootstrap has zero third-party Cargo dependencies and works offline with the toolchains installed.

Run `make bridge` **before** opening in Xcode or invoking `swift test` directly. Rebuild the bridge after Rust or header changes. The artifact is generated locally and excluded from Git.

```swift
import SwiftGitoxide

let id = try GitObjectID(hex: "0123456789abcdef0123456789abcdef01234567")
print(id.description)
```

A parsed name says nothing about object existence, ancestry or access rights. See the [standalone SwiftPM consumer](Examples/Consumer).

## Design

The Swift target owns public value types and typed errors. A narrow, versioned C interface separates it from Rust and, in GX01, from Gitoxide. No Rust types cross this interface. The local profile starts with explicit bare repositories, immutable candidate commits and conditional updates to a single direct reference.

Read the [bridge blueprint](Documentation/Bridge.md), [contributor instructions](AGENTS.md) and [first session brief](Documentation/Start.md).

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
