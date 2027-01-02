# Third-party review

GX01 pins `gix = 0.91.0` and `rustix = 1.1.7`, with exact transitive registry checksums in [Cargo.lock](Rust/Cargo.lock). Rust 1.95 is the gix minimum and the bridge declares the same minimum. Both gix and gix-ref 0.70.0 report upstream source revision `541b4db0a59644b617a8b706b83af23e0b17f7f3` in their crates.io source metadata. This checkout distributes source and downloads build dependencies into Cargo's cache. [gix release](https://crates.io/crates/gix/0.91.0), [upstream source](https://github.com/GitoxideLabs/gitoxide/tree/541b4db0a59644b617a8b706b83af23e0b17f7f3).

## Version and feature decision

`0.91.0` was the latest published gix release on 2027-01-01. It includes fixes for repository configuration trust and signature policy that affect 0.90.0. Its resolved `gix-pack 0.78.0` is beyond the affected range of the pack allocation advisory. The bridge selects gix's `sha1` feature for decoding SHA-1 repository IDs and disables default features. Rustix uses `fs` for descriptor-relative operations and `std` for file descriptor interoperability. The Rust transaction test uses the already-resolved `tempfile 3.27.0` with `getrandom` for ephemeral fixtures. [Configuration advisory](https://github.com/GitoxideLabs/gitoxide/security/advisories/GHSA-4c7q-gfc8-47vh), [signature policy advisory](https://github.com/GitoxideLabs/gitoxide/security/advisories/GHSA-j5gm-p573-w4wq), [pack advisory](https://github.com/GitoxideLabs/gitoxide/security/advisories/GHSA-9phf-8334-3hwv).

`gix-protocol` pulls in `gix-transport` and `gix-command` through upstream dependencies. The resolved transport has an empty `default` feature and no blocking, async or HTTP client feature. The read operation uses config parsing and reference parsing on bytes. It exposes no protocol, command, credential or filter path. The default worktree, filter and network features of gix remain disabled. The lockfile also retains optional or target-specific packages beyond the host build.

GX02 keeps the same registry versions, checksums and gix features. It adds `rustix/process` for `geteuid()` to qualify the directories used for immutable object writes. Comparing the selected Apple Silicon and all-target feature graphs adds `process` to Rustix and `prctl` to the existing `linux-raw-sys` package on its applicable targets. This feature change adds no package, build script, native library or license obligation. The reviewed Rustix source implements the Apple ownership query through the platform effective-user-ID call. RustSec was re-run against the resulting lockfile with no findings.

## Inventory and build scripts

[GX01 Cargo inventory](Documentation/GX01-dependencies.tsv) records all 122 registry packages in the lockfile. It gives each package's declared license, the choice for future notices, notice locations, resolved feature names, and whether it appears in the Apple Silicon host graph. A blank feature cell means Cargo reported no active named features. Inactive lockfile entries still appear in the advisory scan. Use the same toolchain as `make check` to inspect the graph.

```sh
cargo metadata --manifest-path Rust/Cargo.toml --locked --offline --format-version 1
cargo tree --manifest-path Rust/Cargo.toml --locked --offline --target all -e features
cargo tree --manifest-path Rust/Cargo.toml --locked --offline --target all -e normal,build,dev --format '{p}|{f}'
cargo tree --manifest-path Rust/Cargo.toml --locked --offline --target aarch64-apple-darwin -e normal,build,dev
```

On 2027-01-01, the all-target and Apple Silicon graphs had 103 and 87 active registry packages respectively, including proc macros. The Apple Silicon build scripts in the graph are `crc32fast`, `getrandom`, `libc`, `parking_lot_core 0.9.12`, `proc-macro2`, `quote`, `rustix` and `rustversion`. Their pinned sources were reviewed for Cargo environment reads, compiler probes, target configuration and generated output. `portable-atomic` and `portable-atomic-util` have build scripts in the all-target graph. Optional inactive scripts and their packages appear in the inventory. No active package declared a Cargo native `links` key. The only `links` entry in the lockfile metadata is `defmt`, which is inactive. The host uses the platform C library through Rust and Rustix. Separate target and native-link qualification belongs to GX04.

Most packages offer MIT and Apache-2.0. The inventory selects MIT where available, retains the Unicode-3.0 terms for the crates that require them, and keeps the declared Zlib or Apache-2.0 license where that is the recorded choice. GX04 must collect the applicable license texts, copyright notices and source provenance from the pinned source for each final archive, including notices for vendored data such as the Jiff time-zone data when present. This inventory is a review of the source inputs.

GX07 references the existing `libc 0.2.192` directly on macOS for Darwin's
`O_SEARCH` constant, with default features disabled on that dependency edge.
The locked package versions, checksums and resolved features matched the
previous graph on macOS arm64, macOS x86_64 and Linux GNU arm64. The existing
libc notices and build script remain covered by the inventory. RustSec reported
zero vulnerabilities or warnings against the revised lockfile with the same
database snapshot below.

## Advisory evidence

On 2027-01-01, `cargo-audit 0.23.0` scanned the full lockfile against [RustSec advisory-db revision 34fdd88](https://github.com/RustSec/advisory-db/tree/34fdd88ab2b0b18f5b04ff9b38e8c6100351d9ee) and exited successfully with zero reported vulnerabilities or warnings. The upstream advisory list was also checked for the gix and transitive crate versions. Re-run the scan on dependency changes. [Gitoxide security advisories](https://github.com/GitoxideLabs/gitoxide/security/advisories).

```sh
cargo audit --file Rust/Cargo.lock
```

The [GX04 candidate builder](Documentation/GX04.md) copies the reviewed notice files
for the active target graphs into each archive, along with Rust's standard-library
copyright and license files. Each candidate also includes its per-target dependency
inventory and an advisory report for the full lockfile.
