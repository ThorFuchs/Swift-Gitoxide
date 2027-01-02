// SPDX-License-Identifier: Apache-2.0
#![deny(unsafe_op_in_unsafe_fn)]
use std::{panic::catch_unwind, ptr, slice};

mod candidate;
mod object_ffi;
mod object_ops;
mod object_store;
mod object_wire;
mod ref_ffi;
mod ref_publication;
#[cfg(test)]
mod ref_transaction_tests;
mod repository;

const MAX_REPOSITORY_PATH_BYTES: usize = 4096;

#[unsafe(no_mangle)]
pub extern "C" fn sgx_abi_version() -> u32 {
    1
}

fn nibble(byte: u8) -> Option<u8> {
    match byte {
        b'0'..=b'9' => Some(byte - b'0'),
        b'a'..=b'f' => Some(byte - b'a' + 10),
        _ => None,
    }
}

fn decode(input: &[u8]) -> Option<[u8; 20]> {
    let mut result = [0; 20];
    let (pairs, rest) = input.as_chunks::<2>();
    if !rest.is_empty() || pairs.len() != result.len() {
        return None;
    }
    for (out, pair) in result.iter_mut().zip(pairs) {
        *out = (nibble(pair[0])? << 4) | nibble(pair[1])?;
    }
    Some(result)
}

/// Decode a canonical object name without retaining caller memory.
///
/// # Safety
/// For valid lengths, non-null buffers must be readable (input) and writable
/// (output) for their full declared sizes, disjoint, and live until return.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn sgx_decode_oid_v1(
    input: *const u8,
    length: usize,
    output: *mut u8,
    capacity: usize,
) -> i32 {
    if input.is_null() || output.is_null() || length != 40 || capacity != 20 {
        return 1;
    }
    catch_unwind(|| {
        // SAFETY: The FFI contract supplies 40 readable bytes for this call.
        let bytes = unsafe { slice::from_raw_parts(input, length) };
        let Some(decoded) = decode(bytes) else {
            return 1;
        };
        // SAFETY: The output holds 20 bytes and cannot overlap the local array.
        unsafe { ptr::copy_nonoverlapping(decoded.as_ptr(), output, decoded.len()) };
        0
    })
    .unwrap_or(2)
}

#[unsafe(no_mangle)]
pub extern "C" fn sgx_bridge_features_v1() -> u32 {
    1 | 2 | 4
}

/// Read a direct main tip without retaining caller memory.
///
/// # Safety
/// For valid lengths, non-null buffers must be readable (path) and writable
/// (output) for their full declared sizes, disjoint, and live until return.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn sgx_bare_main_tip_v1(
    path: *const u8,
    length: usize,
    output: *mut u8,
    capacity: usize,
) -> i32 {
    if path.is_null() || output.is_null() || length == 0 || capacity != 20 {
        return 1;
    }
    if length > MAX_REPOSITORY_PATH_BYTES {
        return repository::Failure::ResourceLimit as i32;
    }
    catch_unwind(|| {
        // SAFETY: The FFI contract supplies length readable bytes for this call.
        let path = unsafe { slice::from_raw_parts(path, length) };
        let oid = match repository::main_tip(path) {
            Ok(oid) => oid,
            Err(error) => return error as i32,
        };
        // SAFETY: The output holds 20 bytes and cannot overlap the local array.
        unsafe { ptr::copy_nonoverlapping(oid.as_ptr(), output, oid.len()) };
        0
    })
    .unwrap_or(2)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_invalid_buffers_without_writing() {
        let input = [b'0'; 40];
        let mut output = [0xaa; 20];
        let (src, dst) = (input.as_ptr(), output.as_mut_ptr());
        // SAFETY: Nulls are rejected. All other lengths fit the buffers.
        unsafe {
            assert_eq!(sgx_decode_oid_v1(ptr::null(), 40, dst, 20), 1);
            assert_eq!(sgx_decode_oid_v1(src, 40, ptr::null_mut(), 20), 1);
            assert_eq!(sgx_decode_oid_v1(src, 39, dst, 20), 1);
            assert_eq!(sgx_decode_oid_v1(src, 40, dst, 19), 1);
        }
        assert_eq!(output, [0xaa; 20]);
    }

    #[test]
    fn validates_the_entire_input_before_copying() {
        let mut input = [b'f'; 40];
        input[39] = 0;
        let mut output = [0xaa; 20];
        // SAFETY: Separate arrays with matching lengths.
        let rc = unsafe { sgx_decode_oid_v1(input.as_ptr(), 40, output.as_mut_ptr(), 20) };
        assert_eq!(rc, 1);
        assert_eq!(output, [0xaa; 20]);
    }

    #[test]
    fn repository_errors_leave_output_untouched() {
        let path = b"relative.git";
        let oversized = [b'/'; MAX_REPOSITORY_PATH_BYTES + 1];
        let mut output = [0xaa; 20];
        let (src, dst) = (path.as_ptr(), output.as_mut_ptr());
        // SAFETY: Nulls are rejected and lengths fit separate live buffers.
        unsafe {
            assert_eq!(sgx_bare_main_tip_v1(ptr::null(), path.len(), dst, 20), 1);
            assert_eq!(
                sgx_bare_main_tip_v1(src, path.len(), ptr::null_mut(), 20),
                1
            );
            assert_eq!(sgx_bare_main_tip_v1(src, 0, dst, 20), 1);
            assert_eq!(sgx_bare_main_tip_v1(src, path.len(), dst, 19), 1);
            assert_eq!(
                sgx_bare_main_tip_v1(oversized.as_ptr(), oversized.len(), dst, 20),
                repository::Failure::ResourceLimit as i32
            );
            assert_eq!(sgx_bare_main_tip_v1(src, path.len(), dst, 20), 1);
        }
        assert_eq!(output, [0xaa; 20]);
    }
}
