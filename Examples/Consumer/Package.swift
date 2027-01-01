// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "GitoxideConsumer",
    platforms: [.macOS(.v14)],
    dependencies: [.package(name: "Swift-Gitoxide", path: "../..")],
    targets: [
        .executableTarget(name: "GitoxideConsumer", dependencies: [
            .product(name: "SwiftGitoxide", package: "Swift-Gitoxide")
        ])
    ]
)
