// SPDX-License-Identifier: Apache-2.0
import Darwin
import Foundation
import OSLog

private let log = Logger(subsystem: "io.github.ThorFuchs.SwiftGitoxide.SandboxReader", category: "bookmarks")

enum BookmarkFailure: Error {
    case storage
    case storageFull
    case bookmarkCreation
    case unavailable
    case scopeDenied
    case identityUnavailable
    case repositoryReplaced
    case revoked

    var message: String {
        switch self {
        case .storage: "The remembered selection could not be stored or removed."
        case .storageFull: "There is no space to save this selection. Free some disk space and try again."
        case .bookmarkCreation: "macOS could not create a read-only bookmark for this folder."
        case .unavailable: "The remembered folder is unavailable. Choose it again to continue."
        case .scopeDenied: "macOS denied access to the remembered folder."
        case .identityUnavailable: "The selected folder's identity could not be verified."
        case .repositoryReplaced: "The remembered folder was replaced. Choose a repository again to continue."
        case .revoked: "The remembered selection changed during this read."
        }
    }

    static func recording(_ error: any Error, fallback: Self) -> Self {
        let failure = error as NSError
        // Log only error codes because Foundation descriptions can include paths.
        log.notice("Bookmark \(String(describing: fallback), privacy: .public) error code: \(failure.code, privacy: .public)")
        let underlying = failure.userInfo[NSUnderlyingErrorKey] as? NSError ?? failure
        if (failure.domain == NSCocoaErrorDomain && failure.code == CocoaError.fileWriteOutOfSpace.rawValue)
            || (underlying.domain == NSPOSIXErrorDomain && underlying.code == Int(ENOSPC)) {
            return .storageFull
        }
        return fallback
    }
}

func repositoryPath(_ url: URL) -> String {
    // Foundation represents a directory URL with a trailing directory marker.
    let path = url.path(percentEncoded: false)
    return path.count > 1 && path.hasSuffix("/") ? String(path.dropLast()) : path
}

struct RepositoryIdentity: Codable, Equatable, Sendable {
    let volume: String
    let inode: UInt64
    let birthSeconds: Int64
    let birthNanoseconds: Int64

    static func read(_ url: URL) throws -> Self {
        guard url.isFileURL else { throw BookmarkFailure.identityUnavailable }
        let descriptor = open(repositoryPath(url), O_SEARCH | O_NOFOLLOW_ANY | O_CLOEXEC)
        guard descriptor >= 0 else {
            if errno == EPERM || errno == EACCES { throw BookmarkFailure.scopeDenied }
            if errno == ENOENT { throw BookmarkFailure.unavailable }
            throw BookmarkFailure.identityUnavailable
        }
        defer { close(descriptor) }
        var attributes = stat()
        guard fstat(descriptor, &attributes) == 0,
              let volume = try? url.resourceValues(forKeys: [.volumeUUIDStringKey]).volumeUUIDString
        else { throw BookmarkFailure.identityUnavailable }
        return Self(
            volume: volume,
            inode: attributes.st_ino,
            birthSeconds: Int64(attributes.st_birthtimespec.tv_sec),
            birthNanoseconds: Int64(attributes.st_birthtimespec.tv_nsec)
        )
    }
}

struct RememberedRepository: Codable, Equatable, Sendable {
    let data: Data
    let identity: RepositoryIdentity
    let path: String

    init(url: URL, identity: RepositoryIdentity) throws {
        self.identity = identity
        path = repositoryPath(url)
        do {
            data = try url.bookmarkData(
                options: [.withSecurityScope, .securityScopeAllowOnlyReadAccess],
                includingResourceValuesForKeys: nil,
                relativeTo: nil
            )
        } catch {
            throw BookmarkFailure.recording(error, fallback: .bookmarkCreation)
        }
    }

    func resolve() throws -> (url: URL, stale: Bool) {
        var stale = false
        do {
            let url = try URL(
                resolvingBookmarkData: data,
                options: [.withSecurityScope, .withoutUI, .withoutMounting],
                relativeTo: nil,
                bookmarkDataIsStale: &stale
            )
            guard url.isFileURL else { throw BookmarkFailure.unavailable }
            return (url, stale)
        } catch {
            throw BookmarkFailure.unavailable
        }
    }
}

struct BookmarkStore: Sendable {
    let testSession: UUID?
    private static let recordLimit = 256 * 1024

    func load() throws -> RememberedRepository? {
        try withLock { try readRecord($0) }
    }

    func save(_ bookmark: RememberedRepository) throws {
        try withLock { try writeRecord(bookmark, to: $0) }
    }

    func finishRestore(_ prior: RememberedRepository, updated: RememberedRepository?) throws {
        try withLock { file in
            // Another instance may have forgotten or replaced this record during the read.
            guard try readRecord(file) == prior else { throw BookmarkFailure.revoked }
            if let updated { try writeRecord(updated, to: file) }
        }
    }

    func forget() throws {
        try withLock { file in
            do {
                try FileManager.default.removeItem(at: file)
            } catch let error as CocoaError where error.code == .fileNoSuchFile {
                return
            }
        }
    }

    private func readRecord(_ url: URL) throws -> RememberedRepository? {
        let handle: FileHandle
        do {
            handle = try FileHandle(forReadingFrom: url)
        } catch let error as CocoaError where error.code == .fileReadNoSuchFile || error.code == .fileNoSuchFile {
            return nil
        }
        defer { try? handle.close() }
        guard let data = try handle.read(upToCount: Self.recordLimit + 1), data.count <= Self.recordLimit
        else { throw BookmarkFailure.storage }
        return try JSONDecoder().decode(RememberedRepository.self, from: data)
    }

    private func writeRecord(_ bookmark: RememberedRepository, to file: URL) throws {
        let data = try JSONEncoder().encode(bookmark)
        guard data.count <= Self.recordLimit else { throw BookmarkFailure.storage }
        try data.write(to: file, options: .atomic)
    }

    private func withLock<Value>(_ operation: (URL) throws -> Value) throws -> Value {
        do {
            let directory = try FileManager.default.url(
                for: .applicationSupportDirectory, in: .userDomainMask, appropriateFor: nil, create: true
            ).appending(path: "GitoxideSandboxReader", directoryHint: .isDirectory)
            try FileManager.default.createDirectory(
                at: directory, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700]
            )
            let name = testSession.map { "test-\($0.uuidString)" } ?? "repository"
            let lock = directory.appending(path: name + ".lock")
            let descriptor = open(lock.path(percentEncoded: false), O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC, 0o600)
            guard descriptor >= 0 else {
                throw errno == ENOSPC ? BookmarkFailure.storageFull : BookmarkFailure.storage
            }
            defer { close(descriptor) }
            guard flock(descriptor, LOCK_EX) == 0 else { throw BookmarkFailure.storage }
            return try operation(directory.appending(path: name + ".json"))
        } catch let error as BookmarkFailure {
            throw error
        } catch {
            throw BookmarkFailure.recording(error, fallback: .storage)
        }
    }
}
