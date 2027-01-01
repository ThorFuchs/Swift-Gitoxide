# A reusable Rust bridge for SwiftPM

## Ownership

| Layer | Responsibility |
|---|---|
| SwiftGitoxide | Native values, typed failures and bounded API calls. Keep the module independent of application code. |
| CGitoxideBridge | Stable symbol prefix, ABI version, fixed-width status codes and explicit byte lengths. The C header and module map are the interface. |
| Rust | Validate inputs, bound allocations, contain panics, own engine state and translate errors. Pin upstream dependencies here. |
| Packaging | Build a static archive per target and publish only verified, checksum-pinned bundles. |
| External consumer | Compile, link and execute against the same public product an application uses. |

## ABI v1

Calls check ABI version 1. The repository call also checks the `SGX_FEATURE_BARE_MAIN_TIP` bit from `sgx_bridge_features_v1`. The version stays at 1 for the additive entry points. SwiftPM clients that reference the new symbols need a bridge built with the new header and archive.

A successful decode copies exactly 20 bytes from a validated 40-byte lowercase hexadecimal object name. The main-tip call copies exactly 20 bytes from the direct `refs/heads/main` target. Swift owns both buffers and Rust borrows them for one synchronous call. Outputs stay untouched on failure. The [ABI header](../Rust/include/CGitoxideBridge.h) defines the stable status codes. The Swift API maps known statuses to `GitoxideError` and other statuses to `bridgeFailure`.

Every future function that can panic needs an unwind boundary and a documented error mapping. Catching a panic cannot recover an invalid pointer, an abort or exhaustion. Keep allocations bounded, reject invalid sizes before access, and define an explicit release operation before introducing any Rust-owned result buffer. Never assume a thread-local repository handle stays on one thread across a Swift suspension.

## GX01 read path

Rust walks the exact absolute directory one component at a time with descriptor-relative opens and no symlink following. It checks repository layout and feeds bounded file contents to the Gitoxide config and reference parsers. The config parser uses its no-include entry point. The reference parser reads the named record directly, with loose storage taking precedence over packed storage. Filesystem resolution stays in the bridge, so Gitoxide's path-based repository open, object database and replacement machinery are outside this call. No repository handle or borrowed buffer crosses a Swift suspension. See the [qualified profile and GX02 handoff](GX01.md).

## GX02 object operations

`SGX_FEATURE_LOCAL_OBJECTS` adds object and candidate calls under ABI v1. A call opens the same validated bare layout and keeps its object directory and optional pack directory descriptors until it returns. Gitoxide decodes bounded buffers from those descriptors and serializes candidate trees and commits. An explicit release function frees each Rust-owned response after Swift copies it. Cancellation is checked between bounded work units with a synchronous callback. The [GX02 profile](GX02.md) specifies limits, layout and publication boundaries.

## GX03 reference publication

`SGX_FEATURE_CONDITIONAL_REFERENCES` adds direct ref observation and single-branch conditional publication under ABI v1. The write path holds the Git-compatible packed and loose ref locks during the comparison, validates the target commit, and atomically installs one loose ref. It preserves the previous ID on success, duplicate creation and stale bases. The [GX03 profile](GX03.md) specifies ownership requirements, cancellation, durability and lost acknowledgement handling.

## Git contract to qualify

1. Open a validated bare directory explicitly and limit the configuration sources. Validate roots, alternate object stores, replacement refs, links and related repositories before accepting them. Disable external programs and implicit discovery. No global process configuration changes.
2. Keep reading a single object independent of enumerating the entire repository. Carry a revision through paged output. Reject unsupported modes and ambiguous paths. Treat reachability as a separate check from object existence.
3. Build the tree and candidate commit without publishing a ref. Supply identity and time explicitly. The protected update advances a single existing direct ref from an exact expected object ID.
4. Distinguish a missing ref, stale value, busy lock, duplicate creation and an unknown write outcome. Reconcile ambiguous outcomes under the caller's authority. A group of files or an external database does not share the atomicity of a single ref update.

The pinned gix-ref 0.70.0 `MustNotExist` transaction accepts an identical existing target and records that previous target. The GX01 Rust test exercises the identical-target and differing-target cases in a synthetic bare repository. GX03 uses Gitoxide ref parsing and the `MustExistAndMatch` expectation with its own descriptor-relative lock transaction. It rejects every observed direct ID for strict create-only semantics. A preflight lookup alone introduces a race. Re-test upstream behavior for each pin. [Transaction preparation](https://github.com/GitoxideLabs/gitoxide/blob/541b4db0a59644b617a8b706b83af23e0b17f7f3/gix-ref/src/store/file/transaction/prepare.rs#L115-L169), [previous value](https://github.com/GitoxideLabs/gitoxide/blob/541b4db0a59644b617a8b706b83af23e0b17f7f3/gix-ref/src/transaction/mod.rs#L90-L110).

## Repeatable packaging

Use [Swift-Typst](https://github.com/ThorFuchs/Swift-Typst) as the example for separating platform bundles and [Swift-VectorKit](https://github.com/ThorFuchs/Swift-VectorKit) for Apple symbol isolation. Keep each project's artifact and ABI identifiers distinct.

The bootstrap script builds one host slice, records the toolchain and hashes the lockfile, manifest, sources, headers and archive. Its local artifact bundle is replaceable. It is not a distributable multi-target package. GX04 requires per-target provenance, a clean consumer without Rust, platform and symbol inspection, third-party notices and checksums for the final archives. Qualify iOS and Linux independently. Repository I/O requires its own platform tests.

A later release manifest should resolve immutable verified binary assets by default. Keep a documented explicit local build path for contributors. Run the external consumer against both local and packaged variants before updating any release pin.
