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

uint32_t sgx_abi_version(void);

/* Decode exactly 40 lowercase ASCII hex bytes into exactly 20 bytes.
 * Both buffers are borrowed for this call and must be valid and disjoint.
 * The output stays untouched on failure. No NUL terminator is required. */
int32_t sgx_decode_oid_v1(const uint8_t *input, size_t length,
                          uint8_t *output, size_t capacity);
#ifdef __cplusplus
}
#endif
#endif
