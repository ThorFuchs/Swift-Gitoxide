// SPDX-License-Identifier: Apache-2.0
internal import CGitoxideBridge

extension GitRepository {
    /// Verifies the named object and returns its type and uncompressed size.
    public static func objectHeader(
        at repositoryPath: String, id: GitObjectID
    ) throws(GitoxideError) -> GitObjectHeader {
        var result = try objectOperation(SGX_OBJECT_HEADER, at: repositoryPath, request: id.bytes)
        guard let kind = GitObjectKind(rawValue: try result.byte()) else { throw .bridgeFailure }
        let size = Int(try result.u32())
        try result.finish()
        return GitObjectHeader(kind: kind, byteCount: size)
    }

    /// Reads one regular or executable file by relative Git path at a commit ID.
    public static func readBlob(
        at repositoryPath: String, revision: GitObjectID, path: String
    ) throws(GitoxideError) -> GitBlob {
        var request = ObjectRequest(bytes: revision.bytes)
        try request.field(path, limit: 4096)
        var result = try objectOperation(SGX_OBJECT_BLOB_AT_PATH, at: repositoryPath, request: request.bytes)
        let id = try result.id()
        let mode = try result.mode()
        return GitBlob(id: id, mode: mode, bytes: Array(result.remaining))
    }

    /// Reads a page of one directory in Git order. An empty path selects the root.
    public static func readTree(
        at repositoryPath: String, revision: GitObjectID, path: String = "",
        limit: Int = 128, after cursor: GitTreeCursor? = nil
    ) throws(GitoxideError) -> GitTreePage {
        guard (1...256).contains(limit) else { throw .invalidTreePage }
        let location = try repositoryPathBytes(repositoryPath)
        let pathBytes = try boundedUTF8(path, limit: 4096)
        if let cursor, cursor.repositoryPath != location || cursor.revision != revision || cursor.path != pathBytes {
            throw .invalidTreePage
        }
        var request = ObjectRequest(bytes: revision.bytes)
        try request.field(pathBytes, limit: 4096)
        request.number(cursor?.offset ?? 0)
        request.number(UInt32(limit))
        var result = try objectOperation(SGX_OBJECT_TREE_PAGE, at: location, request: request.bytes)
        let offset = try result.u32()
        let count = Int(try result.u32())
        guard count <= limit else { throw .bridgeFailure }
        var entries: [GitTreeEntry] = []
        entries.reserveCapacity(count)
        for _ in 0..<count {
            let mode = try result.mode()
            let id = try result.id()
            let name = String(decoding: try result.field(limit: 255), as: UTF8.self)
            entries.append(GitTreeEntry(name: name, mode: mode, id: id))
        }
        try result.finish()
        let next = offset == .max ? nil : GitTreeCursor(
            repositoryPath: location, revision: revision, path: pathBytes, offset: offset
        )
        return GitTreePage(entries: entries, next: next)
    }

    /// Reads a commit's tree, ordered parents and original message.
    public static func readCommit(
        at repositoryPath: String, id: GitObjectID
    ) throws(GitoxideError) -> GitCommit {
        var result = try objectOperation(SGX_OBJECT_COMMIT, at: repositoryPath, request: id.bytes)
        let tree = try result.id()
        let count = Int(try result.u32())
        guard count <= 32 else { throw .bridgeFailure }
        var parents: [GitObjectID] = []
        parents.reserveCapacity(count)
        for _ in 0..<count {
            parents.append(try result.id())
        }
        let message = Array(try result.field(limit: 256 * 1024))
        try result.finish()
        return GitCommit(tree: tree, parents: parents, message: message)
    }

    /// Writes immutable objects for a candidate. The first parent supplies the
    /// base tree. An empty parent list starts with an empty tree. The returned
    /// ID is unattached and can be read explicitly by ID as soon as it returns.
    public static func createCandidate(
        at repositoryPath: String, parents: [GitObjectID], edits: [GitTreeEdit],
        author: GitCommitIdentity, committer: GitCommitIdentity, message: [UInt8]
    ) throws(GitoxideError) -> GitObjectID {
        guard parents.count <= 32, edits.count <= 128 else { throw .resourceLimitExceeded }
        var request = ObjectRequest()
        request.number(UInt32(parents.count))
        for parent in parents {
            request.bytes.append(contentsOf: parent.bytes)
        }
        try request.identity(author)
        try request.identity(committer)
        try request.field(message, limit: 64 * 1024)
        request.number(UInt32(edits.count))
        for edit in edits {
            try checkObjectCancellation()
            switch edit {
            case .write(let path, let bytes, let executable):
                request.number(executable ? GitTreeMode.executable.rawValue : GitTreeMode.file.rawValue)
                try request.field(path, limit: 4096)
                try request.field(bytes, limit: 2 * 1024 * 1024)
            case .remove(let path):
                request.number(UInt32(0))
                try request.field(path, limit: 4096)
            }
        }
        var result = try objectOperation(SGX_OBJECT_CREATE_CANDIDATE, at: repositoryPath, request: request.bytes)
        let id = try result.id()
        try result.finish()
        return id
    }
}

