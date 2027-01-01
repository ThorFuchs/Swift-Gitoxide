// SPDX-License-Identifier: Apache-2.0
import SwiftGitoxide

private func report(_ operation: () throws(GitoxideError) -> GitReferenceUpdate, holdReply: Bool = false) {
    do {
        let update = try operation()
        if holdReply { _ = readLine() }
        print("ok \(update.previous?.description ?? "-") \(update.target)")
    } catch GitoxideError.alreadyExists(let previous) {
        print("error alreadyExists \(previous)")
    } catch GitoxideError.staleBase(let actual) {
        print("error staleBase \(actual)")
    } catch {
        print("error \(error)")
    }
}

func exerciseReferences(_ arguments: [String]) async {
    precondition(arguments.count >= 3)
    let (operation, repository, reference) = (arguments[0], arguments[1], arguments[2])
    let create: @Sendable (String, String, GitObjectID) throws(GitoxideError) -> GitReferenceUpdate =
        GitRepository.createOnly(at:reference:target:)
    let compare: @Sendable (String, String, GitObjectID, GitObjectID) throws(GitoxideError) -> GitReferenceUpdate =
        GitRepository.compareAndSwap(at:reference:expected:target:)
    switch operation {
    case "read":
        do {
            let id = try GitRepository.directReference(at: repository, reference: reference)
            print("observed \(id?.description ?? "-")")
        } catch { print("error \(error)") }
    case "create", "race-create", "cancel-create":
        let id = fixtureID(arguments[3])
        if operation == "race-create" { _ = readLine() }
        if operation == "cancel-create" {
            await Task {
                withUnsafeCurrentTask { $0?.cancel() }
                report { () throws(GitoxideError) in try create(repository, reference, id) }
            }.value
        } else {
            report { () throws(GitoxideError) in try create(repository, reference, id) }
        }
    case "swap", "race-swap", "hold-before-swap", "hold-reply":
        let old = fixtureID(arguments[3])
        let new = fixtureID(arguments[4])
        if operation == "race-swap" || operation == "hold-before-swap" { _ = readLine() }
        report({ () throws(GitoxideError) in try compare(repository, reference, old, new) }, holdReply: operation == "hold-reply")
    default: fatalError("Unknown reference fixture operation")
    }
}

private func fixtureID(_ hex: String) -> GitObjectID {
    guard let id = try? GitObjectID(hex: hex) else { fatalError("Invalid fixture ID") }
    return id
}
