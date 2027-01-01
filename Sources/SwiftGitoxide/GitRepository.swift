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
        guard sgx_abi_version() == SGX_ABI_VERSION,
              sgx_bridge_features_v1() & SGX_FEATURE_BARE_MAIN_TIP != 0 else {
            throw .incompatibleBridge
        }

        let pathLimit = Int(SGX_MAX_REPOSITORY_PATH_BYTES)
        let pathBytes = path.utf8.prefix(pathLimit + 1)
        guard pathBytes.count <= pathLimit else { throw .resourceLimitExceeded }
        var result = [UInt8](repeating: 0, count: 20)
        let status = Array(pathBytes).withUnsafeBufferPointer { input in
            result.withUnsafeMutableBufferPointer { output in
                sgx_bare_main_tip_v1(input.baseAddress, input.count, output.baseAddress, output.count)
            }
        }
        switch status {
        case SGX_OK: return GitObjectID(validatedBytes: result)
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
        default: throw .bridgeFailure
        }
    }
}
