// SPDX-License-Identifier: Apache-2.0
import SwiftGitoxide

let hex = "0123456789abcdef0123456789abcdef01234567"
let id = try GitObjectID(hex: hex)
precondition(id.description == hex && id.bytes.count == 20)
do {
    _ = try GitObjectID(hex: hex.uppercased())
    fatalError("accepted noncanonical input")
} catch GitoxideError.invalidObjectID {}
let paths = CommandLine.arguments.dropFirst()
precondition(!paths.isEmpty, "Pass one or more absolute bare repository paths")
for path in paths {
    do {
        let tip = try GitRepository.mainTip(at: path)
        async let concurrentTip = GitRepository.mainTip(at: path)
        guard try await concurrentTip == tip else { fatalError("fixture changed during read") }
        print("tip \(tip)")
    } catch {
        print("error \(error)")
    }
}
