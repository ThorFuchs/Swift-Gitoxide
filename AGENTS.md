# Working on Swift-Gitoxide

Start with README.md, Documentation/Bridge.md, the assigned issue and its acceptance checks. Check HEAD, the remote default branch and outstanding local work. Keep changes scoped to a topic branch and provide a reviewable diff with exact versions and reproducible results.

## Boundaries

- This repository is public. Use generated fixtures and public references only. Keep credentials, host paths, private repositories, user data and generated binaries out of commits, logs and examples.
- Keep the Swift module independent of UI, accounts, workflow policy and remote transports. Cargo owns the engine. Swift owns the public API. The C boundary owns ABI compatibility. Avoid exposing implementation types or string-matching upstream error messages.
- Treat a path, ref name, repository config and all object bytes as untrusted. Never discover a parent repository or execute hooks, filters, network operations or external commands in the library. Git CLI is an independent test oracle only.
- Exercise writes only in disposable synthetic bare repos. Keep candidate creation separate from publication. Reject duplicate create requests, stale or symbolic targets, and ambiguous retries. Preserve the observed previous value under lock.
- Keep Cargo.lock tracked. Review licenses, resolved features, build scripts and advisories at each dependency change. Keep bootstrap tooling usable before remote binary targets exist.

## Evidence

Run `make check` from the repository root. Start from a clean source checkout for packaging changes. Include successful and failing operations in Examples/Consumer, which may import only the public module. Record Swift and Rust versions, host, command overrides, failure cases and untested platforms. Distinguish source inspection from execution. No automated tagging, release upload or signing material in a contribution.
