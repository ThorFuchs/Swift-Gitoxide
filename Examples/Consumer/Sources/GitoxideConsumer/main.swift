// SPDX-License-Identifier: Apache-2.0
import SwiftGitoxide

let hex = "0123456789abcdef0123456789abcdef01234567"
let id = try GitObjectID(hex: hex)
precondition(id.description == hex && id.bytes.count == 20)
do {
    _ = try GitObjectID(hex: hex.uppercased())
    fatalError("accepted noncanonical input")
} catch GitoxideError.invalidObjectID {}
print("SwiftGitoxide consumer passed (object names only)")
