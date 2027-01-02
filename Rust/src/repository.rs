// SPDX-License-Identifier: Apache-2.0
use std::{ffi::OsStr, fs::File, io::Read, os::fd::OwnedFd};

use gix::{
    hash::{Kind, ObjectId},
    refs::{FullName, Target, file::loose, packed},
};
use rustix::{
    fs::{AtFlags, CWD, FileType, Mode, OFlags, Stat, fstat, openat, statat},
    io::Errno,
};

const MAIN: &str = "refs/heads/main";
const HASH: Kind = Kind::Sha1;
const CONFIG_LIMIT: usize = 64 * 1024;
const LOOSE_REF_LIMIT: usize = 1024;
const PACKED_REFS_LIMIT: usize = 1024 * 1024;
const PATH_COMPONENT_LIMIT: usize = 128;

#[repr(i32)]
#[derive(Debug)]
pub(crate) enum Failure {
    InvalidPath = 1,
    RepositoryNotFound = 3,
    NotBare = 4,
    PathRedirection = 5,
    AccessDenied = 6,
    UnsafeConfig = 7,
    UnsupportedObjectFormat = 8,
    ReferenceNotFound = 9,
    SymbolicReference = 10,
    MalformedReference = 11,
    ResourceLimit = 12,
    EnvironmentOverride = 13,
    Io = 14,
    UnsupportedRepositoryFormat = 15,
    InvalidTreePath = 16,
    ObjectNotFound = 17,
    CorruptObject = 18,
    PathNotFound = 19,
    UnexpectedObjectType = 20,
    UnsupportedTreeMode = 21,
    InvalidCandidate = 22,
    InvalidTreePage = 23,
    Cancelled = 24,
    InvalidReferenceName = 25,
    ReferenceBusy = 26,
    ReferenceConflict = 27,
    ReferenceOutcomeUnknown = 28,
}

impl From<Errno> for Failure {
    fn from(error: Errno) -> Self {
        match error {
            Errno::ACCESS | Errno::PERM => Self::AccessDenied,
            Errno::LOOP => Self::PathRedirection,
            Errno::NAMETOOLONG => Self::ResourceLimit,
            _ => Self::Io,
        }
    }
}

pub(crate) fn main_tip(path: &[u8]) -> Result<[u8; 20], Failure> {
    let BareRepository { root, refs, .. } = open(path)?;
    let packed = regular_entry(&root, "packed-refs")?;
    if let Some(heads) = directory(&refs, "heads")?
        && let Some(data) = read_file(&heads, "main", LOOSE_REF_LIMIT)?
    {
        return match loose_target(MAIN, &data)? {
            Target::Object(id) => sha1_bytes(id),
            Target::Symbolic(_) => Err(Failure::SymbolicReference),
        };
    }

    read_regular(&root, "packed-refs", packed, PACKED_REFS_LIMIT)?
        .as_deref()
        .ok_or(Failure::ReferenceNotFound)
        .and_then(packed_main)
}

pub(crate) struct BareRepository {
    pub(crate) root: OwnedFd,
    pub(crate) refs: OwnedFd,
    pub(crate) objects: OwnedFd,
    pub(crate) pack: Option<OwnedFd>,
}

pub(crate) fn open(path: &[u8]) -> Result<BareRepository, Failure> {
    let path = std::str::from_utf8(path).map_err(|_| Failure::InvalidPath)?;
    let path = path.strip_prefix('/').ok_or(Failure::InvalidPath)?;
    let components = path.split('/');
    if components.clone().count() > PATH_COMPONENT_LIMIT {
        return Err(Failure::ResourceLimit);
    }
    if components
        .clone()
        .any(|part| matches!(part, "" | "." | "..") || part.as_bytes().contains(&0))
    {
        return Err(Failure::InvalidPath);
    }
    reject_environment_overrides()?;

    // Keep path resolution descriptor-relative. Gitoxide gets bounded bytes
    // from these descriptors, so it cannot reopen an attacker-replaced path.
    let mut root = openat(CWD, "/", ancestor_flags(), Mode::empty())?;
    let mut components = components.peekable();
    while let Some(component) = components.next() {
        let flags = if components.peek().is_some() {
            ancestor_flags()
        } else {
            directory_flags()
        };
        root = open_directory(&root, OsStr::new(component), flags)?
            .ok_or(Failure::RepositoryNotFound)?;
    }
    for marker in [
        ".git",
        "commondir",
        "gitdir",
        "config.worktree",
        "worktrees",
    ] {
        reject_entry(&root, marker)?;
    }
    let config = read_file(&root, "config", CONFIG_LIMIT)?.ok_or(Failure::NotBare)?;
    validate_config(&config)?;
    let objects = directory(&root, "objects")?.ok_or(Failure::NotBare)?;
    if let Some(info) = directory(&objects, "info")? {
        reject_entry(&info, "alternates")?;
        reject_entry(&info, "http-alternates")?;
    }
    let pack = directory(&objects, "pack")?;

    let head = read_file(&root, "HEAD", LOOSE_REF_LIMIT)?.ok_or(Failure::NotBare)?;
    loose_target("HEAD", &head)?;
    let refs = directory(&root, "refs")?.ok_or(Failure::NotBare)?;
    Ok(BareRepository {
        root,
        refs,
        objects,
        pack,
    })
}

