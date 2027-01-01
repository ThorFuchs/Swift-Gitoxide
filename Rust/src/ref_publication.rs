// SPDX-License-Identifier: Apache-2.0
use std::{
    ffi::OsStr,
    fs::File,
    io::Write,
    os::fd::OwnedFd,
    sync::atomic::{AtomicBool, Ordering},
};

use gix::{
    hash::ObjectId,
    refs::{FullName, Target, packed, transaction::PreviousValue},
};
use rustix::{
    fs::{self, AtFlags, FileType, Mode, OFlags, RenameFlags},
    io::Errno,
};

use crate::{
    object_ops::parse_commit,
    object_store::{Cancel, HASH, Store, check_cancelled},
    repository::{self, BareRepository, Failure},
};

const HEADS_PREFIX: &str = "refs/heads/";
const MAX_COMPONENTS: usize = 16;
const MAX_COMPONENT_BYTES: usize = 200;
const LOOSE_LIMIT: usize = 1024;
const PACKED_LIMIT: usize = 1024 * 1024;

pub(crate) struct BranchName<'a> {
    full: &'a str,
    parents: Vec<&'a str>,
    leaf: &'a str,
}

impl<'a> BranchName<'a> {
    pub(crate) fn parse(bytes: &'a [u8]) -> Result<Self, Failure> {
        let full = std::str::from_utf8(bytes).map_err(|_| Failure::InvalidReferenceName)?;
        let path = full
            .strip_prefix(HEADS_PREFIX)
            .ok_or(Failure::InvalidReferenceName)?;
        let mut parents: Vec<_> = path.split('/').collect();
        if parents.len() > MAX_COMPONENTS
            || parents.iter().any(|part| {
                part.is_empty()
                    || part.len() > MAX_COMPONENT_BYTES
                    || part.eq_ignore_ascii_case(".git")
                    || !part.bytes().all(|byte| {
                        byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.')
                    })
            })
        {
            return Err(Failure::InvalidReferenceName);
        }
        FullName::try_from(full).map_err(|_| Failure::InvalidReferenceName)?;
        let leaf = parents.pop().ok_or(Failure::InvalidReferenceName)?;
        Ok(Self {
            full,
            parents,
            leaf,
        })
    }
}

#[derive(Debug, PartialEq, Eq)]
pub(crate) enum Observed {
    Applied(Option<ObjectId>),
    AlreadyExists(ObjectId),
    Stale(ObjectId),
}

pub(crate) struct Update<'a> {
    pub(crate) name: BranchName<'a>,
    pub(crate) expected: PreviousValue,
    pub(crate) target: ObjectId,
}

pub(crate) fn read(
    repo: &BareRepository,
    name: &BranchName<'_>,
) -> Result<Option<ObjectId>, Failure> {
    if let Some(directory) = branch_directory(repo, name, false, false)?
        && let Some(id) = read_loose(&directory, name, false)?
    {
        return Ok(Some(id));
    }
    read_packed(repo, name, false)
}

pub(crate) fn publish(
    repo: &BareRepository,
    update: Update<'_>,
    cancel: Cancel,
    attempted: &AtomicBool,
) -> Result<Observed, Failure> {
    publish_with_sync(repo, update, cancel, attempted, |dir| fs::fsync(dir))
}

