// SPDX-License-Identifier: Apache-2.0
import SwiftGitoxide

private let author = GitCommitIdentity(
    name: "Fixture Author", email: "author@example.invalid", secondsSinceEpoch: 1_700_000_000, utcOffsetMinutes: 90
)
private let committer = GitCommitIdentity(
    name: "Fixture Committer", email: "committer@example.invalid", secondsSinceEpoch: 1_700_000_010, utcOffsetMinutes: -150
)

private func expect(_ expected: GitoxideError, _ operation: () throws(GitoxideError) -> Void) {
    do {
        try operation()
        fatalError("Expected \(expected)")
    } catch {
        precondition(error == expected, "Expected \(expected), got \(error)")
    }
}

func exerciseObjects(_ arguments: [String]) async throws {
    precondition(arguments.count == 3)
    let (operation, repo) = (arguments[0], arguments[1])
    let revision = try GitObjectID(hex: arguments[2])
    switch operation {
    case "reads": try checkReads(repo: repo, revision: revision)
    case "snapshot": try paritySnapshot(repo: repo, revision: revision)
    case "rejected": await rejectedCandidates(repo: repo, revision: revision)
    case "candidate": try checkCandidates(repo: repo, revision: revision)
    case "header-error":
        do {
            _ = try GitRepository.objectHeader(at: repo, id: revision)
            fatalError("Accepted invalid object")
        } catch { print("error \(error)") }
    case "tree-error":
        do {
            _ = try GitRepository.readTree(at: repo, revision: revision)
            fatalError("Accepted invalid tree")
        } catch { print("error \(error)") }
    default: fatalError("Unknown fixture operation")
    }
}

private func checkReads(repo: String, revision: GitObjectID) throws {
    let read: @Sendable (String, GitObjectID, String) throws(GitoxideError) -> GitBlob = GitRepository.readBlob(at:revision:path:)
    let blob = try read(repo, revision, "nested/run.sh")
    let keep = try read(repo, revision, "nested/preserve.txt")
    precondition(blob.mode == .executable && blob.bytes == Array("keep run\n".utf8))
    precondition(keep.mode == .file && keep.bytes == Array("keep\n".utf8))
    let header = try GitRepository.objectHeader(at: repo, id: blob.id)
    precondition(header.kind == .blob && header.byteCount == blob.bytes.count)
    let commit = try GitRepository.readCommit(at: repo, id: revision)
    precondition(commit.parents.isEmpty && commit.message == Array("GX02 base\n".utf8))
    let treeHeader = try GitRepository.objectHeader(at: repo, id: commit.tree)
    precondition(treeHeader.kind == .tree && treeHeader.byteCount > 0)
    let first = try GitRepository.readTree(at: repo, revision: revision, limit: 1)
    guard let cursor = first.next else { fatalError("Expected another page") }
    let rest = try GitRepository.readTree(at: repo, revision: revision, limit: 2, after: cursor)
    precondition(first.entries.map(\.name) == ["keep.txt"])
    precondition(rest.entries.map(\.name) == ["nested.txt", "nested"] && rest.next == nil)
    precondition(rest.entries.map(\.mode) == [.file, .tree])
    let nested = try GitRepository.readTree(at: repo, revision: revision, path: "nested")
    precondition(nested.entries.map(\.id) == [keep.id, blob.id])
    expect(.invalidTreePage) { () throws(GitoxideError) in
        _ = try GitRepository.readTree(at: repo, revision: revision, path: "nested", after: first.next)
    }
    expect(.invalidTreePage) { () throws(GitoxideError) in
        _ = try GitRepository.readTree(at: repo, revision: revision, limit: 257)
    }
    expect(.invalidTreePath) { () throws(GitoxideError) in
        _ = try read(repo, revision, "nested/../keep.txt")
    }
    expect(.pathNotFound) { () throws(GitoxideError) in
        _ = try read(repo, revision, "nested/missing")
    }
    expect(.unexpectedObjectType) { () throws(GitoxideError) in
        _ = try read(repo, revision, "nested")
    }
    print("reads \(blob.id) \(commit.tree)")
}

private func rejectedCandidates(repo: String, revision: GitObjectID) async {
    expect(.invalidCandidate) { () throws(GitoxideError) in
        _ = try GitRepository.createCandidate(
            at: repo, parents: [revision], edits: [.write(path: "other/a", bytes: [1]), .remove(path: "other/a")],
            author: author, committer: committer, message: []
        )
    }
    expect(.pathNotFound) { () throws(GitoxideError) in
        _ = try GitRepository.createCandidate(
            at: repo, parents: [revision], edits: [.write(path: "new", bytes: [1]), .remove(path: "z/missing")],
            author: author, committer: committer, message: []
        )
    }
    expect(.resourceLimitExceeded) { () throws(GitoxideError) in
        _ = try GitRepository.createCandidate(
            at: repo, parents: [revision], edits: [.write(path: "big", bytes: [UInt8](repeating: 0, count: 2 * 1024 * 1024 + 1))],
            author: author, committer: committer, message: []
        )
    }
    await Task {
        withUnsafeCurrentTask { $0?.cancel() }
        expect(.cancelled) { () throws(GitoxideError) in
            _ = try GitRepository.createCandidate(
                at: repo, parents: [revision], edits: [], author: author, committer: committer, message: []
            )
        }
    }.value
    print("rejected")
}

private func checkCandidates(repo: String, revision: GitObjectID) throws {
    let repeated = Array("same bytes\n".utf8)
    let root = try GitRepository.createCandidate(
        at: repo, parents: [], edits: [.write(path: "first.txt", bytes: repeated)],
        author: author, committer: committer, message: Array("New root\n".utf8)
    )
    let edits: [GitTreeEdit] = [
        .remove(path: "keep.txt"),
        .write(path: "nested/run.sh", bytes: Array("new run\n".utf8), executable: true),
        .write(path: "new/repeated-a.txt", bytes: repeated),
        .write(path: "new/repeated-b.txt", bytes: repeated),
    ]
    let create: @Sendable (String, [GitObjectID], [GitTreeEdit], GitCommitIdentity, GitCommitIdentity, [UInt8])
        throws(GitoxideError) -> GitObjectID = GitRepository.createCandidate(at:parents:edits:author:committer:message:)
    let parents = [revision, root]
    let message = Array("Candidate\n".utf8)
    let candidate = try create(repo, parents, edits, author, committer, message)
    let repeatedCandidate = try create(repo, parents, Array(edits.reversed()), author, committer, message)
    precondition(candidate == repeatedCandidate)
    let commit = try GitRepository.readCommit(at: repo, id: candidate)
    precondition(commit.parents == parents && commit.message == message)
    let updated = try GitRepository.readBlob(at: repo, revision: candidate, path: "nested/run.sh")
    let preserved = try GitRepository.readBlob(at: repo, revision: candidate, path: "nested/preserve.txt")
    precondition(updated.bytes == Array("new run\n".utf8) && updated.mode == .executable)
    precondition(preserved.bytes == Array("keep\n".utf8))
    let newFiles = try GitRepository.readTree(at: repo, revision: candidate, path: "new")
    precondition(newFiles.entries.count == 2 && newFiles.entries[0].id == newFiles.entries[1].id)
    let main = try GitRepository.mainTip(at: repo)
    precondition(main == revision)
    expect(.pathNotFound) { () throws(GitoxideError) in
        _ = try GitRepository.readBlob(at: repo, revision: candidate, path: "keep.txt")
    }
    print("candidate \(candidate) \(root)")
}
