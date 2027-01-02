// SPDX-License-Identifier: Apache-2.0
import SwiftGitoxide

func paritySnapshot(repo: String, revision: GitObjectID) throws(GitoxideError) {
    let commit = try GitRepository.readCommit(at: repo, id: revision)
    print("tree \(commit.tree)")
    for parent in commit.parents {
        print("parent \(parent)")
    }
    print("message \(hexBytes(commit.message))")
    try snapshotTree(repo: repo, revision: revision, path: "")
}

private func snapshotTree(repo: String, revision: GitObjectID, path: String) throws(GitoxideError) {
    var cursor: GitTreeCursor?
    repeat {
        let page = try GitRepository.readTree(at: repo, revision: revision, path: path, limit: 1, after: cursor)
        for entry in page.entries {
            let fullPath = path.isEmpty ? entry.name : "\(path)/\(entry.name)"
            let mode = String(entry.mode.rawValue, radix: 8)
            let kind = entry.mode == .tree ? "tree" : "blob"
            print("entry \(mode) \(kind) \(entry.id) \(hexBytes(fullPath.utf8))")
            switch entry.mode {
            case .tree:
                try snapshotTree(repo: repo, revision: revision, path: fullPath)
            case .file, .executable:
                let blob = try GitRepository.readBlob(at: repo, revision: revision, path: fullPath)
                let header = try GitRepository.objectHeader(at: repo, id: blob.id)
                precondition(blob.id == entry.id && blob.mode == entry.mode)
                precondition(header.kind == .blob && header.byteCount == blob.bytes.count)
                print("blob \(hexBytes(blob.bytes))")
            }
        }
        cursor = page.next
    } while cursor != nil
}

private func hexBytes(_ bytes: some Sequence<UInt8>) -> String {
    let digits = Array("0123456789abcdef".utf8)
    let encoded = bytes.flatMap { [digits[Int($0 >> 4)], digits[Int($0 & 15)]] }
    return String(decoding: encoded, as: UTF8.self)
}