fn publish_with_sync(
    repo: &BareRepository,
    update: Update<'_>,
    cancel: Cancel,
    attempted: &AtomicBool,
    sync_parent: impl FnOnce(&OwnedFd) -> Result<(), Errno>,
) -> Result<Observed, Failure> {
    let Update {
        name,
        expected,
        target,
    } = update;
    check_cancelled(cancel)?;
    if target.is_null()
        || matches!(&expected, PreviousValue::MustExistAndMatch(Target::Object(base)) if base.is_null())
    {
        return Err(Failure::InvalidCandidate);
    }
    repository::require_owned_directory(&repo.root)?;
    repository::require_owned_directory(&repo.refs)?;
    // Exclude a concurrent packed-refs replacement during fallback. Both Git
    // locks are acquired without waiting, including when a Git writer uses
    // the opposite lock order.
    let packed_lock = Lock::acquire(&repo.root, "packed-refs.lock".into())?;
    let packed = read_packed(repo, &name, true)?;
    let create = matches!(expected, PreviousValue::MustNotExist);
    let directory = branch_directory(repo, &name, create || packed.is_some(), true)?
        .ok_or(Failure::ReferenceNotFound)?;
    let mut lock = Lock::acquire(&directory, format!("{}.lock", name.leaf))?;
    check_cancelled(cancel)?;
    let prior = read_loose(&directory, &name, true)?.or(packed);

    // Interpret Gitoxide's expectation on our descriptor-anchored observation.
    // Unlike gix-ref's idempotent MustNotExist case, any previous ID is a duplicate.
    match (expected, prior) {
        (PreviousValue::MustNotExist, Some(previous)) => {
            return Ok(Observed::AlreadyExists(previous));
        }
        (PreviousValue::MustNotExist, None) => (),
        (PreviousValue::MustExistAndMatch(Target::Object(base)), Some(previous))
            if base != previous =>
        {
            return Ok(Observed::Stale(previous));
        }
        (PreviousValue::MustExistAndMatch(Target::Object(_)), Some(_)) => (),
        (PreviousValue::MustExistAndMatch(Target::Object(_)), None) => {
            return Err(Failure::ReferenceNotFound);
        }
        _ => return Err(Failure::InvalidCandidate),
    }

    let candidate = Store::new(repo, cancel).read(target)?;
    parse_commit(&candidate)?;
    if prior == Some(target) {
        return Ok(Observed::Applied(prior));
    }
    writeln!(lock.file, "{target}").map_err(repository::io_failure)?;
    lock.file.sync_all().map_err(repository::io_failure)?;
    lock.verify_name()?;
    packed_lock.verify_name()?;
    check_cancelled(cancel)?;

    // Crossing this point can make the new value visible. A late I/O error,
    // panic or missing response cannot certify that the update did not happen.
    attempted.store(true, Ordering::Relaxed);
    let rename = if create {
        fs::renameat_with(
            &directory,
            lock.name.as_str(),
            &directory,
            name.leaf,
            RenameFlags::NOREPLACE,
        )
    } else {
        fs::renameat(&directory, lock.name.as_str(), &directory, name.leaf)
    };
    rename.map_err(|_| Failure::ReferenceOutcomeUnknown)?;
    lock.armed = false;
    sync_parent(&directory).map_err(|_| Failure::ReferenceOutcomeUnknown)?;
    Ok(Observed::Applied(prior))
}

fn branch_directory(
    repo: &BareRepository,
    name: &BranchName<'_>,
    create: bool,
    writing: bool,
) -> Result<Option<OwnedFd>, Failure> {
    let mut current = None;
    for component in std::iter::once("heads").chain(name.parents.iter().copied()) {
        let parent = current.as_ref().unwrap_or(&repo.refs);
        let next = match repository::directory(parent, component) {
            Err(Failure::NotBare) if writing => return Err(Failure::ReferenceConflict),
            Err(Failure::NotBare) => return Ok(None),
            found => found?,
        };
        let directory = if let Some(directory) = next {
            directory
        } else if create {
            match fs::mkdirat(parent, component, Mode::from_raw_mode(0o755)) {
                Ok(()) => fs::fsync(parent)?,
                Err(Errno::EXIST) => (),
                Err(error) => return Err(error.into()),
            }
            repository::directory(parent, component)?.ok_or(Failure::Io)?
        } else {
            return Ok(None);
        };
        if writing {
            repository::require_owned_directory(&directory)?;
        }
        current = Some(directory);
    }
    Ok(current)
}

fn read_loose(
    dir: &OwnedFd,
    name: &BranchName<'_>,
    writing: bool,
) -> Result<Option<ObjectId>, Failure> {
    if repository::entry(dir, OsStr::new(name.leaf))?
        .is_some_and(|stat| FileType::from_raw_mode(stat.st_mode) == FileType::Directory)
    {
        return if writing {
            Err(Failure::ReferenceConflict)
        } else {
            Ok(None)
        };
    }
    let Some(bytes) = repository::read_file(dir, name.leaf, LOOSE_LIMIT)? else {
        return Ok(None);
    };
    match repository::loose_target(name.full, &bytes)? {
        Target::Object(id) => Ok(Some(id)),
        Target::Symbolic(_) => Err(Failure::SymbolicReference),
    }
}

