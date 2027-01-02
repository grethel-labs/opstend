//! Objects as the store holds them.

use serde_json::json;

use super::{AnyObject, Object, Stored};
use crate::number::Revision;
use crate::object_kind::{Application, Instance, KindName, Node};
use crate::wire::tests::{changed, comes_back, refuses, with_unknown, without};

const ID: &str = "0a0a0a0a-0000-4000-8000-000000000001";
const OTHER: &str = "0b0b0b0b-0000-4000-8000-000000000002";

fn object<K: Stored>(spec: &impl serde::Serialize, status: &impl serde::Serialize) -> Object<K>
where
    Object<K>: serde::de::DeserializeOwned,
{
    let app = json!({"kind": "Application", "uid": ID});
    let object = json!({
        "name": "web", "uid": ID, "revision": 7, "generation": 2, "parent": app, "managed_by": app,
        "spec": spec, "status": status, "deleting": ID,
        "binding": {"system": ID, "native_id": "101", "mark": {"fleet": ID, "owner": app, "created_by": ID}},
        "holds": [{"by": app, "reason": "app.needs", "until": "2030-01-02T03:04:05Z"}],
    });
    serde_json::from_value(object).unwrap()
}

fn application() -> Object<Application> {
    let image =
        json!({"repository": "example/web", "digest": format!("sha256:{}", "0".repeat(64))});
    let unit = json!({
        "name": "web", "image": image, "command": ["run"], "environment": {}, "mounts": [], "after": [],
        "memory_low_bytes": 1, "memory_max_bytes": 2, "tasks_max": 3, "read_only": true,
    });
    let unknown = json!({"kind": "unknown", "reason": "silent"});
    object(
        &json!({"definition": {"units": [unit], "stop_grace_s": 30}, "run": "running", "place": ID}),
        &json!({
            "state": "degraded", "id_range": {"start": 1, "size": 2},
            "run_right": {
                "holder": {"kind": "known", "value": ID}, "epoch": {"history": {"counter": 1}, "number": 4},
                "last_holder": ID, "members": [{"kind": "Instance", "uid": ID}],
            },
            "conditions": [{"kind": "answers", "state": unknown, "text_id": "app.silent", "params": {}, "helps": "restart"}],
        }),
    )
}

fn instance() -> Object<Instance> {
    let unknown = json!({"kind": "unknown", "reason": "not_read_yet"});
    object(
        &json!({"application": ID, "release": 1, "role": {"kind": "live"}, "node": ID}),
        &json!({"state": unknown, "check": unknown}),
    )
}

fn node() -> Object<Node> {
    let unknown = json!({"kind": "unknown", "reason": "expired"});
    let memory = json!({
        "total_bytes": 10, "own_use_bytes": 1, "reserve_bytes": 2, "claimed_bytes": 3, "free_bytes": 4,
    });
    let at = "2030-01-02T03:04:05Z";
    let read = json!({"kind": "known", "value": memory, "source": {"kind": "node", "value": ID}, "at": at, "until": at});
    object(
        &json!({"site": ID, "schedulable": "open", "labels": {"room": "cellar"}}),
        &json!({
            "role": "controller", "key": format!("sha384:{}", "0".repeat(96)), "reachable": unknown, "version": unknown,
            "capabilities": {"udp": {"kind": "yes"}}, "memory": read, "boot_id": unknown,
        }),
    )
}

pub(crate) fn all() -> Vec<AnyObject> {
    vec![node().into(), application().into(), instance().into()]
}

#[test]
fn an_object_of_each_kind_comes_back_and_names_its_kind() {
    let kinds: Vec<KindName> = all().iter().map(|object| object.target().kind).collect();
    assert_eq!(kinds, AnyObject::KINDS);
    for object in all() {
        let text = serde_json::to_string(&object).unwrap();
        let kind = object.target().kind.as_str();
        assert!(text.starts_with(&format!(r#"{{"kind":"{kind}","#)));
        assert!(comes_back::<AnyObject>(&text) == object);
        assert_eq!(object.revision(), Revision::from(7));
    }
}

#[test]
fn a_field_of_a_newer_version_is_kept_and_known_as_unknown() {
    for object in all() {
        assert!(object.is_understood());
        for place in ["", "/spec", "/status"] {
            let newer: AnyObject = comes_back(&reordered(&with_unknown(&object, place)));
            assert!(!newer.is_understood(), "{place}");
        }
    }
}

/// The text as this version writes it. Reading and writing once more changes only the order of names.
fn reordered(text: &str) -> String {
    let object: AnyObject = serde_json::from_str(text).unwrap();
    let written = serde_json::to_string(&object).unwrap();
    let same = |one: &str| serde_json::from_str::<crate::canonical::Value>(one).unwrap();
    assert!(same(text) == same(&written));
    written
}

#[test]
fn an_object_of_another_kind_or_without_a_part_is_refused() {
    let application: AnyObject = application().into();
    refuses::<AnyObject>(&changed(&application, "/kind", "Node"));
    refuses::<AnyObject>(&changed(&application, "/kind", "Order"));
    for field in [
        "kind",
        "name",
        "uid",
        "revision",
        "generation",
        "spec",
        "status",
        "holds",
    ] {
        refuses::<AnyObject>(&without(&application, field));
    }
}

#[test]
fn a_changed_identifier_is_another_target() {
    let application: AnyObject = application().into();
    let other = changed(&application, "/uid", OTHER);
    let other: AnyObject = serde_json::from_str(&other).unwrap();
    assert_ne!(other.target(), application.target());
}
