//! The base image: fetched once and used only if its digest is the pinned one.

use std::path::{Path, PathBuf};

use serde::Deserialize;

use crate::error::{LabError, Outcome};
use crate::shell::files;
use crate::shell::program::{Program, Runner};

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Pin {
    pub(crate) url: String,
    pub(crate) sha512: String,
}

pub(crate) fn pin() -> Outcome<Pin> {
    toml::from_str(include_str!("../image.toml")).map_err(|e| LabError::Config(e.to_string()))
}

fn digest(runner: &dyn Runner, file: &Path) -> Outcome<String> {
    let output = runner.run(&Program::new("/usr/bin/sha512sum", 600).arg("--").arg(file));
    let first = output.stdout.split_whitespace().next();
    match first {
        Some(found) if output.ok() => Ok(found.to_owned()),
        Some(_) | None => Err(LabError::Command {
            what: "sha512sum".to_owned(),
            detail: output.said(),
        }),
    }
}

/// The path of the checked image below `folder`.
pub(crate) fn fetch(runner: &dyn Runner, pin: &Pin, folder: &Path) -> Outcome<PathBuf> {
    let name = pin.url.rsplit('/').next().unwrap_or_default();
    if name.is_empty() || !pin.url.starts_with("https://") {
        return Err(LabError::Config("image.toml: not an https URL".to_owned()));
    }
    let image = folder.join(name);
    if image.is_file() && digest(runner, &image)? == pin.sha512 {
        return Ok(image);
    }
    let part = folder.join(format!("{name}.part"));
    let download = Program::new("/usr/bin/curl", 900)
        .args([
            "--fail",
            "--silent",
            "--show-error",
            "--location",
            "--proto",
            "=https",
        ])
        .arg("--output")
        .arg(&part)
        .arg(&pin.url);
    let output = runner.run(&download);
    if !output.ok() {
        return Err(LabError::Command {
            what: "download of the image".to_owned(),
            detail: output.said(),
        });
    }
    if digest(runner, &part)? != pin.sha512 {
        files::remove(folder, &format!("{name}.part"))?;
        return Err(LabError::Command {
            what: "check of the image".to_owned(),
            detail: "the digest is not the pinned one".to_owned(),
        });
    }
    files::put_in_place(&part, &image)?;
    Ok(image)
}
