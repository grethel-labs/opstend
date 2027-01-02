//! Repository checks: `cargo xtask <command>`.

mod affected;
mod checks;
mod contracts;
mod finding;
mod layers;
#[cfg(test)]
mod ordinary;
mod pr;
mod public;
mod repo;
mod rules;
mod shell;
mod source;
mod steps;
mod texts;
mod tree;
mod violations;
mod words;

use std::path::PathBuf;
use std::process::ExitCode;

use crate::repo::Repo;
use crate::shell::out;

const USAGE: &str =
    "usage: cargo xtask <fast|all|violations|rules|layers|contracts|texts|words|public|release|pr>
  --base <rev>      compare with the merge base of <rev> (default: origin/next, if it exists)
  --changed <rev>   fast only: run what the changes since <rev> affect; implies --base
  --part <part>     fast only: rust, web or repo";

#[derive(Debug, Default, PartialEq)]
struct Args {
    command: String,
    base: Option<String>,
    changed: Option<String>,
    part: Option<affected::Part>,
}

fn parse(mut words: impl Iterator<Item = String>) -> Option<Args> {
    let mut args = Args {
        command: words.next()?,
        ..Args::default()
    };
    while let Some(flag) = words.next() {
        let value = words.next()?;
        match flag.as_str() {
            "--base" => args.base = Some(value),
            "--changed" => args.changed = Some(value),
            "--part" => args.part = Some(affected::Part::parse(&value)?),
            _ => return None,
        }
    }
    Some(args)
}

/// The root of the checked out repository: three folders above this crate.
fn root() -> PathBuf {
    let own = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    own.ancestors().nth(3).map(PathBuf::from).unwrap_or(own)
}

fn run(args: &Args) -> Result<bool, String> {
    let base = args.changed.as_deref().or(args.base.as_deref());
    let repo = Repo::open(root(), shell::env::read(), base)?;
    match args.command.as_str() {
        "fast" => steps::fast(&repo, args),
        "all" => {
            let fast = steps::fast(&repo, args)?;
            Ok(violations::run(&repo)? && fast)
        }
        "violations" => violations::run(&repo),
        name => {
            let check = checks::find(name).ok_or_else(|| USAGE.to_owned())?;
            let report = check(&repo)?;
            out::line(&report.text());
            Ok(report.ok)
        }
    }
}

fn main() -> ExitCode {
    let Some(args) = parse(std::env::args().skip(1)) else {
        out::line(USAGE);
        return ExitCode::FAILURE;
    };
    match run(&args) {
        Ok(true) => ExitCode::SUCCESS,
        Ok(false) => ExitCode::FAILURE,
        Err(error) => {
            out::line(&error);
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{Args, parse};
    use crate::affected::Part;

    fn args(words: &str) -> Option<Args> {
        parse(words.split(' ').map(str::to_owned))
    }

    #[test]
    fn flags_take_a_value() {
        let expected = Args {
            command: "fast".into(),
            changed: Some("next".into()),
            part: Some(Part::Web),
            base: None,
        };
        assert_eq!(args("fast --changed next --part web"), Some(expected));
        assert_eq!(args("fast --changed"), None);
        assert_eq!(args("fast --part all"), None);
    }
}
