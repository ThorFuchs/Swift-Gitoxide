// swift-tools-version: 6.2
// SPDX-License-Identifier: Apache-2.0
import PackageDescription

let package = Package(
    name: "GitoxideSandboxReader",
    platforms: [.macOS(.v14)],
    dependencies: [.package(name: "Swift-Gitoxide", path: "../..")],
    targets: [
        .executableTarget(name: "GX07Reader", dependencies: [
            .product(name: "SwiftGitoxide", package: "Swift-Gitoxide")
        ])
    ],
    swiftLanguageModes: [.v6]
)
