// SPDX-License-Identifier: Apache-2.0
use std::fs;

use gix::{
    hash::{Kind, ObjectId},
    lock::acquire::Fail,
    refs::{
        FullName, Target,
        file::Store,
        transaction::{PreviousValue, RefEdit},
    },
};

#[test]
fn must_not_exist_accepts_an_identical_target_and_reports_the_previous_value() {
    let repo = tempfile::tempdir().unwrap();
    fs::create_dir_all(repo.path().join("refs/heads")).unwrap();
    fs::create_dir(repo.path().join("objects")).unwrap();
    fs::write(repo.path().join("HEAD"), b"ref: refs/heads/main\n").unwrap();
    fs::write(
        repo.path().join("config"),
        b"[core]\nrepositoryformatversion = 0\nbare = true\n",
    )
    .unwrap();
    let reference = repo.path().join("refs/heads/main");
    let oid = ObjectId::from_hex(&[b'1'; 40]).unwrap();
    let original = format!("{oid}\n");
    fs::write(&reference, &original).unwrap();

    let store = Store::at(repo.path().to_owned(), Kind::Sha1);
    let edit = |target| {
        RefEdit::update(
            FullName::try_from("refs/heads/main").unwrap(),
            Target::Object(target),
            PreviousValue::MustNotExist,
            "",
        )
    };
    let duplicate = store
        .transaction()
        .prepare([edit(oid)], Fail::Immediately, Fail::Immediately)
        .unwrap()
        .commit(None)
        .unwrap();
    assert_eq!(
        duplicate[0].change.previous_value(),
        Some(Target::Object(oid).to_ref())
    );

    let different = ObjectId::from_hex(&[b'2'; 40]).unwrap();
    assert!(
        store
            .transaction()
            .prepare([edit(different)], Fail::Immediately, Fail::Immediately)
            .is_err()
    );
    assert_eq!(fs::read_to_string(reference).unwrap(), original);
    assert!(!repo.path().join("logs").exists());
}
