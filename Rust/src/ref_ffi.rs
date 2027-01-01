// SPDX-License-Identifier: Apache-2.0
use std::{
    panic::catch_unwind,
    ptr, slice,
    sync::atomic::{AtomicBool, Ordering},
};

use gix::{
    hash::ObjectId,
    refs::{Target, transaction::PreviousValue},
};

use crate::{
    MAX_REPOSITORY_PATH_BYTES,
    object_store::{Cancel, check_cancelled},
    object_wire::Request,
    ref_publication::{self, BranchName, Observed, Update},
    repository::{self, Failure},
};

const MAX_NAME: usize = 1024;
const MAX_REQUEST: usize = 4 + MAX_NAME + 40;
const OUTPUT_LEN: usize = 21;
const CREATE_ONLY: u32 = 1;
const COMPARE_AND_SWAP: u32 = 2;
const READ: u32 = 3;
const ALREADY_EXISTS: i32 = 29;
const STALE_BASE: i32 = 30;

/// Observe or conditionally publish a direct branch ref.
///
/// # Safety
/// The caller supplies live, disjoint slices of the declared lengths. Output
/// must be writable and the optional callback must be callable until return.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn sgx_reference_v1(
    operation: u32,
    path: *const u8,
    path_length: usize,
    request: *const u8,
    request_length: usize,
    is_cancelled: Cancel,
    output: *mut u8,
    capacity: usize,
) -> i32 {
    if path.is_null() || path_length == 0 {
        return Failure::InvalidPath as i32;
    }
    if request.is_null() || request_length == 0 || output.is_null() || capacity != OUTPUT_LEN {
        return Failure::InvalidReferenceName as i32;
    }
    if path_length > MAX_REPOSITORY_PATH_BYTES || request_length > MAX_REQUEST {
        return Failure::ResourceLimit as i32;
    }
    let attempted = AtomicBool::new(false);
    match catch_unwind(|| {
        // SAFETY: The caller provides both live, disjoint buffers as documented.
        let (path, request) = unsafe {
            (
                slice::from_raw_parts(path, path_length),
                slice::from_raw_parts(request, request_length),
            )
        };
        let (status, observed) = match run(operation, path, request, is_cancelled, &attempted) {
            Ok(result) => result,
            Err(error) => return error as i32,
        };
        let mut bytes = [0; OUTPUT_LEN];
        if let Some(id) = observed {
            bytes[0] = 1;
            bytes[1..].copy_from_slice(id.as_slice());
        }
        // SAFETY: The output holds OUTPUT_LEN bytes and cannot overlap the local array.
        unsafe { ptr::copy_nonoverlapping(bytes.as_ptr(), output, bytes.len()) };
        status
    }) {
        Ok(status) => status,
        Err(_) if attempted.load(Ordering::Relaxed) => Failure::ReferenceOutcomeUnknown as i32,
        Err(_) => 2,
    }
}

fn run(
    operation: u32,
    path: &[u8],
    request: &[u8],
    cancel: Cancel,
    attempted: &AtomicBool,
) -> Result<(i32, Option<ObjectId>), Failure> {
    check_cancelled(cancel)?;
    let mut request = Request::new(request);
    let name = BranchName::parse(request.bytes(MAX_NAME)?)?;
    let expected = match operation {
        READ => {
            request.end()?;
            return ref_publication::read(&repository::open(path)?, &name).map(|id| (0, id));
        }
        CREATE_ONLY => PreviousValue::MustNotExist,
        COMPARE_AND_SWAP => PreviousValue::MustExistAndMatch(Target::Object(request.id()?)),
        _ => return Err(Failure::InvalidReferenceName),
    };
    let target = request.id()?;
    request.end()?;
    let update = Update {
        name,
        expected,
        target,
    };
    match ref_publication::publish(&repository::open(path)?, update, cancel, attempted)? {
        Observed::Applied(previous) => Ok((0, previous)),
        Observed::AlreadyExists(previous) => Ok((ALREADY_EXISTS, Some(previous))),
        Observed::Stale(previous) => Ok((STALE_BASE, Some(previous))),
    }
}
