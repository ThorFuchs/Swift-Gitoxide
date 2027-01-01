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
#define SGX_INVALID_TREE_PATH 16
#define SGX_OBJECT_NOT_FOUND 17
#define SGX_CORRUPT_OBJECT 18
#define SGX_PATH_NOT_FOUND 19
#define SGX_UNEXPECTED_OBJECT_TYPE 20
#define SGX_UNSUPPORTED_TREE_MODE 21
#define SGX_INVALID_CANDIDATE 22
#define SGX_INVALID_TREE_PAGE 23
#define SGX_CANCELLED 24

#define SGX_FEATURE_BARE_MAIN_TIP 1u
#define SGX_FEATURE_LOCAL_OBJECTS 2u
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

#define SGX_OBJECT_HEADER 1u
#define SGX_OBJECT_BLOB_AT_PATH 2u
#define SGX_OBJECT_TREE_PAGE 3u
#define SGX_OBJECT_COMMIT 4u
#define SGX_OBJECT_CREATE_CANDIDATE 5u
#define SGX_MAX_OBJECT_REQUEST_BYTES 8388608u

typedef struct {
    uint8_t *bytes;
    size_t length;
} sgx_object_result_v1;

/* Path and request are borrowed, disjoint slices. Output must be initialized
 * to {NULL, 0} and is untouched on failure. On success it owns an immutable
 * Rust allocation. Release it exactly once with sgx_object_result_release_v1.
 * The optional cancellation callback runs synchronously on the calling thread.
 * Requests and responses use the byte layouts in Documentation/GX02.md. */
int32_t sgx_objects_v1(uint32_t operation, const uint8_t *path, size_t path_length,
                       const uint8_t *request, size_t request_length,
                       uint8_t (*is_cancelled)(void), sgx_object_result_v1 *output);

/* Release and clear a valid result returned by sgx_objects_v1. */
void sgx_object_result_release_v1(sgx_object_result_v1 *result);
#ifdef __cplusplus
}
#endif
#endif