fn read_packed(
    repo: &BareRepository,
    name: &BranchName<'_>,
    writing: bool,
) -> Result<Option<ObjectId>, Failure> {
    let Some(bytes) = repository::read_file(&repo.root, "packed-refs", PACKED_LIMIT)? else {
        return Ok(None);
    };
    let mut target = None;
    let full = name.full.as_bytes();
    for entry in packed::Iter::new(&bytes, HASH).map_err(|_| Failure::MalformedReference)? {
        let entry = entry.map_err(|_| Failure::MalformedReference)?;
        let other: &[u8] = entry.name.as_bstr().as_ref();
        if other == full {
            let id = entry.target();
            if id.is_null() || target.replace(id).is_some() {
                return Err(Failure::MalformedReference);
            }
        } else if writing && (is_descendant(full, other) || is_descendant(other, full)) {
            return Err(Failure::ReferenceConflict);
        }
    }
    Ok(target)
}

fn is_descendant(child: &[u8], parent: &[u8]) -> bool {
    child
        .strip_prefix(parent)
        .is_some_and(|suffix| suffix.starts_with(b"/"))
}

struct Lock<'a> {
    parent: &'a OwnedFd,
    name: String,
    file: File,
    armed: bool,
}

impl<'a> Lock<'a> {
    fn acquire(parent: &'a OwnedFd, name: String) -> Result<Self, Failure> {
        let flags =
            OFlags::CREATE | OFlags::EXCL | OFlags::WRONLY | OFlags::NOFOLLOW | OFlags::CLOEXEC;
        let file = match fs::openat(parent, name.as_str(), flags, Mode::from_raw_mode(0o644)) {
            Ok(fd) => File::from(fd),
            Err(Errno::EXIST) => return Err(Failure::ReferenceBusy),
            Err(error) => return Err(error.into()),
        };
        Ok(Self {
            parent,
            name,
            file,
            armed: true,
        })
    }

    fn verify_name(&self) -> Result<(), Failure> {
        let fd = fs::fstat(&self.file)?;
        let path = fs::statat(self.parent, self.name.as_str(), AtFlags::SYMLINK_NOFOLLOW)?;
        if (fd.st_dev, fd.st_ino) != (path.st_dev, path.st_ino) || path.st_nlink != 1 {
            return Err(Failure::PathRedirection);
        }
        Ok(())
    }
}

impl Drop for Lock<'_> {
    fn drop(&mut self) {
        if self.armed && self.verify_name().is_ok() {
            let _ = fs::unlinkat(self.parent, self.name.as_str(), AtFlags::empty());
        }
    }
}

#[cfg(test)]
mod tests {
    use std::{
        process::{Command, exit},
        sync::atomic::AtomicU8,
    };

    use gix::objs::Kind;

    use crate::object_store::{Object, object_id};

    use super::*;

    const TEST: &str =
        "ref_publication::tests::distinguishes_cancelled_io_and_process_interruption";
    const CLEAN: &str = "SGX_PUBLICATION_TEST_CLEAN";
    const CRASH_PATH: &str = "SGX_PUBLICATION_TEST_CRASH_PATH";
    const CRASH_TARGET: &str = "SGX_PUBLICATION_TEST_CRASH_TARGET";

    fn child() -> Command {
        let mut command = Command::new(std::env::current_exe().unwrap());
        command.args(["--exact", TEST]).env_clear();
        command
    }

