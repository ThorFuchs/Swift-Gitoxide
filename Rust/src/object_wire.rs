// SPDX-License-Identifier: Apache-2.0
use gix::hash::ObjectId;

use crate::repository::Failure;

pub(crate) struct Request<'a>(&'a [u8]);

impl<'a> Request<'a> {
    pub(crate) fn new(bytes: &'a [u8]) -> Self {
        Self(bytes)
    }

    fn take<const N: usize>(&mut self) -> Result<[u8; N], Failure> {
        let (value, rest) = self
            .0
            .split_first_chunk()
            .ok_or(Failure::InvalidCandidate)?;
        self.0 = rest;
        Ok(*value)
    }

    pub(crate) fn u32(&mut self) -> Result<u32, Failure> {
        Ok(u32::from_be_bytes(self.take()?))
    }

    pub(crate) fn i32(&mut self) -> Result<i32, Failure> {
        Ok(i32::from_be_bytes(self.take()?))
    }

    pub(crate) fn i64(&mut self) -> Result<i64, Failure> {
        Ok(i64::from_be_bytes(self.take()?))
    }

    pub(crate) fn id(&mut self) -> Result<ObjectId, Failure> {
        Ok(ObjectId::Sha1(self.take()?))
    }

    pub(crate) fn bytes(&mut self, limit: usize) -> Result<&'a [u8], Failure> {
        let size = self.u32()? as usize;
        if size > limit {
            return Err(Failure::ResourceLimit);
        }
        let (value, rest) = self
            .0
            .split_at_checked(size)
            .ok_or(Failure::InvalidCandidate)?;
        self.0 = rest;
        Ok(value)
    }

    pub(crate) fn end(self) -> Result<(), Failure> {
        if self.0.is_empty() {
            Ok(())
        } else {
            Err(Failure::InvalidCandidate)
        }
    }
}

pub(crate) fn push_bytes(output: &mut Vec<u8>, bytes: &[u8]) {
    output.extend_from_slice(&(bytes.len() as u32).to_be_bytes());
    output.extend_from_slice(bytes);
}
