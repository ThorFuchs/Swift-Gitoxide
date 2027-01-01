// swift-tools-version: 6.2
// SPDX-License-Identifier: Apache-2.0
import PackageDescription

// Bootstrap a clean checkout with "make bridge". GX04 adds verified release assets.
let package = Package(
    name: "Swift-Gitoxide",
    platforms: [.macOS(.v14), .iOS(.v17)],
    products: [.library(name: "SwiftGitoxide", targets: ["SwiftGitoxide"])],
    targets: [
        .binaryTarget(name: "CGitoxideBridge", path: "Artifacts/CGitoxideBridge.artifactbundle"),
        .target(name: "SwiftGitoxide", dependencies: ["CGitoxideBridge"]),
        .testTarget(name: "SwiftGitoxideTests", dependencies: ["SwiftGitoxide", "CGitoxideBridge"]),
    ],
    swiftLanguageModes: [.v6]
)
