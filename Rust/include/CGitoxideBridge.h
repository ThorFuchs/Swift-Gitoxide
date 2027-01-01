// SPDX-License-Identifier: Apache-2.0
#ifndef SWIFT_GITOXIDE_BRIDGE_H
#define SWIFT_GITOXIDE_BRIDGE_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

#define SGX_ABI_VERSION 1
#define SGX_OK 0
#define SGX_INVALID_INPUT 1
#define SGX_INTERNAL_ERROR 2
#define SGX_REPOSITORY_NOT_FOUND 3
#define SGX_NOT_BARE_REPOSITORY 4
#define SGX_PATH_REDIRECTION 5
#define SGX_ACCESS_DENIED 6
#define SGX_UNSAFE_REPOSITORY_CONFIG 7
#define SGX_UNSUPPORTED_OBJECT_FORMAT 8
#define SGX_REFERENCE_NOT_FOUND 9
#define SGX_SYMBOLIC_REFERENCE 10
#define SGX_MALFORMED_REFERENCE 11
#define SGX_RESOURCE_LIMIT 12
#define SGX_ENVIRONMENT_OVERRIDE 13
#define SGX_REPOSITORY_IO 14
#define SGX_UNSUPPORTED_REPOSITORY_FORMAT 15

#define SGX_FEATURE_BARE_MAIN_TIP 1u
#define SGX_MAX_REPOSITORY_PATH_BYTES 4096

uint32_t sgx_abi_version(void);
uint32_t sgx_bridge_features_v1(void);

/* Decode exactly 40 lowercase ASCII hex bytes into exactly 20 bytes.
 * Both buffers are borrowed for this call and must be valid and disjoint.
 * The output stays untouched on failure. No NUL terminator is required. */
int32_t sgx_decode_oid_v1(const uint8_t *input, size_t length,
                          uint8_t *output, size_t capacity);

/* Read the direct refs/heads/main target of the exact bare directory at path.
 * Path is 1–SGX_MAX_REPOSITORY_PATH_BYTES UTF-8 bytes with no NUL terminator.
 * Both buffers are borrowed for this call and must be valid and disjoint.
 * Success copies exactly 20 bytes (capacity must be 20). Failure leaves output untouched. */
int32_t sgx_bare_main_tip_v1(const uint8_t *path, size_t length,
                            uint8_t *output, size_t capacity);
#ifdef __cplusplus
}
#endif
#endif