private func boundedUTF8(_ value: String, limit: Int) throws(GitoxideError) -> [UInt8] {
    let bytes = value.utf8.prefix(limit + 1)
    guard bytes.count <= limit else { throw .resourceLimitExceeded }
    return Array(bytes)
}

private struct ObjectRequest {
    var bytes: [UInt8] = []

    mutating func number(_ number: some FixedWidthInteger) {
        withUnsafeBytes(of: number.bigEndian) { bytes.append(contentsOf: $0) }
    }

    mutating func field(_ value: String, limit: Int) throws(GitoxideError) {
        try field(boundedUTF8(value, limit: limit), limit: limit)
    }

    mutating func field(_ value: [UInt8], limit: Int) throws(GitoxideError) {
        guard value.count <= limit, bytes.count + 4 + value.count <= Int(SGX_MAX_OBJECT_REQUEST_BYTES) else {
            throw .resourceLimitExceeded
        }
        number(UInt32(value.count))
        bytes.append(contentsOf: value)
    }

    mutating func identity(_ value: GitCommitIdentity) throws(GitoxideError) {
        try field(value.name, limit: 512)
        try field(value.email, limit: 512)
        number(value.secondsSinceEpoch)
        number(value.utcOffsetMinutes)
    }
}

private struct ObjectResponse {
    private(set) var remaining: ArraySlice<UInt8>

    mutating func take(_ count: Int) throws(GitoxideError) -> ArraySlice<UInt8> {
        guard count <= remaining.count else { throw .bridgeFailure }
        let value = remaining.prefix(count)
        remaining = remaining.dropFirst(count)
        return value
    }

    mutating func byte() throws(GitoxideError) -> UInt8 {
        guard let value = try take(1).first else { throw .bridgeFailure }
        return value
    }

    mutating func u32() throws(GitoxideError) -> UInt32 {
        try take(4).reduce(0) { ($0 << 8) | UInt32($1) }
    }

    mutating func id() throws(GitoxideError) -> GitObjectID {
        GitObjectID(validatedBytes: Array(try take(20)))
    }

    mutating func mode() throws(GitoxideError) -> GitTreeMode {
        guard let mode = GitTreeMode(rawValue: try u32()) else { throw .bridgeFailure }
        return mode
    }

    mutating func field(limit: Int) throws(GitoxideError) -> ArraySlice<UInt8> {
        let length = Int(try u32())
        guard length <= limit else { throw .bridgeFailure }
        return try take(length)
    }

    func finish() throws(GitoxideError) {
        guard remaining.isEmpty else { throw .bridgeFailure }
    }
}

private func checkObjectCancellation() throws(GitoxideError) {
    if withUnsafeCurrentTask(body: { $0?.isCancelled == true }) { throw .cancelled }
}

private func objectOperation(
    _ operation: UInt32, at path: String, request: [UInt8]
) throws(GitoxideError) -> ObjectResponse {
    try objectOperation(operation, at: repositoryPathBytes(path), request: request)
}

private func objectOperation(
    _ operation: UInt32, at path: [UInt8], request: [UInt8]
) throws(GitoxideError) -> ObjectResponse {
    try checkBridge(feature: SGX_FEATURE_LOCAL_OBJECTS)
    var output = sgx_object_result_v1(bytes: nil, length: 0)
    defer { sgx_object_result_release_v1(&output) }
    let status = path.withUnsafeBufferPointer { path in
        request.withUnsafeBufferPointer { request in
            sgx_objects_v1(operation, path.baseAddress, path.count, request.baseAddress, request.count, {
                withUnsafeCurrentTask { $0?.isCancelled == true ? 1 : 0 }
            }, &output)
        }
    }
    try checkRepositoryStatus(status)
    guard let bytes = output.bytes, output.length > 0 else { throw .bridgeFailure }
    let local = Array(UnsafeBufferPointer(start: bytes, count: output.length))
    return ObjectResponse(remaining: local[...])
}
