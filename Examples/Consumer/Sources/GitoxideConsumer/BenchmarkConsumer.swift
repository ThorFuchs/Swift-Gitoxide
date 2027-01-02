// SPDX-License-Identifier: Apache-2.0
import SwiftGitoxide

func exerciseBenchmark(_ arguments: [String]) throws {
    #if DEBUG
    fatalError("Build the benchmark consumer with -c release")
    #else
    precondition(arguments.count >= 2)
    let (operation, repository) = (arguments[0], arguments[1])
    if operation == "tip" {
        print(try GitRepository.mainTip(at: repository))
        return
    }

    precondition(arguments.count >= 4)
    let revision = try GitObjectID(hex: arguments[2])
    let path = arguments[3]
    switch operation {
    case "blob":
        let blob = try GitRepository.readBlob(at: repository, revision: revision, path: path)
        precondition(blob.mode == .file)
        print(String(decoding: blob.bytes, as: UTF8.self), terminator: "")
    case "pages":
        precondition(arguments.count == 5)
        guard let count = Int(arguments[4]), (1...2).contains(count) else {
            fatalError("Invalid fixture page count")
        }
        try benchmarkPages(repository, revision: revision, path: path, count: count)
    default:
        fatalError("Unknown benchmark probe")
    }
    #endif
}

private func benchmarkPages(
    _ repository: String, revision: GitObjectID, path: String, count: Int
) throws(GitoxideError) {
    var cursor: GitTreeCursor?
    for _ in 0..<count {
        let page = try GitRepository.readTree(at: repository, revision: revision, path: path, limit: 32, after: cursor)
        for entry in page.entries {
            let mode = String(entry.mode.rawValue, radix: 8)
            let paddedMode = String(repeating: "0", count: 6 - mode.count) + mode
            let type = entry.mode == .tree ? "tree" : "blob"
            print("\(paddedMode) \(type) \(entry.id)\t\(entry.name)")
        }
        cursor = page.next
        if cursor == nil { break }
    }
    print("more \(cursor != nil)")
}
