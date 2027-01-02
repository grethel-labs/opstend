//! Types shared by every layer. This crate is pure: no files, network, clock or randomness.

#![deny(missing_docs)]

pub mod actor;
pub mod approval;
pub mod blob;
pub mod bounded;
pub mod canonical;
pub mod change;
pub mod condition;
pub mod digest;
pub mod effect;
pub mod error;
#[cfg(test)]
mod examples;
pub mod fact;
pub mod failure;
mod hex;
pub mod history;
pub mod id;
pub mod instance;
pub mod kind;
pub mod kinds;
pub mod ledger;
pub mod mark;
pub mod module;
pub mod node_order;
pub mod number;
pub mod object;
pub mod object_kind;
pub mod observation;
pub mod opaque;
pub mod operation;
pub mod order;
pub mod order_run;
pub mod outcome;
pub mod plan;
pub mod problem;
pub mod proof;
pub mod purpose;
pub mod query;
pub mod receipt;
pub mod run_right;
pub mod secret;
pub mod signed;
pub mod sorted;
pub mod step;
pub mod time;
pub mod unknown;
mod wire;
pub mod word;
