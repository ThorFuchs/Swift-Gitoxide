// SPDX-License-Identifier: Apache-2.0
import SwiftGitoxide

let hex = "0123456789abcdef0123456789abcdef01234567"
let id = try GitObjectID(hex: hex)
precondition(id.description == hex && id.bytes.count == 20)
do {
    _ = try GitObjectID(hex: hex.uppercased())
    fatalError("accepted noncanonical input")
} catch GitoxideError.invalidObjectID {}

private let mainTip: @Sendable (String) throws(GitoxideError) -> GitObjectID = GitRepository.mainTip(at:)

private func readMainTip(_ path: String) -> Result<GitObjectID, GitoxideError> {
    do {
        return .success(try mainTip(path))
    } catch {
        return .failure(error)
    }
}

let paths = CommandLine.arguments.dropFirst()
precondition(!paths.isEmpty, "Pass one or more absolute bare repository paths")
if paths.first == "--objects" {
    try await exerciseObjects(Array(paths.dropFirst()))
} else if paths.first == "--benchmark" {
    try exerciseBenchmark(Array(paths.dropFirst()))
} else if paths.first == "--refs" {
    await exerciseReferences(Array(paths.dropFirst()))
} else {
    for path in paths {
        async let concurrentTip = readMainTip(path)
        let result = readMainTip(path)
        guard await concurrentTip == result else { fatalError("fixture changed during read") }
        switch result {
        case .success(let tip):
            print("tip \(tip)")
        case .failure(let error):
            print("error \(error)")
        }
    }
}
