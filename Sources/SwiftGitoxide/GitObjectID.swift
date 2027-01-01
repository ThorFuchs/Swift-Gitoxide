// SPDX-License-Identifier: Apache-2.0
internal import CGitoxideBridge

/// Errors crossing the Swift and Rust boundary.
public enum GitoxideError: Error, Equatable, Sendable {
    case incompatibleBridge
    case invalidObjectID
    case bridgeFailure
    case invalidRepositoryPath
    case repositoryNotFound
    case notBareRepository
    case pathRedirection
    case accessDenied
    case unsafeRepositoryConfiguration
    case unsupportedObjectFormat
    case referenceNotFound
    case symbolicReference
    case malformedReference
    case resourceLimitExceeded
    case environmentOverride
    case repositoryIO
    case unsupportedRepositoryFormat
    case invalidTreePath
    case objectNotFound
    case corruptObject
    case pathNotFound
    case unexpectedObjectType
    case unsupportedTreeMode
    case invalidCandidate
    case invalidTreePage
    case cancelled
    case invalidReferenceName
    case referenceBusy
    case referenceConflict
    /// Publication was attempted and its result could not be established.
    case referenceOutcomeUnknown
    case alreadyExists(previous: GitObjectID)
    case staleBase(actual: GitObjectID)
}

/// A canonical full-length SHA-1 object name. Parsing does not establish
/// existence, reachability or permission to access an object.
public struct GitObjectID: Hashable, Sendable, CustomStringConvertible {
    /// Twenty bytes in Git order.
    public let bytes: [UInt8]

    init(validatedBytes: [UInt8]) {
        bytes = validatedBytes
    }

    /// Accepts exactly 40 lowercase hexadecimal ASCII characters.
    public init(hex: String) throws {
        guard sgx_abi_version() == SGX_ABI_VERSION else { throw GitoxideError.incompatibleBridge }
        guard hex.utf8.prefix(41).count == 40 else { throw GitoxideError.invalidObjectID }
        var result = [UInt8](repeating: 0, count: 20)
        let status = Array(hex.utf8).withUnsafeBufferPointer { input in
            result.withUnsafeMutableBufferPointer { output in
                sgx_decode_oid_v1(input.baseAddress, input.count, output.baseAddress, output.count)
            }
        }
        switch status {
        case SGX_OK: bytes = result
        case SGX_INVALID_INPUT: throw GitoxideError.invalidObjectID
        default: throw GitoxideError.bridgeFailure
        }
    }

    public var description: String {
        let digits = Array("0123456789abcdef".utf8)
        return String(decoding: bytes.flatMap { [digits[Int($0 >> 4)], digits[Int($0 & 15)]] }, as: UTF8.self)
    }
}
