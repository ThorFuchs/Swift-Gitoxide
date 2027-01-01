# First implementation session · GX01

Work in Swift-Gitoxide. Read AGENTS.md, README.md, Documentation/Bridge.md and [issue #1](https://github.com/ThorFuchs/Swift-Gitoxide/issues/1). Start a topic branch from the latest main. Run the baseline with `make check`.

Deliver one vertical slice. From the standalone release consumer, read the current direct main tip of a synthetic bare Git repository via Swift, the C ABI and the actual gix library. Preserve the existing object-name tests. Review the current upstream release, minimum Rust version, advisories, licenses and feature graph before choosing an exact pin. Record the lockfile and distinguish online dependency preparation from offline verification.

Make isolation and typed failures observable. Check redirected or non-bare roots, absent or symbolic refs, hostile configuration and an unchanged repository after reading. Keep runtime Git CLI calls, network transports and application policy out of the product. Include reproducible positive and negative consumer evidence.

Submit a draft PR for GX01 with the test matrix, exact version choices, remaining platform gaps and the proposed handoff to GX02. Do not tag, merge, publish binaries or modify downstream repositories.
