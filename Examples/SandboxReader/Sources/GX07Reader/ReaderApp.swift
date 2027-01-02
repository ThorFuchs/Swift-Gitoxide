// SPDX-License-Identifier: Apache-2.0
import AppKit
import Darwin
import OSLog
import SwiftGitoxide
import SwiftUI

private let log = Logger(subsystem: "io.github.ThorFuchs.SwiftGitoxide.SandboxReader", category: "selection")

@main
struct ReaderApp: App {
    var body: some Scene {
        WindowGroup("Gitoxide Sandbox Reader") {
            ReaderView(probePath: probePath)
        }
        .windowResizability(.contentSize)
    }

    private var probePath: String? {
        let arguments = CommandLine.arguments
        guard arguments.count == 3, arguments[1] == "--probe" else { return nil }
        return arguments[2]
    }
}

private struct RepositoryRead: Sendable {
    let tip: GitObjectID
    let tree: GitObjectID
    let entries: [GitTreeEntry]
    let hasMore: Bool
}

private func inspectRepository(at path: String) -> Result<RepositoryRead, GitoxideError> {
    do {
        let tip = try GitRepository.mainTip(at: path)
        let commit = try GitRepository.readCommit(at: path, id: tip)
        let page = try GitRepository.readTree(at: path, revision: tip, limit: 8)
        return .success(RepositoryRead(tip: tip, tree: commit.tree, entries: page.entries, hasMore: page.next != nil))
    } catch {
        return .failure(error)
    }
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
        case failed(GitoxideError)
    }

    let probePath: String?
    @State private var selection = Selection.idle
    @State private var probeResult: String?
    @State private var busy = false

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Button("Choose Bare Repository…", action: chooseRepository)
                .keyboardShortcut(.defaultAction)
                .disabled(busy)

            switch selection {
            case .idle:
                Text("Choose the bare repository folder to read its main branch.")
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
            case .failed(let error):
                Text("Read failed: \(String(describing: error))")
                    .foregroundStyle(.red)
            }

            if let probePath {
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
        .task {
            if let probePath { checkUnselected(probePath) }
        }
    }

    private func checkUnselected(_ path: String) {
        do {
            _ = try GitRepository.mainTip(at: path)
            probeResult = "Path probe: read succeeded"
            log.notice("Path probe succeeded")
        } catch {
            probeResult = "Path probe: \(error)"
            log.notice("Path probe failed: \(String(describing: error), privacy: .public)")
        }
    }

    private func chooseRepository() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.resolvesAliases = false
        panel.prompt = "Read"
        if let probePath {
            panel.directoryURL = URL(fileURLWithPath: probePath).deletingLastPathComponent()
        }
        guard panel.runModal() == .OK, let selected = panel.url else { return }

        busy = true
        selection = .reading
        // A directory URL can carry a trailing slash as a directory marker.
        // Strip just that marker and leave path components for the bridge to validate.
        let urlPath = selected.path(percentEncoded: false)
        let path = urlPath.count > 1 && urlPath.hasSuffix("/") ? String(urlPath.dropLast()) : urlPath
        let diagnose = probePath == path
        Task {
            // The open panel starts access for the returned URL. Keep it until the read finishes.
            defer {
                selected.stopAccessingSecurityScopedResource()
                busy = false
            }
            let result = await Task.detached {
                if diagnose { logLegacyTraversal(at: path) }
                return inspectRepository(at: path)
            }.value
            switch result {
            case .success(let reading):
                selection = .read(reading)
                log.notice("Selected repository read succeeded")
            case .failure(let error):
                selection = .failed(error)
                log.notice("Selected repository read failed: \(String(describing: error), privacy: .public)")
            }
        }
    }
}
