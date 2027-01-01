// SPDX-License-Identifier: Apache-2.0
use std::collections::{BTreeMap, HashSet};

use gix::{
    actor::Signature,
    date::Time,
    hash::ObjectId,
    objs::{
        Commit, Kind, Tree, WriteTo,
        tree::{Entry, EntryKind},
    },
};

use crate::{
    object_ops::{
        self, COMMIT_LIMIT, EXEC_MODE, FILE_MODE, PARENT_LIMIT, PATH_LIMIT, TREE_ENTRIES_LIMIT,
        TREE_LIMIT, TREE_MODE,
    },
    object_store::{OBJECT_LIMIT, Object, Store, object_id},
    object_wire::Request,
    repository::Failure,
};

const EDIT_LIMIT: usize = 128;
const STAGED_BYTES_LIMIT: usize = 16 * 1024 * 1024;
const STAGED_OBJECT_LIMIT: usize = 1024;
const IDENTITY_LIMIT: usize = 512;
const MESSAGE_LIMIT: usize = 64 * 1024;

enum Change<'a> {
    Remove,
    Write(EntryKind, &'a [u8]),
}

struct Edit<'a> {
    path: Vec<&'a [u8]>,
    change: Change<'a>,
}

#[derive(Default)]
struct Plan {
    objects: Vec<(ObjectId, Object)>,
    ids: HashSet<ObjectId>,
    bytes: usize,
}

impl Plan {
    fn add(&mut self, kind: Kind, bytes: Vec<u8>) -> Result<ObjectId, Failure> {
        let id = object_id(kind, &bytes)?;
        if self.ids.insert(id) {
            self.bytes += bytes.len();
            if self.bytes > STAGED_BYTES_LIMIT || self.objects.len() == STAGED_OBJECT_LIMIT {
                return Err(Failure::ResourceLimit);
            }
            self.objects.push((id, Object { kind, bytes }));
        }
        Ok(id)
    }
}

pub(crate) fn create(store: &mut Store, mut request: Request<'_>) -> Result<Vec<u8>, Failure> {
    let parent_count = request.u32()? as usize;
    if parent_count > PARENT_LIMIT {
        return Err(Failure::ResourceLimit);
    }
    let mut parents = HashSet::new();
    let mut commit = Commit {
        tree: ObjectId::Sha1([0; 20]),
        parents: Default::default(),
        author: Signature::default(),
        committer: Signature::default(),
        encoding: None,
        message: Default::default(),
        extra_headers: Vec::new(),
    };
    for _ in 0..parent_count {
        let id = request.id()?;
        if id.is_null() || !parents.insert(id) {
            return Err(Failure::InvalidCandidate);
        }
        commit.parents.push(id);
    }
    commit.author = read_signature(&mut request)?;
    commit.committer = read_signature(&mut request)?;
    let message = request.bytes(MESSAGE_LIMIT)?;
    if message.contains(&0) {
        return Err(Failure::InvalidCandidate);
    }
    commit.message = message.into();

    let edit_count = request.u32()? as usize;
    if edit_count > EDIT_LIMIT {
        return Err(Failure::ResourceLimit);
    }
    let mut edits = Vec::with_capacity(edit_count);
    for _ in 0..edit_count {
        store.check_cancelled()?;
        let mode = request.u32()?;
        let path = object_ops::path_components(request.bytes(PATH_LIMIT)?, false)?;
        let change = match mode {
            0 => Change::Remove,
            mode if mode == u32::from(FILE_MODE) => {
                Change::Write(EntryKind::Blob, request.bytes(OBJECT_LIMIT)?)
            }
            mode if mode == u32::from(EXEC_MODE) => {
                Change::Write(EntryKind::BlobExecutable, request.bytes(OBJECT_LIMIT)?)
            }
            _ => return Err(Failure::UnsupportedTreeMode),
        };
        edits.push(Edit { path, change });
    }
    request.end()?;
    edits.sort_unstable_by(|a, b| a.path.cmp(&b.path));
    if edits
        .windows(2)
        .any(|pair| pair[1].path.starts_with(&pair[0].path))
    {
        return Err(Failure::InvalidCandidate);
    }

    let mut base = None;
    for (index, id) in commit.parents.iter().enumerate() {
        let parent = store.read(*id)?;
        let parsed = object_ops::parse_commit(&parent)?;
        if index == 0 {
            base = Some(parsed.tree());
        }
    }
    let mut plan = Plan::default();
    let tree = apply_edits(store, &mut plan, base, &edits, 0)?;
    commit.tree = match tree {
        Some(tree) => tree,
        None => plan.add(Kind::Tree, Vec::new())?,
    };
    let mut bytes = Vec::new();
    commit
        .write_to(&mut bytes)
        .map_err(|_| Failure::InvalidCandidate)?;
    if bytes.len() > COMMIT_LIMIT {
        return Err(Failure::ResourceLimit);
    }
    let id = plan.add(Kind::Commit, bytes)?;
    store.write_all(&plan.objects)?;
    Ok(id.as_slice().to_vec())
}

