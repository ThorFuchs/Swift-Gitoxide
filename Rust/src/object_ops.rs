// SPDX-License-Identifier: Apache-2.0
use std::collections::HashSet;

use gix::{
    hash::ObjectId,
    objs::{
        CommitRef, Kind, TreeRefIter,
        tree::{Entry, EntryRef},
    },
};

use crate::{
    candidate,
    object_store::{HASH, Object, Store},
    object_wire::{Request, push_bytes},
    repository::Failure,
};

pub(crate) const TREE_MODE: u16 = 0o40000;
pub(crate) const FILE_MODE: u16 = 0o100644;
pub(crate) const EXEC_MODE: u16 = 0o100755;
pub(crate) const TREE_LIMIT: usize = 1024 * 1024;
pub(crate) const TREE_ENTRIES_LIMIT: usize = 16_384;
pub(crate) const COMMIT_LIMIT: usize = 256 * 1024;
pub(crate) const PARENT_LIMIT: usize = 32;
pub(crate) const PATH_LIMIT: usize = 4096;
pub(crate) const PAGE_LIMIT: u32 = 256;
const COMPONENTS_LIMIT: usize = 32;
const HEADER: u32 = 1;
const BLOB: u32 = 2;
const TREE: u32 = 3;
const COMMIT: u32 = 4;
const CANDIDATE: u32 = 5;

pub(crate) fn run(
    store: &mut Store,
    operation: u32,
    mut request: Request<'_>,
) -> Result<Vec<u8>, Failure> {
    match operation {
        CANDIDATE => candidate::create(store, request),
        HEADER | COMMIT => {
            let id = request.id()?;
            request.end()?;
            let object = store.read(id)?;
            if operation == HEADER {
                object_header(object)
            } else {
                commit_info(object)
            }
        }
        BLOB | TREE => {
            let revision = request.id()?;
            let path = path_components(request.bytes(PATH_LIMIT)?, operation == TREE)?;
            let page = if operation == TREE {
                Some((request.u32()?, request.u32()?))
            } else {
                None
            };
            request.end()?;
            let entry = resolve_path(store, revision, &path)?;
            if let Some((offset, count)) = page {
                tree_page(store, entry, offset, count)
            } else {
                read_blob(store, entry)
            }
        }
        _ => Err(Failure::InvalidCandidate),
    }
}

fn object_header(object: Object) -> Result<Vec<u8>, Failure> {
    let kind = match object.kind {
        Kind::Blob => 1,
        Kind::Tree => 2,
        Kind::Commit => 3,
        Kind::Tag => return Err(Failure::UnexpectedObjectType),
    };
    let mut result = vec![kind];
    result.extend_from_slice(&(object.bytes.len() as u32).to_be_bytes());
    Ok(result)
}

pub(crate) fn parse_commit(object: &Object) -> Result<CommitRef<'_>, Failure> {
    if object.kind != Kind::Commit {
        return Err(Failure::UnexpectedObjectType);
    }
    if object.bytes.len() > COMMIT_LIMIT {
        return Err(Failure::ResourceLimit);
    }
    let commit = CommitRef::from_bytes(&object.bytes, HASH).map_err(|_| Failure::CorruptObject)?;
    if commit.parents.len() > PARENT_LIMIT {
        return Err(Failure::ResourceLimit);
    }
    non_null(commit.tree())?;
    commit.author().map_err(|_| Failure::CorruptObject)?;
    commit.committer().map_err(|_| Failure::CorruptObject)?;
    for parent in commit.parents() {
        non_null(parent)?;
    }
    Ok(commit)
}

fn commit_info(object: Object) -> Result<Vec<u8>, Failure> {
    let commit = parse_commit(&object)?;
    let mut result = Vec::new();
    result.extend_from_slice(commit.tree().as_slice());
    result.extend_from_slice(&(commit.parents.len() as u32).to_be_bytes());
    for parent in commit.parents() {
        result.extend_from_slice(parent.as_slice());
    }
    push_bytes(&mut result, commit.message);
    Ok(result)
}

fn non_null(id: ObjectId) -> Result<(), Failure> {
    if id.is_null() {
        Err(Failure::CorruptObject)
    } else {
        Ok(())
    }
}

fn valid_component(component: &[u8]) -> bool {
    !component.is_empty()
        && component.len() <= 255
        && std::str::from_utf8(component).is_ok()
        && !matches!(component, b"." | b"..")
        && !component.eq_ignore_ascii_case(b".git")
        && !component
            .iter()
            .any(|byte| matches!(byte, b'/' | b'\\') || byte.is_ascii_control())
}

