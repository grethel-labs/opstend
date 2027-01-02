//! Every row of the table in `contracts.md` 5, with the cases in which risk or proof differ.

use std::collections::BTreeSet;

use super::Permission::{self, Entry, EntryAndOnce, Free, NotOnNode, Once, OnceOrClose};
use super::Risk::{self, Light, Noticeable, Serious};
use super::{Allowed, Effect};
use crate::ledger::EntryType;
use crate::wire::tests::{comes_back, refuses};

const ROWS: &[(&str, &str, Risk, Permission)] = &[
    (
        "reads",
        r##""target":{"kind":"Application","uid":@},"what":"logs""##,
        Light,
        Free(Allowed::Read),
    ),
    (
        "renames",
        r##""target":{"kind":"Application","uid":@}"##,
        Light,
        NotOnNode,
    ),
    (
        "starts",
        r##""instance":@,"role":{"kind":"live"},"epoch":{"history":{"counter":1},"number":1}"##,
        Light,
        Free(Allowed::Run),
    ),
    (
        "interrupts",
        r##""target":{"kind":"Application","uid":@},"duration_s":5,"people":true"##,
        Light,
        Free(Allowed::Run),
    ),
    (
        "interrupts",
        r##""target":{"kind":"Node","uid":@},"duration_s":5,"people":true"##,
        Noticeable,
        Free(Allowed::Run),
    ),
    (
        "tightens",
        r##""subject":{"kind":"Application","uid":@},"side":"network_in""##,
        Light,
        Free(Allowed::Tighten),
    ),
    (
        "halts",
        r##""level":"changes","scope":{"kind":"Application","uid":@}"##,
        Light,
        Free(Allowed::Tighten),
    ),
    ("halts", r##""level":"everything""##, Serious, Once),
    ("releases_halt", r##""halt":@"##, Noticeable, NotOnNode),
    (
        "installs",
        r##""package":"a/b","version":"1","digest":#,"publisher":"a""##,
        Noticeable,
        Free(Allowed::Install),
    ),
    (
        "installs",
        r##""package":"a/b","digest":#"##,
        Noticeable,
        Entry(EntryType::Package),
    ),
    (
        "sets_value",
        r##""target":{"kind":"Application","uid":@},"field":"name""##,
        Noticeable,
        Free(Allowed::Configure),
    ),
    (
        "runs_action",
        r##""target":{"kind":"Application","uid":@},"action":"a","writes":true"##,
        Noticeable,
        Free(Allowed::Configure),
    ),
    (
        "runs_action",
        r##""target":{"kind":"Application","uid":@},"action":"a","writes":false"##,
        Light,
        Free(Allowed::Configure),
    ),
    (
        "uses_place",
        r##""target":{"kind":"Application","uid":@},"node":@,"deputy":true"##,
        Noticeable,
        Free(Allowed::Run),
    ),
    (
        "uses_place",
        r##""target":{"kind":"Application","uid":@},"node":@,"deputy":false"##,
        Serious,
        Entry(EntryType::Node),
    ),
    (
        "opens",
        r##""subject":{"kind":"Application","uid":@},"side":"network_out","target":"a.example","direction":"out","size":"small""##,
        Noticeable,
        Free(Allowed::OpenSmall),
    ),
    (
        "opens",
        r##""subject":{"kind":"Application","uid":@},"side":"network_in","target":"internet","direction":"in","size":"large""##,
        Serious,
        Entry(EntryType::Opening),
    ),
    (
        "lowers_distance",
        r##""subject":{"kind":"Application","uid":@},"distance":1,"until":"2030-01-02T03:04:05Z""##,
        Serious,
        Entry(EntryType::Opening),
    ),
    (
        "replaces_data",
        r##""volume":@,"old_kept_until":"2030-01-02T03:04:05Z""##,
        Noticeable,
        Free(Allowed::KeepData),
    ),
    (
        "deletes",
        r##""target":{"kind":"Volume","uid":@},"final":true"##,
        Serious,
        OnceOrClose,
    ),
    (
        "deletes",
        r##""target":{"kind":"Volume","uid":@},"final":false"##,
        Noticeable,
        Free(Allowed::KeepData),
    ),
    (
        "cleans_up",
        r##""target":{"kind":"Application","uid":@}"##,
        Light,
        Free(Allowed::KeepData),
    ),
    (
        "shortens_keeping",
        r##""target":{"kind":"Application","uid":@},"from_s":2,"to_s":1"##,
        Serious,
        Once,
    ),
    (
        "gives_volume",
        r##""volume":@,"to_owner":{"kind":"Application","uid":@}"##,
        Serious,
        Once,
    ),
    ("prepares_disk", r##""disk":@"##, Serious, Once),
    (
        "admits_node",
        r##""node":@,"role":"member","deputies":[]"##,
        Serious,
        Entry(EntryType::Node),
    ),
    (
        "removes_node",
        r##""node":@,"dead":true"##,
        Serious,
        Entry(EntryType::Close),
    ),
    (
        "changes_person",
        r##""person":@,"rights":["operate"],"sudo":false,"on_nodes":false"##,
        Serious,
        NotOnNode,
    ),
    (
        "changes_person",
        r##""person":@,"rights":[],"sudo":true,"on_nodes":true"##,
        Serious,
        Entry(EntryType::Account),
    ),
    (
        "changes_person",
        r##""person":@,"rights":[],"sudo":true,"on_nodes":false"##,
        Serious,
        Entry(EntryType::Account),
    ),
    (
        "changes_person",
        r##""person":@,"rights":[],"sudo":false,"on_nodes":true"##,
        Noticeable,
        Entry(EntryType::Account),
    ),
    (
        "changes_key",
        r##""key":#,"how":"add""##,
        Serious,
        Entry(EntryType::Key),
    ),
    (
        "trusts",
        r##""publisher":"a","trust":"package_publisher""##,
        Serious,
        Entry(EntryType::Publisher),
    ),
    (
        "grants_program",
        r##""program":"a","rights":["read"]"##,
        Serious,
        Entry(EntryType::Opening),
    ),
    (
        "reveals_secret",
        r##""reference":"a/b""##,
        Serious,
        NotOnNode,
    ),
    (
        "renews",
        r##""target":{"kind":"Certificate","uid":@}"##,
        Light,
        Free(Allowed::Renew),
    ),
    (
        "runs_command",
        r##""node":@,"class":"reading","in_window":false"##,
        Noticeable,
        Entry(EntryType::Opening),
    ),
    (
        "runs_command",
        r##""node":@,"class":"changing","in_window":true"##,
        Noticeable,
        Entry(EntryType::Opening),
    ),
    (
        "runs_command",
        r##""node":@,"class":"changing","in_window":false"##,
        Serious,
        EntryAndOnce(EntryType::Opening),
    ),
    (
        "runs_command",
        r##""node":@,"class":"console","in_window":false"##,
        Serious,
        EntryAndOnce(EntryType::Opening),
    ),
    (
        "changes_network",
        r##""node":@,"cuts_management":"no","widens":false"##,
        Noticeable,
        Free(Allowed::OpenSmall),
    ),
    (
        "changes_network",
        r##""node":@,"cuts_management":"no","widens":true"##,
        Noticeable,
        Once,
    ),
    (
        "changes_network",
        r##""node":@,"cuts_management":"yes","widens":false"##,
        Serious,
        Once,
    ),
    (
        "changes_network",
        r##""node":@,"cuts_management":"unknown","widens":false"##,
        Serious,
        Once,
    ),
    (
        "changes_device",
        r##""system":@,"object":"a""##,
        Noticeable,
        Entry(EntryType::Opening),
    ),
    (
        "updates_system",
        r##""node":@,"restart":true,"way_back":"exact""##,
        Noticeable,
        Free(Allowed::UpdateSystem),
    ),
    (
        "removes_packages",
        r##""node":@,"names":["a"]"##,
        Serious,
        Once,
    ),
    (
        "goes_below_floor",
        r##""target":{"kind":"Application","uid":@},"version":"1""##,
        Serious,
        Once,
    ),
    (
        "creates_guest",
        r##""node":@,"template":"a""##,
        Noticeable,
        Free(Allowed::Guests),
    ),
    (
        "adopts",
        r##""guest":@,"mode":"observe""##,
        Noticeable,
        Free(Allowed::Guests),
    ),
    (
        "updates_opstend",
        r##""part":"agent","version":"2""##,
        Noticeable,
        Free(Allowed::Install),
    ),
    (
        "sends_out",
        r##""target":{"kind":"ExternalSystem","uid":@},"data_class":"logs""##,
        Noticeable,
        NotOnNode,
    ),
    (
        "costs",
        r##""amount":100,"currency":"eur""##,
        Noticeable,
        NotOnNode,
    ),
    (
        "exceeds_memory",
        r##""instance":@,"node":@,"missing_bytes":1,"may_end":[{"kind":"Application","uid":@}]"##,
        Serious,
        Once,
    ),
];

/// The effect of a row. `@` stands for an identifier, `#` for a digest.
fn text(kind: &str, fields: &str) -> String {
    let digest = format!("\"sha384:{}\"", "0".repeat(96));
    let fields = fields
        .replace('@', "\"0a0a0a0a-0000-4000-8000-000000000001\"")
        .replace('#', &digest);
    format!(r#"{{"kind":"{kind}",{fields}}}"#)
}

#[test]
fn each_effect_has_the_risk_and_the_proof_of_its_row() {
    for (kind, fields, risk, permission) in ROWS {
        let text = text(kind, fields);
        let effect: Effect = comes_back(&text);
        assert_eq!(effect.risk(), *risk, "{text}");
        assert_eq!(effect.permission(), *permission, "{text}");
        refuses::<Effect>(&text.replacen('{', r#"{"later":1,"#, 1));
    }
}

#[test]
fn the_list_is_the_one_of_the_specification() {
    let document = include_str!("../../../../../docs/architecture/contracts.md");
    let section = document.split("## 5. Effects").nth(1).unwrap();
    let section = section.split("\n## ").next().unwrap();
    let written: BTreeSet<&str> = section
        .lines()
        .filter_map(|line| line.strip_prefix("| `")?.split('`').next())
        .collect();
    let tested: BTreeSet<&str> = ROWS.iter().map(|row| row.0).collect();
    assert_eq!(tested, written);
}

#[test]
fn nothing_serious_is_free() {
    for (kind, fields, ..) in ROWS {
        let effect: Effect = serde_json::from_str(&text(kind, fields)).unwrap();
        let free = matches!(effect.permission(), Free(_));
        assert!(!free || effect.risk() < Serious, "{kind}");
    }
}

#[test]
fn the_rows_of_the_allowlist_are_numbered_as_in_the_specification() {
    let all = [
        Allowed::Read,
        Allowed::Tighten,
        Allowed::Run,
        Allowed::Install,
        Allowed::OpenSmall,
        Allowed::Configure,
        Allowed::UpdateSystem,
        Allowed::KeepData,
        Allowed::Renew,
        Allowed::Guests,
    ];
    assert!(all.iter().map(|row| row.row()).eq(1..=10));
}
