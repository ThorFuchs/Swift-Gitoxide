// SPDX-License-Identifier: Apache-2.0
import AppKit
import Darwin
import OSLog
import SwiftGitoxide
import SwiftUI

private let log = Logger(subsystem: "io.github.ThorFuchs.SwiftGitoxide.SandboxReader", category: "selection")
private let bookmarksLog = Logger(subsystem: "io.github.ThorFuchs.SwiftGitoxide.SandboxReader", category: "bookmarks")

private struct ReaderOptions {
    var probePath: String?
    var testSession: UUID?
    var forgetTestBookmark = false
    private(set) var valid = true

    init(_ arguments: [String]) {
        var remaining = arguments.dropFirst()
        while let option = remaining.popFirst() {
            switch option {
            case "--probe":
                guard let path = remaining.popFirst(), path.hasPrefix("/") else {
                    valid = false
                    return
                }
                probePath = path
            case "--bookmark-test":
                guard let value = remaining.popFirst(), let session = UUID(uuidString: value) else {
                    valid = false
                    return
                }
                testSession = session
            case "--forget-test-bookmark": forgetTestBookmark = true
            default: break
            }
        }
        if forgetTestBookmark && testSession == nil { valid = false }
    }

    func report(_ event: String) {
        let session = testSession?.uuidString ?? "local"
        bookmarksLog.notice("Bookmark \(session, privacy: .public): \(event, privacy: .public)")
    }

    func fixtureLabel(for path: String) -> String {
        if testSession == nil { return "" }
        return path == probePath ? " at probe path" : " at another path"
    }
}

@main
struct ReaderApp: App {
    var body: some Scene {
        Window("Gitoxide Sandbox Reader", id: "reader") {
            ReaderView(options: ReaderOptions(CommandLine.arguments))
        }
        .windowResizability(.contentSize)
    }
}

private struct RepositoryRead: Sendable {
    let tip: GitObjectID
    let tree: GitObjectID
    let entries: [GitTreeEntry]
    let hasMore: Bool
}

private func inspectRepository(at url: URL, identity: RepositoryIdentity) throws -> RepositoryRead {
    let path = repositoryPath(url)
    let tip = try GitRepository.mainTip(at: path)
    let commit = try GitRepository.readCommit(at: path, id: tip)
    let page = try GitRepository.readTree(at: path, revision: tip, limit: 8)
    guard try RepositoryIdentity.read(url) == identity else { throw BookmarkFailure.repositoryReplaced }
    return RepositoryRead(tip: tip, tree: commit.tree, entries: page.entries, hasMore: page.next != nil)
}

private struct RestoredRead: Sendable {
    let reading: RepositoryRead
    let path: String
    let moved: Bool
}

private func restore(_ bookmark: RememberedRepository, from store: BookmarkStore) throws -> RestoredRead {
    let (url, stale) = try bookmark.resolve()
    guard url.startAccessingSecurityScopedResource() else { throw BookmarkFailure.scopeDenied }
    defer { url.stopAccessingSecurityScopedResource() }
    guard try RepositoryIdentity.read(url) == bookmark.identity else { throw BookmarkFailure.repositoryReplaced }
    let reading = try inspectRepository(at: url, identity: bookmark.identity)
    let path = repositoryPath(url)
    let moved = path != bookmark.path
    let updated = stale || moved ? try RememberedRepository(url: url, identity: bookmark.identity) : nil
    try store.finishRestore(bookmark, updated: updated)
    return RestoredRead(reading: reading, path: path, moved: moved)
}

private func remember(_ url: URL, in store: BookmarkStore, diagnose: Bool) throws -> RepositoryRead {
    // AppKit already started the scope when returning this URL from the panel.
    defer { url.stopAccessingSecurityScopedResource() }
    if diagnose { logLegacyTraversal(at: repositoryPath(url)) }
    let identity = try RepositoryIdentity.read(url)
    let reading = try inspectRepository(at: url, identity: identity)
    let bookmark = try RememberedRepository(url: url, identity: identity)
    guard try RepositoryIdentity.read(url) == identity else { throw BookmarkFailure.repositoryReplaced }
    try store.save(bookmark)
    return reading
}

private func failureMessage(_ error: any Error) -> String {
    if let failure = error as? BookmarkFailure {
        return failure.message
    }
    return "Read failed: \(error)"
}

// Exercise the previous path-opening flags on the explicitly named synthetic probe only.
// The result is diagnostic and never grants access or decides whether the repository is read.
private func logLegacyTraversal(at path: String) {
    let components = path.dropFirst().split(separator: "/", omittingEmptySubsequences: false)
    guard path.hasPrefix("/"), !components.contains(where: { $0.isEmpty || $0 == "." || $0 == ".." })
    else { return }

    let flags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC
    var descriptor = open("/", flags)
    guard descriptor >= 0 else {
        log.notice("Previous traversal: root read-open failed (errno \(errno))")
        return
    }
    defer { close(descriptor) }
    for (index, component) in components.enumerated() {
        let name = String(component)
        var attributes = stat()
        guard fstatat(descriptor, name, &attributes, AT_SYMLINK_NOFOLLOW) == 0 else {
            log.notice("Previous traversal: metadata failed at component \(index + 1) (errno \(errno))")
            return
        }
        let next = openat(descriptor, name, flags)
        guard next >= 0 else {
            log.notice("Previous traversal: read-open failed at component \(index + 1) (errno \(errno))")
            return
        }
        close(descriptor)
        descriptor = next
    }
    log.notice("Previous traversal: all directory read-opens succeeded")
}

