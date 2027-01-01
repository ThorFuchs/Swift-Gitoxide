// SPDX-License-Identifier: Apache-2.0
use std::{
    fs::File,
    io::Write,
    os::fd::OwnedFd,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
};

use gix::{
    hash::{Kind as Hash, ObjectId},
    objs::{self, Kind},
    odb::pack,
    zlib,
};
use rustix::{
    fs::{self, AtFlags, Dir, Mode, OFlags, RenameFlags},
    io::Errno,
};

use crate::repository::{self, BareRepository, Failure};

pub(crate) const HASH: Hash = Hash::Sha1;
pub(crate) const OBJECT_LIMIT: usize = 2 * 1024 * 1024;
const LOOSE_LIMIT: usize = OBJECT_LIMIT + 64 * 1024;
const PACK_LIMIT: usize = 16 * 1024 * 1024;
const INDEX_LIMIT: usize = 512 * 1024;
const PACK_COUNT: usize = 16;
const PACK_DIRECTORY_LIMIT: usize = 256;
const DELTA_LIMIT: usize = 32;
const DELTA_ALLOCATION_LIMIT: usize = 8 * 1024 * 1024;
const READ_WORK_LIMIT: usize = 128 * 1024 * 1024;
const READ_COUNT_LIMIT: usize = 1024;
static STAGING_SEQUENCE: AtomicU64 = AtomicU64::new(0);

pub(crate) type Cancel = Option<extern "C" fn() -> u8>;

pub(crate) struct Object {
    pub(crate) kind: Kind,
    pub(crate) bytes: Vec<u8>,
}

pub(crate) struct Store {
    repo: BareRepository,
    cancel: Cancel,
    remaining: usize,
    reads_remaining: usize,
    indexes: Option<Vec<PackIndex>>,
    loaded_pack: Option<(usize, pack::data::File<Vec<u8>>)>,
}

struct PackIndex {
    stem: String,
    index: pack::index::File<Vec<u8>>,
}

impl Store {
    pub(crate) fn new(repo: BareRepository, cancel: Cancel) -> Self {
        Self {
            repo,
            cancel,
            remaining: READ_WORK_LIMIT,
            reads_remaining: READ_COUNT_LIMIT,
            indexes: None,
            loaded_pack: None,
        }
    }

    pub(crate) fn check_cancelled(&self) -> Result<(), Failure> {
        if self.cancel.is_some_and(|check| check() != 0) {
            return Err(Failure::Cancelled);
        }
        Ok(())
    }

    fn charge(&mut self, amount: usize) -> Result<(), Failure> {
        self.remaining = self
            .remaining
            .checked_sub(amount)
            .ok_or(Failure::ResourceLimit)?;
        Ok(())
    }

    pub(crate) fn read(&mut self, id: ObjectId) -> Result<Object, Failure> {
        self.check_cancelled()?;
        self.reads_remaining = self
            .reads_remaining
            .checked_sub(1)
            .ok_or(Failure::ResourceLimit)?;
        let hex = id.to_hex().to_string();
        let (prefix, name) = hex.split_at(2);
        let object = match repository::directory(&self.repo.objects, prefix)? {
            Some(fanout) => repository::read_file(&fanout, name, LOOSE_LIMIT)?,
            None => None,
        };
        let object = if let Some(input) = object {
            self.charge(input.len())?;
            let (kind, size, header_len) = loose_header(&input)?;
            self.charge(size)?;
            inflate_loose(&input, kind, size, header_len)?
        } else {
            self.read_packed(id)?
        };
        if object_id(object.kind, &object.bytes)? != id {
            return Err(Failure::CorruptObject);
        }
        self.check_cancelled()?;
        Ok(object)
    }

