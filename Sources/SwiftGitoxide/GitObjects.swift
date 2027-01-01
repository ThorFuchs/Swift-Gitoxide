// SPDX-License-Identifier: Apache-2.0

public enum GitObjectKind: UInt8, Sendable {
    case blob = 1
    case tree = 2
    case commit = 3
}

public struct GitObjectHeader: Equatable, Sendable {
    public let kind: GitObjectKind
    public let byteCount: Int
}

public enum GitTreeMode: UInt32, Sendable {
    case tree = 0o40000
    case file = 0o100644
    case executable = 0o100755
}

public struct GitBlob: Equatable, Sendable {
    public let id: GitObjectID
    public let mode: GitTreeMode
    public let bytes: [UInt8]
}

public struct GitTreeEntry: Equatable, Sendable {
    public let name: String
    public let mode: GitTreeMode
    public let id: GitObjectID
}

/// A continuation for the same repository path, commit and directory path.
public struct GitTreeCursor: Sendable {
    let repositoryPath: [UInt8]
    let revision: GitObjectID
    let path: [UInt8]
    let offset: UInt32
}

public struct GitTreePage: Sendable {
    public let entries: [GitTreeEntry]
    public let next: GitTreeCursor?
}

public struct GitCommit: Equatable, Sendable {
    public let tree: GitObjectID
    public let parents: [GitObjectID]
    /// The original commit message bytes.
    public let message: [UInt8]
}

public struct GitCommitIdentity: Equatable, Sendable {
    public let name: String
    public let email: String
    public let secondsSinceEpoch: Int64
    public let utcOffsetMinutes: Int32

    public init(name: String, email: String, secondsSinceEpoch: Int64, utcOffsetMinutes: Int32) {
        self.name = name
        self.email = email
        self.secondsSinceEpoch = secondsSinceEpoch
        self.utcOffsetMinutes = utcOffsetMinutes
    }
}

public enum GitTreeEdit: Equatable, Sendable {
    case write(path: String, bytes: [UInt8], executable: Bool = false)
    case remove(path: String)
}