private struct ReaderView: View {
    private enum Selection {
        case idle
        case reading
        case read(RepositoryRead)
        case failed(String)
    }

    let options: ReaderOptions
    @State private var selection = Selection.idle
    @State private var probeResult: String?
    @State private var hasBookmark = false
    @State private var busy = true

    private var store: BookmarkStore { BookmarkStore(testSession: options.testSession) }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Button("Choose and Remember Repository…", action: chooseRepository)
                    .keyboardShortcut(.defaultAction)
                if hasBookmark {
                    Button("Forget Repository") { Task { await forget() } }
                }
            }
            .disabled(busy)

            switch selection {
            case .idle:
                Text("Choose a bare repository to remember it for read access.")
                    .foregroundStyle(.secondary)
            case .reading:
                ProgressView("Reading repository…")
            case .read(let reading):
                VStack(alignment: .leading, spacing: 7) {
                    Text("Main tip: \(reading.tip.description)")
                        .font(.system(.body, design: .monospaced))
                    Text("Tree: \(reading.tree.description)")
                        .font(.system(.body, design: .monospaced))
                    if reading.entries.isEmpty {
                        Text("The root tree is empty.")
                    }
                    ForEach(Array(reading.entries.enumerated()), id: \.offset) { _, entry in
                        Text(entry.name)
                    }
                    if reading.hasMore {
                        Text("More entries are available.")
                            .foregroundStyle(.secondary)
                    }
                }
                .textSelection(.enabled)
            case .failed(let message):
                Text(message)
                    .foregroundStyle(.red)
            }

            if let probePath = options.probePath {
                Divider()
                Button("Check Without Selection") {
                    checkUnselected(probePath)
                }
                .disabled(busy)
                if let probeResult {
                    Text(probeResult)
                        .textSelection(.enabled)
                }
            }
        }
        .frame(width: 460, alignment: .leading)
        .padding(24)
        .task { await onLaunch() }
    }

    private func checkUnselected(_ path: String) {
        do {
            _ = try GitRepository.mainTip(at: path)
            probeResult = "Path probe: read succeeded"
            options.report("unscoped probe succeeded")
        } catch {
            probeResult = "Path probe: \(error)"
            options.report("unscoped probe: \(error)")
        }
    }

    private func chooseRepository() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.resolvesAliases = false
        panel.prompt = "Remember"
        if let probePath = options.probePath {
            panel.directoryURL = URL(fileURLWithPath: probePath).deletingLastPathComponent()
        }
        guard panel.runModal() == .OK, let selected = panel.url else { return }

        let store = self.store
        let path = repositoryPath(selected)
        let diagnose = options.probePath == path
        busy = true
        selection = .reading
        Task {
            defer { busy = false }
            do {
                let reading = try await Task.detached {
                    try remember(selected, in: store, diagnose: diagnose)
                }.value
                hasBookmark = true
                selection = .read(reading)
                options.report("saved\(options.fixtureLabel(for: path))")
            } catch {
                showFailure(error, operation: "selection")
            }
        }
    }

    private func onLaunch() async {
        guard options.valid else {
            selection = .failed("Invalid test options. Launch with an absolute probe path and a valid test UUID.")
            return
        }
        if let probePath = options.probePath { checkUnselected(probePath) }
        if options.forgetTestBookmark {
            await forget()
            if let probePath = options.probePath { checkUnselected(probePath) }
            return
        }
        defer { busy = false }
        let store = self.store
        do {
            guard let bookmark = try await Task.detached(operation: store.load).value else {
                options.report("no remembered repository")
                return
            }
            hasBookmark = true
            selection = .reading
            let result = try await Task.detached { try restore(bookmark, from: store) }.value
            selection = .read(result.reading)
            let event = result.moved ? "restored moved repository" : "restored repository"
            options.report(event + options.fixtureLabel(for: result.path))
        } catch {
            hasBookmark = true
            showFailure(error, operation: "restore")
        }
    }

    private func forget() async {
        busy = true
        defer { busy = false }
        let store = self.store
        do {
            try await Task.detached(operation: store.forget).value
            hasBookmark = false
            selection = .idle
            options.report("forgot repository")
        } catch {
            showFailure(error, operation: "forget")
        }
    }

    private func showFailure(_ error: any Error, operation: String) {
        selection = .failed(failureMessage(error))
        // Foundation error descriptions may contain a private path.
        let label = (error as? BookmarkFailure).map { String(describing: $0) }
            ?? (error as? GitoxideError).map { String(describing: $0) }
            ?? "unknown"
        options.report("\(operation) rejected: \(label)")
    }
}