    fn load_indexes(&mut self) -> Result<(), Failure> {
        let mut indexes = Vec::new();
        if let Some(directory) = &self.repo.pack {
            for (position, entry) in Dir::read_from(directory)?.enumerate() {
                self.check_cancelled()?;
                if position >= PACK_DIRECTORY_LIMIT {
                    return Err(Failure::ResourceLimit);
                }
                let entry = entry?;
                let Ok(name) = entry.file_name().to_str() else {
                    continue;
                };
                let Some(stem) = name.strip_suffix(".idx") else {
                    continue;
                };
                let Some(hash) = stem.strip_prefix("pack-") else {
                    return Err(Failure::CorruptObject);
                };
                if hash.len() != 40
                    || !hash
                        .bytes()
                        .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
                {
                    return Err(Failure::CorruptObject);
                }
                if indexes.len() == PACK_COUNT {
                    return Err(Failure::ResourceLimit);
                }
                let bytes =
                    repository::read_file(directory, name, INDEX_LIMIT)?.ok_or(Failure::Io)?;
                verify_trailer(&bytes)?;
                let index = pack::index::File::from_data(bytes, PathBuf::new(), HASH)
                    .map_err(pack_failure)?;
                if index.pack_checksum().to_hex() != hash {
                    return Err(Failure::CorruptObject);
                }
                indexes.push(PackIndex {
                    stem: stem.to_owned(),
                    index,
                });
            }
            indexes.sort_unstable_by(|a, b| a.stem.cmp(&b.stem));
        }
        self.indexes = Some(indexes);
        Ok(())
    }

    fn read_packed(&mut self, id: ObjectId) -> Result<Object, Failure> {
        if self.indexes.is_none() {
            self.load_indexes()?;
        }
        let indexes = self.indexes.as_ref().ok_or(Failure::ObjectNotFound)?;
        let (position, offset) = indexes
            .iter()
            .enumerate()
            .find_map(|(position, pack)| {
                pack.index
                    .lookup(id)
                    .map(|offset| (position, pack.index.pack_offset_at_index(offset)))
            })
            .ok_or(Failure::ObjectNotFound)?;
        if self
            .loaded_pack
            .as_ref()
            .is_none_or(|(loaded, _)| *loaded != position)
        {
            let index = &indexes[position];
            let dir = self.repo.pack.as_ref().ok_or(Failure::ObjectNotFound)?;
            let bytes = repository::read_file(dir, &format!("{}.pack", index.stem), PACK_LIMIT)?
                .ok_or(Failure::CorruptObject)?;
            verify_trailer(&bytes)?;
            let pack =
                pack::data::File::from_data(bytes, PathBuf::new(), HASH).map_err(pack_failure)?;
            if pack.checksum() != index.index.pack_checksum()
                || pack.num_objects() != index.index.num_objects()
            {
                return Err(Failure::CorruptObject);
            }
            let size = pack.pack_end();
            self.charge(size)?;
            self.loaded_pack = Some((
                position,
                pack.with_alloc_limit_bytes(Some(DELTA_ALLOCATION_LIMIT)),
            ));
        }
        let index = &self.indexes.as_ref().ok_or(Failure::ObjectNotFound)?[position].index;
        let (_, pack) = self.loaded_pack.as_ref().ok_or(Failure::ObjectNotFound)?;
        let entry = pack_entry(pack, offset)?;
        let work = check_chain(pack, index, entry.clone(), self.cancel)?;
        let header = pack
            .decode_header(entry.clone(), &mut zlib::Inflate::default(), &|base| {
                resolve_base(pack, index, base)
                    .map(|entry| entry.map(pack::data::decode::header::ResolvedBase::InPack))
            })
            .map_err(pack_failure)?;
        let size = usize::try_from(header.object_size).map_err(|_| Failure::ResourceLimit)?;
        if size > OBJECT_LIMIT {
            return Err(Failure::ResourceLimit);
        }
        self.charge(work + size)?;
        let (_, pack) = self.loaded_pack.as_ref().ok_or(Failure::ObjectNotFound)?;
        let index = &self.indexes.as_ref().ok_or(Failure::ObjectNotFound)?[position].index;
        let mut bytes = Vec::new();
        let result = pack
            .decode_entry(
                entry,
                &mut bytes,
                &mut zlib::Inflate::default(),
                &|base, _| {
                    resolve_base(pack, index, base)
                        .map(|entry| entry.map(pack::data::decode::entry::ResolvedBase::InPack))
                },
                &mut pack::cache::Never,
            )
            .map_err(pack_failure)?;
        if bytes.len() < size
            || result.object_size != header.object_size
            || result.kind != header.kind
        {
            return Err(Failure::CorruptObject);
        }
        bytes.truncate(size);
        Ok(Object {
            kind: result.kind,
            bytes,
        })
    }

    pub(crate) fn write_all(&self, objects: &[(ObjectId, Object)]) -> Result<(), Failure> {
        self.check_cancelled()?;
        let staging = Staging::new(&self.repo.objects)?;
        for (id, object) in objects {
            self.check_cancelled()?;
            staging.persist(*id, object)?;
        }
        Ok(())
    }
}

