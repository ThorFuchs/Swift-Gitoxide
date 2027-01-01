// SPDX-License-Identifier: Apache-2.0
internal import CGitoxideBridge

/// Local operations on explicitly named bare Git repositories.
public enum GitRepository {
    /// Reads the direct `refs/heads/main` target in a bare SHA-1 repository.
    ///
    /// Supply an absolute filesystem path without symlink, empty, `.` or `..`
    /// components. This synchronous read checks the reference, with object
    /// existence and reachability left to the caller. Calls share no handles.
    public static func mainTip(at path: String) throws(GitoxideError) -> GitObjectID {
        try checkBridge(feature: SGX_FEATURE_BARE_MAIN_TIP)
        let pathBytes = try repositoryPathBytes(path)
        var result = [UInt8](repeating: 0, count: 20)
        let status = pathBytes.withUnsafeBufferPointer { input in
            result.withUnsafeMutableBufferPointer { output in
                sgx_bare_main_tip_v1(input.baseAddress, input.count, output.baseAddress, output.count)
            }
        }
        try checkRepositoryStatus(status)
        return GitObjectID(validatedBytes: result)
    }
}

func checkBridge(feature: UInt32) throws(GitoxideError) {
    guard sgx_abi_version() == SGX_ABI_VERSION, sgx_bridge_features_v1() & feature == feature else {
        throw .incompatibleBridge
    }
}

func repositoryPathBytes(_ path: String) throws(GitoxideError) -> [UInt8] {
    let limit = Int(SGX_MAX_REPOSITORY_PATH_BYTES)
    let bytes = path.utf8.prefix(limit + 1)
    guard bytes.count <= limit else { throw .resourceLimitExceeded }
    return Array(bytes)
}

func checkRepositoryStatus(_ status: Int32) throws(GitoxideError) {
    switch status {
    case SGX_OK: return
    case SGX_INVALID_INPUT: throw .invalidRepositoryPath
    case SGX_REPOSITORY_NOT_FOUND: throw .repositoryNotFound
    case SGX_NOT_BARE_REPOSITORY: throw .notBareRepository
    case SGX_PATH_REDIRECTION: throw .pathRedirection
    case SGX_ACCESS_DENIED: throw .accessDenied
    case SGX_UNSAFE_REPOSITORY_CONFIG: throw .unsafeRepositoryConfiguration
    case SGX_UNSUPPORTED_OBJECT_FORMAT: throw .unsupportedObjectFormat
    case SGX_REFERENCE_NOT_FOUND: throw .referenceNotFound
    case SGX_SYMBOLIC_REFERENCE: throw .symbolicReference
    case SGX_MALFORMED_REFERENCE: throw .malformedReference
    case SGX_RESOURCE_LIMIT: throw .resourceLimitExceeded
    case SGX_ENVIRONMENT_OVERRIDE: throw .environmentOverride
    case SGX_REPOSITORY_IO: throw .repositoryIO
    case SGX_UNSUPPORTED_REPOSITORY_FORMAT: throw .unsupportedRepositoryFormat
    case SGX_INVALID_TREE_PATH: throw .invalidTreePath
    case SGX_OBJECT_NOT_FOUND: throw .objectNotFound
    case SGX_CORRUPT_OBJECT: throw .corruptObject
    case SGX_PATH_NOT_FOUND: throw .pathNotFound
    case SGX_UNEXPECTED_OBJECT_TYPE: throw .unexpectedObjectType
    case SGX_UNSUPPORTED_TREE_MODE: throw .unsupportedTreeMode
    case SGX_INVALID_CANDIDATE: throw .invalidCandidate
    case SGX_INVALID_TREE_PAGE: throw .invalidTreePage
    case SGX_CANCELLED: throw .cancelled
    case SGX_INVALID_REFERENCE_NAME: throw .invalidReferenceName
    case SGX_REFERENCE_BUSY: throw .referenceBusy
    case SGX_REFERENCE_CONFLICT: throw .referenceConflict
    case SGX_REFERENCE_OUTCOME_UNKNOWN: throw .referenceOutcomeUnknown
    default: throw .bridgeFailure
    }
}
