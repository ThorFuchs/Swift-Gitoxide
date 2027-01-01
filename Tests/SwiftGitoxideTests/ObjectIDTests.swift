// SPDX-License-Identifier: Apache-2.0
import CGitoxideBridge
import SwiftGitoxide
import Testing

private let name = "0123456789abcdef0123456789abcdef01234567"

@Test func bridgeVersion() {
    #expect(sgx_abi_version() == SGX_ABI_VERSION)
    #expect(sgx_bridge_features_v1() & SGX_FEATURE_BARE_MAIN_TIP != 0)
    #expect(sgx_bridge_features_v1() & SGX_FEATURE_LOCAL_OBJECTS != 0)
    #expect(sgx_bridge_features_v1() & SGX_FEATURE_CONDITIONAL_REFERENCES != 0)
}

@Test func objectNameRoundTrip() throws {
    let oid = try GitObjectID(hex: name)
    #expect(oid.bytes.count == 20)
    #expect(oid.bytes.prefix(4) == [0x01, 0x23, 0x45, 0x67])
    #expect(oid.description == name)
    #expect(try GitObjectID(hex: oid.description) == oid)
}

private let malformed: [String] = ["", "abc", name.uppercased(), name + "0", String(name.dropLast()),
                  String(name.dropLast()) + "\0", String(name.dropLast()) + "g",
                  String(name.dropLast(2)) + "é"]

@Test(arguments: malformed)
func rejectsMalformedNames(_ input: String) {
    #expect(throws: GitoxideError.invalidObjectID) { try GitObjectID(hex: input) }
}