fn reject_environment_overrides() -> Result<(), Failure> {
    let overrides = [
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_NAMESPACE",
        "GIT_REPLACE_REF_BASE",
        "GIT_INDEX_FILE",
        "GIT_CONFIG",
        "GIT_CONFIG_SYSTEM",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_PARAMETERS",
        "GIT_QUARANTINE_PATH",
    ];
    if overrides
        .iter()
        .any(|name| std::env::var_os(name).is_some())
    {
        return Err(Failure::EnvironmentOverride);
    }
    Ok(())
}

fn validate_config(bytes: &[u8]) -> Result<(), Failure> {
    if bytes.contains(&0) {
        return Err(Failure::UnsafeConfig);
    }
    let config = gix::config::File::from_bytes_no_includes(
        bytes,
        gix::config::file::Metadata::api(),
        Default::default(),
    )
    .map_err(|_| Failure::UnsafeConfig)?;
    for section in config.sections() {
        let header = section.header();
        let name = header.name();
        if name.eq_ignore_ascii_case(b"include") || name.eq_ignore_ascii_case(b"includeif") {
            return Err(Failure::UnsafeConfig);
        }
        if name.eq_ignore_ascii_case(b"core")
            && section
                .value_names()
                .any(|key| key.eq_ignore_ascii_case("worktree"))
        {
            return Err(Failure::UnsafeConfig);
        }
        if name.eq_ignore_ascii_case(b"extensions") {
            for value in section.values("objectFormat") {
                if !value.eq_ignore_ascii_case(b"sha1") {
                    return Err(Failure::UnsupportedObjectFormat);
                }
            }
            for value in section.values("refStorage") {
                if !value.eq_ignore_ascii_case(b"files") {
                    return Err(Failure::UnsupportedRepositoryFormat);
                }
            }
            if header.subsection_name().is_some()
                || section.value_names().any(|key| {
                    !key.eq_ignore_ascii_case("objectformat")
                        && !key.eq_ignore_ascii_case("refstorage")
                })
            {
                return Err(Failure::UnsupportedRepositoryFormat);
            }
        }
    }
    if config
        .boolean("core.bare")
        .map_err(|_| Failure::UnsafeConfig)?
        != Some(true)
    {
        return Err(Failure::NotBare);
    }
    match config
        .integer("core.repositoryFormatVersion")
        .map_err(|_| Failure::UnsafeConfig)?
    {
        Some(0 | 1) => Ok(()),
        _ => Err(Failure::UnsupportedRepositoryFormat),
    }
}

pub(crate) fn loose_target(name: &str, data: &[u8]) -> Result<Target, Failure> {
    let line = data
        .strip_suffix(b"\r\n")
        .or_else(|| data.strip_suffix(b"\n"))
        .unwrap_or(data);
    // Gitoxide accepts a valid prefix in some cases. Require exactly one record.
    let exact = match line.strip_prefix(b"ref: ") {
        Some(target) => !target.is_empty() && !target.iter().any(u8::is_ascii_control),
        None => line.len() == 40,
    };
    if !exact {
        return Err(Failure::MalformedReference);
    }
    let name = FullName::try_from(name).map_err(|_| Failure::MalformedReference)?;
    let target = loose::Reference::try_from_path(name, line, HASH)
        .map_err(|_| Failure::MalformedReference)?
        .target;
    if matches!(&target, Target::Object(id) if id.is_null()) {
        return Err(Failure::MalformedReference);
    }
    Ok(target)
}

fn packed_main(data: &[u8]) -> Result<[u8; 20], Failure> {
    let mut main = None;
    for entry in packed::Iter::new(data, HASH).map_err(|_| Failure::MalformedReference)? {
        let entry = entry.map_err(|_| Failure::MalformedReference)?;
        if entry.name.as_bstr() == MAIN && main.replace(entry.target()).is_some() {
            return Err(Failure::MalformedReference);
        }
    }
    sha1_bytes(main.ok_or(Failure::ReferenceNotFound)?)
}