fn resolve_base(
    pack: &pack::data::File<Vec<u8>>,
    index: &pack::index::File<Vec<u8>>,
    base: &gix::hash::oid,
) -> gix::Result<Option<pack::data::Entry>> {
    index
        .lookup(base)
        .map(|found| {
            pack_entry(pack, index.pack_offset_at_index(found))
                .map_err(|_| gix::error::corruption("Invalid in-pack delta base").into())
        })
        .transpose()
}

fn pack_entry(pack: &pack::data::File<Vec<u8>>, offset: u64) -> Result<pack::data::Entry, Failure> {
    if offset < 12 || offset >= pack.pack_end() as u64 {
        return Err(Failure::CorruptObject);
    }
    let entry = pack.entry(offset).map_err(pack_failure)?;
    if entry.data_offset >= pack.pack_end() as u64 {
        return Err(Failure::CorruptObject);
    }
    Ok(entry)
}

fn check_chain(
    pack: &pack::data::File<Vec<u8>>,
    index: &pack::index::File<Vec<u8>>,
    mut entry: pack::data::Entry,
    cancel: Cancel,
) -> Result<usize, Failure> {
    use pack::data::entry::Header;
    let mut total = 0;
    let mut seen = [0; DELTA_LIMIT + 1];
    for depth in 0..=DELTA_LIMIT {
        if cancel.is_some_and(|check| check() != 0) {
            return Err(Failure::Cancelled);
        }
        if seen[..depth].contains(&entry.data_offset) {
            return Err(Failure::CorruptObject);
        }
        seen[depth] = entry.data_offset;
        let size = usize::try_from(entry.decompressed_size).map_err(|_| Failure::ResourceLimit)?;
        if size > OBJECT_LIMIT {
            return Err(Failure::ResourceLimit);
        }
        total += size;
        if total > DELTA_ALLOCATION_LIMIT {
            return Err(Failure::ResourceLimit);
        }
        let next = match entry.header {
            Header::OfsDelta { base_distance } => entry.checked_base_pack_offset(base_distance),
            Header::RefDelta { base_id } => index
                .lookup(base_id)
                .map(|found| index.pack_offset_at_index(found)),
            _ => return Ok(total),
        }
        .ok_or(Failure::CorruptObject)?;
        if depth == DELTA_LIMIT {
            return Err(Failure::ResourceLimit);
        }
        entry = pack_entry(pack, next)?;
    }
    Err(Failure::ResourceLimit)
}

fn pack_failure(error: gix::Error) -> Failure {
    if error.classify().any(|classification| {
        matches!(
            classification.class(),
            gix::error::Class::ResourceExhaustion(_)
        )
    }) {
        Failure::ResourceLimit
    } else {
        Failure::CorruptObject
    }
}

fn verify_trailer(bytes: &[u8]) -> Result<(), Failure> {
    let end = bytes.len().checked_sub(20).ok_or(Failure::CorruptObject)?;
    let (data, trailer) = bytes.split_at(end);
    let mut hash = gix::hash::hasher(HASH);
    hash.update(data);
    if hash.try_finalize().map_err(pack_failure)?.as_slice() != trailer {
        return Err(Failure::CorruptObject);
    }
    Ok(())
}

pub(crate) fn object_id(kind: Kind, bytes: &[u8]) -> Result<ObjectId, Failure> {
    objs::compute_hash(HASH, kind, bytes).map_err(pack_failure)
}

fn loose_header(input: &[u8]) -> Result<(Kind, usize, usize), Failure> {
    let mut header = [0; 32];
    let (_, _, written) = zlib::Inflate::default()
        .prefix(input, &mut header)
        .map_err(|_| Failure::CorruptObject)?;
    let prefix = &header[..written];
    let length = prefix
        .iter()
        .position(|byte| *byte == 0)
        .ok_or(Failure::CorruptObject)?
        + 1;
    if !prefix[..length].contains(&b' ') {
        return Err(Failure::CorruptObject);
    }
    let (kind, size, _) = objs::decode::loose_header(&prefix[..length]).map_err(pack_failure)?;
    if objs::encode::loose_header(kind, size).as_slice() != &prefix[..length] {
        return Err(Failure::CorruptObject);
    }
    if size > OBJECT_LIMIT as u64 {
        return Err(Failure::ResourceLimit);
    }
    Ok((kind, size as usize, length))
}