fn read_signature(request: &mut Request<'_>) -> Result<Signature, Failure> {
    let name = request.bytes(IDENTITY_LIMIT)?;
    let email = request.bytes(IDENTITY_LIMIT)?;
    let seconds = request.i64()?;
    let minutes = request.i32()?;
    let valid = |bytes: &[u8]| {
        std::str::from_utf8(bytes).is_ok_and(|text| !text.is_empty() && text.trim() == text)
            && !bytes
                .iter()
                .any(|byte| matches!(byte, b'<' | b'>') || byte.is_ascii_control())
    };
    if !valid(name)
        || !valid(email)
        || seconds < 0
        || !(-1439..=1439).contains(&minutes)
        || email.contains(&b' ')
    {
        return Err(Failure::InvalidCandidate);
    }
    Ok(Signature {
        name: name.into(),
        email: email.into(),
        time: Time {
            seconds,
            offset: minutes * 60,
        },
    })
}

fn apply_edits(
    store: &mut Store,
    plan: &mut Plan,
    base: Option<ObjectId>,
    edits: &[Edit<'_>],
    depth: usize,
) -> Result<Option<ObjectId>, Failure> {
    store.check_cancelled()?;
    let mut entries = BTreeMap::<Vec<u8>, Entry>::new();
    if let Some(base) = base {
        let tree = store.read(base)?;
        object_ops::scan_tree(store, &tree, |_, entry| {
            entries.insert(entry.filename.to_vec(), entry.into());
        })?;
        if edits.is_empty() {
            return Ok(Some(base));
        }
    }
    for group in edits.chunk_by(|a, b| a.path[depth] == b.path[depth]) {
        store.check_cancelled()?;
        let name = group[0].path[depth];
        let previous = entries.remove(name);
        let updated = if group[0].path.len() == depth + 1 {
            if previous
                .as_ref()
                .is_some_and(|entry| entry.mode.value() == TREE_MODE)
            {
                return Err(Failure::UnexpectedObjectType);
            }
            match group[0].change {
                Change::Remove if previous.is_none() => return Err(Failure::PathNotFound),
                Change::Remove => None,
                Change::Write(kind, data) => {
                    let oid = plan.add(Kind::Blob, data.to_vec())?;
                    Some(Entry {
                        mode: kind.into(),
                        filename: name.into(),
                        oid,
                    })
                }
            }
        } else {
            if previous
                .as_ref()
                .is_some_and(|entry| entry.mode.value() != TREE_MODE)
            {
                return Err(Failure::UnexpectedObjectType);
            }
            apply_edits(
                store,
                plan,
                previous.map(|entry| entry.oid),
                group,
                depth + 1,
            )?
            .map(|oid| Entry {
                mode: EntryKind::Tree.into(),
                filename: name.into(),
                oid,
            })
        };
        if let Some(entry) = updated {
            entries.insert(name.to_vec(), entry);
        }
    }
    if entries.is_empty() {
        return Ok(None);
    }
    if entries.len() > TREE_ENTRIES_LIMIT {
        return Err(Failure::ResourceLimit);
    }
    let mut tree = Tree {
        entries: entries.into_values().collect(),
    };
    tree.entries.sort_unstable();
    let size: usize = tree
        .entries
        .iter()
        .map(|entry| entry.filename.len() + 28)
        .sum();
    if size > TREE_LIMIT {
        return Err(Failure::ResourceLimit);
    }
    let mut bytes = Vec::with_capacity(size);
    tree.write_to(&mut bytes)
        .map_err(|_| Failure::InvalidCandidate)?;
    plan.add(Kind::Tree, bytes).map(Some)
}
