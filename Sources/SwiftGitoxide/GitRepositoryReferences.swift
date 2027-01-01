// SPDX-License-Identifier: Apache-2.0
internal import CGitoxideBridge

public struct GitReferenceUpdate: Equatable, Sendable {
    /// The direct value observed while holding the reference lock.
    public let previous: GitObjectID?
    public let target: GitObjectID
}

extension GitRepository {
    /// Reads the direct value of a full `refs/heads/…` name, or `nil` if absent.
    /// Use a fresh observation as input to reconciliation after an unknown outcome.
    public static func directReference(
        at repositoryPath: String, reference: String
    ) throws(GitoxideError) -> GitObjectID? {
        try referenceOperation(SGX_REFERENCE_READ, at: repositoryPath, reference: reference, ids: [])
    }

    /// Publishes an existing commit only if the full branch name is absent.
    /// An existing identical target throws `GitoxideError.alreadyExists`.
    public static func createOnly(
        at repositoryPath: String, reference: String, target: GitObjectID
    ) throws(GitoxideError) -> GitReferenceUpdate {
        let previous = try referenceOperation(
            SGX_REFERENCE_CREATE_ONLY, at: repositoryPath, reference: reference, ids: [target]
        )
        return GitReferenceUpdate(previous: previous, target: target)
    }

    /// Publishes an existing commit only if the direct branch value exactly
    /// matches `expected`. Reconcile an unknown outcome before another mutation.
    public static func compareAndSwap(
        at repositoryPath: String, reference: String, expected: GitObjectID, target: GitObjectID
    ) throws(GitoxideError) -> GitReferenceUpdate {
        let previous = try referenceOperation(
            SGX_REFERENCE_COMPARE_AND_SWAP, at: repositoryPath, reference: reference, ids: [expected, target]
        )
        return GitReferenceUpdate(previous: previous, target: target)
    }
}

private func referenceOperation(
    _ operation: UInt32, at repositoryPath: String, reference: String, ids: [GitObjectID]
) throws(GitoxideError) -> GitObjectID? {
    try checkBridge(feature: SGX_FEATURE_CONDITIONAL_REFERENCES)
    let path = try repositoryPathBytes(repositoryPath)
    let nameLimit = Int(SGX_MAX_REFERENCE_NAME_BYTES)
    let name = reference.utf8.prefix(nameLimit + 1)
    guard name.count <= nameLimit else { throw .resourceLimitExceeded }
    var request = withUnsafeBytes(of: UInt32(name.count).bigEndian) { Array($0) }
    request.append(contentsOf: name)
    for id in ids {
        request.append(contentsOf: id.bytes)
    }

    var result = [UInt8](repeating: 0, count: 21)
    let status = path.withUnsafeBufferPointer { path in
        request.withUnsafeBufferPointer { request in
            result.withUnsafeMutableBufferPointer { output in
                sgx_reference_v1(operation, path.baseAddress, path.count, request.baseAddress, request.count, {
                    withUnsafeCurrentTask { $0?.isCancelled == true ? 1 : 0 }
                }, output.baseAddress, output.count)
            }
        }
    }

    switch status {
    case SGX_REFERENCE_ALREADY_EXISTS:
        guard result[0] == 1 else { throw .bridgeFailure }
        throw .alreadyExists(previous: GitObjectID(validatedBytes: Array(result.dropFirst())))
    case SGX_STALE_BASE:
        guard result[0] == 1 else { throw .bridgeFailure }
        throw .staleBase(actual: GitObjectID(validatedBytes: Array(result.dropFirst())))
    default:
        try checkRepositoryStatus(status)
    }
    switch result[0] {
    case 0: return nil
    case 1: return GitObjectID(validatedBytes: Array(result.dropFirst()))
    default: throw .bridgeFailure
    }
}
