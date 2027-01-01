// SPDX-License-Identifier: Apache-2.0
import SwiftGitoxide
import Testing

@Test(arguments: ["", "relative.git", "/a/../bare.git", "/a/./bare.git", "/a//bare.git", "/a\0b"])
func rejectsInvalidRepositoryPath(_ path: String) {
    #expect(throws: GitoxideError.invalidRepositoryPath) { try GitRepository.mainTip(at: path) }
}

@Test func boundsUTF8RepositoryPath() {
    let path = "/" + String(repeating: "é", count: 2048)
    #expect(throws: GitoxideError.resourceLimitExceeded) { try GitRepository.mainTip(at: path) }
}
