# A reusable Rust bridge for SwiftPM

## Ownership

| Layer | Responsibility |
|---|---|
| SwiftGitoxide | Native values, typed failures and bounded API calls. Keep the module independent of application code. |
| CGitoxideBridge | Stable symbol prefix, ABI version, fixed-width status codes and explicit byte lengths. The C header and module map are the interface. |
| Rust | Validate inputs, bound allocations, contain panics, own engine state and translate errors. Pin upstream dependencies here. |
| Packaging | Build a static archive per target and publish only verified, checksum-pinned bundles. |
| External consumer | Compile, link and execute against the same public product an application uses. |

## Bootstrap contract

The first call checks ABI version 1. A successful decode copies exactly 20 bytes from a validated 40-byte lowercase hexadecimal object name. Swift owns both buffers. Rust borrows them for a single call, with no escaping pointers or cross-language frees. Outputs remain unchanged on failure. Status 0 means success, 1 means invalid input and 2 means internal failure. An unknown status maps to a typed Swift error.

The ABI header is in [Rust/include](../Rust/include). Every future function that can panic needs an unwind boundary and a documented error mapping. Catching a panic cannot recover an invalid pointer, an abort or exhaustion. Keep allocations bounded, reject invalid sizes before access, and define an explicit release operation before introducing any Rust-owned result buffer. Never assume a thread-local repository handle stays on one thread across a Swift suspension.

## Git contract to qualify

1. Open a validated bare directory explicitly and limit the configuration sources. Validate roots, alternate object stores, replacement refs, links and related repositories before accepting them. Disable external programs and implicit discovery. No global process configuration changes.
2. Keep reading a single object independent of enumerating the entire repository. Carry a revision through paged output. Reject unsupported modes and ambiguous paths. Treat reachability as a separate check from object existence.
3. Build the tree and candidate commit without publishing a ref. Supply identity and time explicitly. The protected update advances a single existing direct ref from an exact expected object ID.
4. Distinguish a missing ref, stale value, busy lock, duplicate creation and an unknown write outcome. Reconcile ambiguous outcomes under the caller's authority. A group of files or an external database does not share the atomicity of a single ref update.

The [gix-ref 0.70.0 implementation](https://github.com/GitoxideLabs/gitoxide/blob/df27410adf06a49413eb84b9d6bc0a633ff94b78/gix-ref/src/store/file/transaction/prepare.rs#L115-L168) accepts an identical target under MustNotExist. Check the [prior value carried by the transaction](https://github.com/GitoxideLabs/gitoxide/blob/df27410adf06a49413eb84b9d6bc0a633ff94b78/gix-ref/src/transaction/mod.rs) when implementing a strictly create-only API. A preflight lookup alone introduces a race. Re-test this behavior for each pin.

## Repeatable packaging

Use [Swift-Typst](https://github.com/ThorFuchs/Swift-Typst) as the example for separating platform bundles and [Swift-VectorKit](https://github.com/ThorFuchs/Swift-VectorKit) for Apple symbol isolation. Keep each project's artifact and ABI identifiers distinct.

The bootstrap script builds one host slice, records the toolchain and hashes the lockfile, manifest, sources, headers and archive. Its local artifact bundle is replaceable. It is not a distributable multi-target package. GX04 requires per-target provenance, a clean consumer without Rust, platform and symbol inspection, third-party notices and checksums for the final archives. Qualify iOS and Linux independently. Repository I/O requires its own platform tests.

A later release manifest should resolve immutable verified binary assets by default. Keep a documented explicit local build path for contributors. Run the external consumer against both local and packaged variants before updating any release pin.
