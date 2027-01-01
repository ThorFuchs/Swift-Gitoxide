// SPDX-License-Identifier: Apache-2.0
use std::{panic::catch_unwind, ptr, slice};

use crate::{
    MAX_REPOSITORY_PATH_BYTES, object_ops,
    object_store::{Cancel, Store},
    object_wire::Request,
    repository::{self, Failure},
};

const MAX_REQUEST: usize = 8 * 1024 * 1024;

#[repr(C)]
pub struct ObjectResult {
    bytes: *mut u8,
    length: usize,
}

/// Execute a bounded object operation with one repository open.
///
/// # Safety
/// The non-null input slices and initialized output must be valid, disjoint,
/// and stay live for the call. A supplied cancellation function must be callable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn sgx_objects_v1(
    operation: u32,
    path: *const u8,
    path_length: usize,
    request: *const u8,
    request_length: usize,
    is_cancelled: Cancel,
    output: *mut ObjectResult,
) -> i32 {
    if path.is_null() || path_length == 0 || output.is_null() {
        return Failure::InvalidPath as i32;
    }
    if request.is_null() || request_length == 0 {
        return Failure::InvalidCandidate as i32;
    }
    if path_length > MAX_REPOSITORY_PATH_BYTES || request_length > MAX_REQUEST {
        return Failure::ResourceLimit as i32;
    }
    // SAFETY: The caller provides a live, initialized output slot.
    if unsafe { !(*output).bytes.is_null() || (*output).length != 0 } {
        return Failure::InvalidCandidate as i32;
    }
    catch_unwind(|| {
        if is_cancelled.is_some_and(|check| check() != 0) {
            return Failure::Cancelled as i32;
        }
        // SAFETY: The caller provides the full declared, disjoint input slices.
        let (path, request) = unsafe {
            (
                slice::from_raw_parts(path, path_length),
                slice::from_raw_parts(request, request_length),
            )
        };
        let result = repository::open(path).and_then(|repo| {
            object_ops::run(
                &mut Store::new(&repo, is_cancelled),
                operation,
                Request::new(request),
            )
        });
        match result {
            Ok(bytes) => {
                let length = bytes.len();
                let bytes = Box::into_raw(bytes.into_boxed_slice()).cast::<u8>();
                // SAFETY: The output is disjoint and takes ownership on success.
                unsafe { output.write(ObjectResult { bytes, length }) };
                0
            }
            Err(error) => error as i32,
        }
    })
    .unwrap_or(2)
}

/// Free a result returned by the object bridge.
///
/// # Safety
/// A non-null result must be initialized and either empty or uniquely own an
/// unmodified allocation from `sgx_objects_v1`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn sgx_object_result_release_v1(result: *mut ObjectResult) {
    // SAFETY: The caller supplies an initialized, uniquely held slot or null.
    if let Some(result) = unsafe { result.as_mut() } {
        if !result.bytes.is_null() {
            let data = ptr::slice_from_raw_parts_mut(result.bytes, result.length);
            // SAFETY: The allocation was created by Box::into_raw with this length.
            drop(unsafe { Box::from_raw(data) });
        }
        *result = ObjectResult {
            bytes: ptr::null_mut(),
            length: 0,
        };
    }
}

#[cfg(test)]
mod tests {
    use std::{
        fs,
        sync::atomic::{AtomicU8, Ordering},
    };

    use super::*;

    #[test]
    fn cancellation_during_an_operation_leaves_the_result_empty() {
        const CHILD: &str = "SGX_CANCELLATION_TEST_CHILD";
        if std::env::var_os(CHILD).is_none() {
            // Exercise the runtime policy in a fresh test process, without mutating
            // the environment that other Rust tests may be using concurrently.
            let run = std::process::Command::new(std::env::current_exe().unwrap())
                .args([
                    "--exact",
                    "object_ffi::tests::cancellation_during_an_operation_leaves_the_result_empty",
                ])
                .env_clear()
                .env(CHILD, "1")
                .output()
                .unwrap();
            assert!(
                run.status.success(),
                "{}\n{}",
                String::from_utf8_lossy(&run.stdout),
                String::from_utf8_lossy(&run.stderr)
            );
            return;
        }
        static CHECKS: AtomicU8 = AtomicU8::new(0);
        extern "C" fn cancel_after_open() -> u8 {
            u8::from(CHECKS.fetch_add(1, Ordering::Relaxed) != 0)
        }

        let fixture = tempfile::tempdir().unwrap();
        let root = fixture.path().canonicalize().unwrap();
        fs::create_dir(root.join("objects")).unwrap();
        fs::create_dir(root.join("refs")).unwrap();
        fs::write(root.join("HEAD"), b"ref: refs/heads/main\n").unwrap();
        fs::write(
            root.join("config"),
            b"[core]\nbare = true\nrepositoryformatversion = 0\n",
        )
        .unwrap();
        let path = root.to_str().unwrap().as_bytes();
        let request = [1; 20];
        let mut result = ObjectResult {
            bytes: ptr::null_mut(),
            length: 0,
        };
        // SAFETY: Both slices and the empty output are live and disjoint.
        let status = unsafe {
            sgx_objects_v1(
                1,
                path.as_ptr(),
                path.len(),
                request.as_ptr(),
                request.len(),
                Some(cancel_after_open),
                &mut result,
            )
        };
        assert_eq!(status, Failure::Cancelled as i32);
        assert_eq!(CHECKS.load(Ordering::Relaxed), 2);
        assert!(result.bytes.is_null());
        assert_eq!(result.length, 0);
    }
}