fn sha1_bytes(id: ObjectId) -> Result<[u8; 20], Failure> {
    if id.is_null() {
        return Err(Failure::MalformedReference);
    }
    id.as_slice()
        .try_into()
        .map_err(|_| Failure::UnsupportedObjectFormat)
}

pub(crate) fn entry(dir: &OwnedFd, name: &OsStr) -> Result<Option<Stat>, Failure> {
    match statat(dir, name, AtFlags::SYMLINK_NOFOLLOW) {
        Ok(stat) => Ok(Some(stat)),
        Err(Errno::NOENT) => Ok(None),
        Err(error) => Err(error.into()),
    }
}

fn reject_entry(dir: &OwnedFd, name: &str) -> Result<(), Failure> {
    if entry(dir, OsStr::new(name))?.is_some() {
        return Err(Failure::PathRedirection);
    }
    Ok(())
}

pub(crate) fn directory(
    dir: &OwnedFd,
    name: impl AsRef<OsStr>,
) -> Result<Option<OwnedFd>, Failure> {
    open_directory(dir, name.as_ref(), directory_flags())
}

fn open_directory(dir: &OwnedFd, name: &OsStr, flags: OFlags) -> Result<Option<OwnedFd>, Failure> {
    let Some(stat) = entry(dir, name)? else {
        return Ok(None);
    };
    match FileType::from_raw_mode(stat.st_mode) {
        FileType::Directory => {
            let fd = openat(dir, name, flags, Mode::empty())?;
            require_same_entry(&stat, &fstat(&fd)?)?;
            Ok(Some(fd))
        }
        FileType::Symlink => Err(Failure::PathRedirection),
        _ => Err(Failure::NotBare),
    }
}

fn directory_flags() -> OFlags {
    OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC
}

#[cfg(target_os = "macos")]
fn ancestor_flags() -> OFlags {
    // Darwin checks search permission without requesting directory contents.
    OFlags::from_bits_retain(libc::O_SEARCH as u32) | OFlags::NOFOLLOW | OFlags::CLOEXEC
}

#[cfg(not(target_os = "macos"))]
fn ancestor_flags() -> OFlags {
    directory_flags()
}

fn regular_entry(dir: &OwnedFd, name: &str) -> Result<Option<Stat>, Failure> {
    let Some(stat) = entry(dir, OsStr::new(name))? else {
        return Ok(None);
    };
    require_regular(&stat)?;
    Ok(Some(stat))
}

fn require_regular(stat: &Stat) -> Result<(), Failure> {
    if FileType::from_raw_mode(stat.st_mode) != FileType::RegularFile || stat.st_nlink != 1 {
        return Err(Failure::PathRedirection);
    }
    Ok(())
}

fn require_same_entry(expected: &Stat, opened: &Stat) -> Result<(), Failure> {
    if (expected.st_dev, expected.st_ino) != (opened.st_dev, opened.st_ino) {
        return Err(Failure::Io);
    }
    Ok(())
}

pub(crate) fn read_file(
    dir: &OwnedFd,
    name: &str,
    limit: usize,
) -> Result<Option<Vec<u8>>, Failure> {
    read_regular(dir, name, regular_entry(dir, name)?, limit)
}

fn read_regular(
    dir: &OwnedFd,
    name: &str,
    expected: Option<Stat>,
    limit: usize,
) -> Result<Option<Vec<u8>>, Failure> {
    let Some(expected) = expected else {
        return Ok(None);
    };
    let flags = OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC;
    let fd = openat(dir, name, flags, Mode::empty())?;
    let stat = fstat(&fd)?;
    require_regular(&stat)?;
    require_same_entry(&expected, &stat)?;
    let size = usize::try_from(stat.st_size).map_err(|_| Failure::ResourceLimit)?;
    if size > limit {
        return Err(Failure::ResourceLimit);
    }
    let mut bytes = Vec::with_capacity(size);
    File::from(fd)
        .take((limit + 1) as u64)
        .read_to_end(&mut bytes)
        .map_err(io_failure)?;
    if bytes.len() > limit {
        return Err(Failure::ResourceLimit);
    }
    Ok(Some(bytes))
}

pub(crate) fn io_failure(error: std::io::Error) -> Failure {
    error
        .raw_os_error()
        .map_or(Failure::Io, |code| Errno::from_raw_os_error(code).into())
}

pub(crate) fn require_owned_directory(fd: &OwnedFd) -> Result<(), Failure> {
    let stat = fstat(fd)?;
    if stat.st_uid != rustix::process::geteuid().as_raw() || stat.st_mode & 0o022 != 0 {
        return Err(Failure::AccessDenied);
    }
    Ok(())
}
