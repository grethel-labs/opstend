//! Types shared by every layer. This crate is pure: no files, network, clock or randomness.

#![deny(missing_docs)]

pub mod bounded;
pub mod digest;
pub mod error;
mod hex;
pub mod id;
pub mod kind;
pub mod observation;
pub mod opaque;
pub mod problem;
pub mod secret;
mod wire;
pub mod word;