pub(crate) fn path_components(path: &[u8], allow_root: bool) -> Result<Vec<&[u8]>, Failure> {
    if path.is_empty() && allow_root {
        return Ok(Vec::new());
    }
    let components: Vec<_> = path
        .split(|byte| *byte == b'/')
        .take(COMPONENTS_LIMIT + 1)
        .collect();
    if components.len() > COMPONENTS_LIMIT {
        return Err(Failure::ResourceLimit);
    }
    if !components
        .iter()
        .all(|component| valid_component(component))
    {
        return Err(Failure::InvalidTreePath);
    }
    Ok(components)
}

pub(crate) fn scan_tree(
    store: &Store,
    object: &Object,
    mut entry_fn: impl FnMut(usize, EntryRef<'_>),
) -> Result<usize, Failure> {
    if object.kind != Kind::Tree {
        return Err(Failure::CorruptObject);
    }
    if object.bytes.len() > TREE_LIMIT {
        return Err(Failure::ResourceLimit);
    }
    let mut previous: Option<EntryRef<'_>> = None;
    let mut names = HashSet::new();
    let mut raw = object.bytes.as_slice();
    for (index, entry) in TreeRefIter::from_bytes(&object.bytes, HASH).enumerate() {
        if index % 128 == 0 {
            store.check_cancelled()?;
        }
        if index == TREE_ENTRIES_LIMIT {
            return Err(Failure::ResourceLimit);
        }
        let entry = entry.map_err(|_| Failure::CorruptObject)?;
        let name: &[u8] = entry.filename.as_ref();
        let mode: &[u8] = match entry.mode.value() {
            TREE_MODE => b"40000 ",
            FILE_MODE => b"100644 ",
            EXEC_MODE => b"100755 ",
            _ => return Err(Failure::UnsupportedTreeMode),
        };
        raw = raw
            .strip_prefix(mode)
            .and_then(|bytes| bytes.strip_prefix(name))
            .and_then(|bytes| bytes.strip_prefix(b"\0"))
            .and_then(|bytes| bytes.strip_prefix(entry.oid.as_bytes()))
            .ok_or(Failure::CorruptObject)?;
        if !valid_component(entry.filename)
            || entry.oid.is_null()
            || !names.insert(entry.filename)
            || previous.is_some_and(|prior| prior >= entry)
        {
            return Err(Failure::CorruptObject);
        }
        previous = Some(entry);
        entry_fn(index, entry);
    }
    if !raw.is_empty() {
        return Err(Failure::CorruptObject);
    }
    Ok(names.len())
}

fn resolve_path(store: &mut Store, revision: ObjectId, path: &[&[u8]]) -> Result<Entry, Failure> {
    let commit = store.read(revision)?;
    let mut current = Entry {
        mode: gix::objs::tree::EntryKind::Tree.into(),
        filename: Default::default(),
        oid: parse_commit(&commit)?.tree(),
    };
    for component in path {
        if current.mode.value() != TREE_MODE {
            return Err(Failure::PathNotFound);
        }
        let tree = store.read(current.oid)?;
        let mut matched = None;
        scan_tree(store, &tree, |_, entry| {
            if entry.filename == *component {
                matched = Some(entry.into());
            }
        })?;
        current = matched.ok_or(Failure::PathNotFound)?;
    }
    Ok(current)
}

fn read_blob(store: &mut Store, entry: Entry) -> Result<Vec<u8>, Failure> {
    if entry.mode.value() == TREE_MODE {
        return Err(Failure::UnexpectedObjectType);
    }
    let blob = store.read(entry.oid)?;
    if blob.kind != Kind::Blob {
        return Err(Failure::CorruptObject);
    }
    let mut result = Vec::with_capacity(24 + blob.bytes.len());
    result.extend_from_slice(entry.oid.as_slice());
    result.extend_from_slice(&u32::from(entry.mode.value()).to_be_bytes());
    result.extend_from_slice(&blob.bytes);
    Ok(result)
}

fn tree_page(store: &mut Store, entry: Entry, offset: u32, count: u32) -> Result<Vec<u8>, Failure> {
    if count == 0 || count > PAGE_LIMIT || offset as usize > TREE_ENTRIES_LIMIT {
        return Err(Failure::InvalidTreePage);
    }
    if entry.mode.value() != TREE_MODE {
        return Err(Failure::UnexpectedObjectType);
    }
    let end = offset + count;
    let tree = store.read(entry.oid)?;
    let mut records = Vec::new();
    let total = scan_tree(store, &tree, |index, entry| {
        if (offset..end).contains(&(index as u32)) {
            records.extend_from_slice(&u32::from(entry.mode.value()).to_be_bytes());
            records.extend_from_slice(entry.oid.as_bytes());
            push_bytes(&mut records, entry.filename);
        }
    })? as u32;
    if offset > total {
        return Err(Failure::InvalidTreePage);
    }
    let next = if end < total { end } else { u32::MAX };
    let mut result = Vec::with_capacity(8 + records.len());
    result.extend_from_slice(&next.to_be_bytes());
    result.extend_from_slice(&(total.min(end) - offset).to_be_bytes());
    result.append(&mut records);
    Ok(result)
}