fn inflate_loose(
    input: &[u8],
    kind: Kind,
    size: usize,
    header_len: usize,
) -> Result<Object, Failure> {
    let mut raw = vec![0; header_len + size];
    let (status, consumed, written) = zlib::Inflate::default()
        .once(input, &mut raw)
        .map_err(|_| Failure::CorruptObject)?;
    if status != zlib::Status::StreamEnd || consumed != input.len() || written != raw.len() {
        return Err(Failure::CorruptObject);
    }
    raw.drain(..header_len);
    Ok(Object { kind, bytes: raw })
}

struct Staging<'a> {
    objects: &'a OwnedFd,
    name: String,
    fd: OwnedFd,
}

impl<'a> Staging<'a> {
    fn new(objects: &'a OwnedFd) -> Result<Self, Failure> {
        owned_directory(objects)?;
        for _ in 0..32 {
            let sequence = STAGING_SEQUENCE.fetch_add(1, Ordering::Relaxed);
            let name = format!("sgx-tmp-{}-{sequence}", std::process::id());
            match fs::mkdirat(objects, name.as_str(), Mode::RWXU) {
                Ok(()) => {
                    let fd = repository::directory(objects, &name)?.ok_or(Failure::Io)?;
                    let stage = Self { objects, name, fd };
                    owned_directory(&stage.fd)?;
                    return Ok(stage);
                }
                Err(Errno::EXIST) => continue,
                Err(error) => return Err(error.into()),
            }
        }
        Err(Failure::Io)
    }

    fn persist(&self, id: ObjectId, object: &Object) -> Result<(), Failure> {
        let hex = id.to_hex().to_string();
        let (prefix, name) = hex.split_at(2);
        let fanout = match repository::directory(self.objects, prefix)? {
            Some(dir) => dir,
            None => {
                match fs::mkdirat(self.objects, prefix, Mode::from_raw_mode(0o755)) {
                    Ok(()) | Err(Errno::EXIST) => (),
                    Err(error) => return Err(error.into()),
                }
                repository::directory(self.objects, prefix)?.ok_or(Failure::Io)?
            }
        };
        owned_directory(&fanout)?;
        let mode = Mode::from_raw_mode(0o444);
        let flags =
            OFlags::CREATE | OFlags::EXCL | OFlags::WRONLY | OFlags::NOFOLLOW | OFlags::CLOEXEC;
        let temp = File::from(fs::openat(&self.fd, "object", flags, mode)?);
        let mut compressed = zlib::stream::deflate::Write::new(temp, zlib::Compression::BEST_SPEED);
        compressed
            .write_all(&objs::encode::loose_header(
                object.kind,
                object.bytes.len() as u64,
            ))
            .map_err(repository::io_failure)?;
        compressed
            .write_all(&object.bytes)
            .map_err(repository::io_failure)?;
        compressed.flush().map_err(repository::io_failure)?;
        compressed
            .into_inner()
            .sync_all()
            .map_err(repository::io_failure)?;
        match fs::renameat_with(&self.fd, "object", &fanout, name, RenameFlags::NOREPLACE) {
            Ok(()) => Ok(()),
            Err(Errno::EXIST) => {
                fs::unlinkat(&self.fd, "object", AtFlags::empty())?;
                let existing =
                    repository::read_file(&fanout, name, LOOSE_LIMIT)?.ok_or(Failure::Io)?;
                let (kind, size, header) = loose_header(&existing)?;
                if kind != object.kind
                    || size != object.bytes.len()
                    || inflate_loose(&existing, kind, size, header)?.bytes != object.bytes
                {
                    return Err(Failure::CorruptObject);
                }
                Ok(())
            }
            Err(error) => Err(error.into()),
        }
    }
}

impl Drop for Staging<'_> {
    fn drop(&mut self) {
        let _ = fs::unlinkat(&self.fd, "object", AtFlags::empty());
        let _ = fs::unlinkat(self.objects, self.name.as_str(), AtFlags::REMOVEDIR);
    }
}

fn owned_directory(fd: &OwnedFd) -> Result<(), Failure> {
    let stat = fs::fstat(fd)?;
    if stat.st_uid != rustix::process::geteuid().as_raw() || stat.st_mode & 0o022 != 0 {
        return Err(Failure::AccessDenied);
    }
    Ok(())
}