    fn create(name: &str, target: ObjectId) -> Update<'_> {
        Update {
            name: BranchName::parse(name.as_bytes()).unwrap(),
            expected: PreviousValue::MustNotExist,
            target,
        }
    }

    #[test]
    fn distinguishes_cancelled_io_and_process_interruption() {
        if let Ok(path) = std::env::var(CRASH_PATH) {
            let repo = repository::open(path.as_bytes()).unwrap();
            let target =
                ObjectId::from_hex(std::env::var(CRASH_TARGET).unwrap().as_bytes()).unwrap();
            let attempted = AtomicBool::new(false);
            publish_with_sync(
                &repo,
                create("refs/heads/interrupted", target),
                None,
                &attempted,
                |_| exit(83),
            )
            .unwrap();
            panic!("interruption was not reached");
        }
        if std::env::var_os(CLEAN).is_none() {
            let run = child().env(CLEAN, "1").output().unwrap();
            assert!(
                run.status.success(),
                "{}\n{}",
                String::from_utf8_lossy(&run.stdout),
                String::from_utf8_lossy(&run.stderr)
            );
            return;
        }

        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().canonicalize().unwrap();
        std::fs::create_dir(root.join("objects")).unwrap();
        std::fs::create_dir_all(root.join("refs/heads")).unwrap();
        std::fs::write(root.join("HEAD"), b"ref: refs/heads/main\n").unwrap();
        std::fs::write(
            root.join("config"),
            b"[core]\nbare = true\nrepositoryformatversion = 0\n",
        )
        .unwrap();
        let path = root.to_str().unwrap();
        let repo = repository::open(path.as_bytes()).unwrap();
        let tree = object_id(Kind::Tree, &[]).unwrap();
        let bytes = format!("tree {tree}\nauthor Fixture <fixture@example.invalid> 1700000000 +0000\n\
                             committer Fixture <fixture@example.invalid> 1700000000 +0000\n\nCandidate\n").into_bytes();
        let target = object_id(Kind::Commit, &bytes).unwrap();
        Store::new(&repo, None)
            .write_all(&[
                (
                    tree,
                    Object {
                        kind: Kind::Tree,
                        bytes: Vec::new(),
                    },
                ),
                (
                    target,
                    Object {
                        kind: Kind::Commit,
                        bytes,
                    },
                ),
            ])
            .unwrap();

        static CHECKS: AtomicU8 = AtomicU8::new(0);
        extern "C" fn cancel_under_lock() -> u8 {
            u8::from(CHECKS.fetch_add(1, Ordering::Relaxed) != 0)
        }
        let attempted = AtomicBool::new(false);
        let cancelled = publish(
            &repo,
            create("refs/heads/main", target),
            Some(cancel_under_lock),
            &attempted,
        );
        assert!(matches!(cancelled, Err(Failure::Cancelled)));
        assert!(!attempted.load(Ordering::Relaxed));
        assert!(!root.join("packed-refs.lock").exists());
        assert!(!root.join("refs/heads/main.lock").exists());
        assert!(!root.join("refs/heads/main").exists());

        let late = publish_with_sync(
            &repo,
            create("refs/heads/main", target),
            None,
            &attempted,
            |_| Err(Errno::IO),
        );
        assert!(matches!(late, Err(Failure::ReferenceOutcomeUnknown)));
        assert!(attempted.load(Ordering::Relaxed));
        assert_eq!(
            repository::main_tip(path.as_bytes()).unwrap().as_slice(),
            target.as_slice()
        );
        assert!(!root.join("packed-refs.lock").exists());

        let run = child()
            .env(CRASH_PATH, path)
            .env(CRASH_TARGET, target.to_hex().to_string())
            .output()
            .unwrap();
        assert_eq!(
            run.status.code(),
            Some(83),
            "{}\n{}",
            String::from_utf8_lossy(&run.stdout),
            String::from_utf8_lossy(&run.stderr)
        );
        assert_eq!(
            read(
                &repo,
                &BranchName::parse(b"refs/heads/interrupted").unwrap()
            )
            .unwrap(),
            Some(target)
        );
        // Abrupt process exit before acknowledgement or directory sync can leave
        // a real Git lock. A new mutation must fail closed instead of stealing it.
        assert!(root.join("packed-refs.lock").is_file());
        assert!(matches!(
            publish(
                &repo,
                create("refs/heads/another", target),
                None,
                &AtomicBool::new(false)
            ),
            Err(Failure::ReferenceBusy)
        ));
        assert!(!root.join("refs/heads/another").exists());
    }
}
