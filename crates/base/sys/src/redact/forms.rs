//! What keys look like, for those that nobody told us.

use std::ops::Range;

use regex::Regex;

/// With a group, only that is the secret.
const FORMS: [&str; 12] = [
    // To its end, or to the end of the text.
    r"(?s)-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY.*?(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----|\z)",
    r"AGE-SECRET-KEY-(?:PQ-)?1[A-Z0-9]{20,}",
    // Our paper code, also the half of it, as people write it.
    r"(?i-u)opstend1(?:[ -]{0,2}[02-9ac-hj-np-z]){30,59}",
    // JSON Web Token.
    r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*",
    // OpenBao and Vault.
    r"(?-u:\b)(?:hv)?[sbr]\.[A-Za-z0-9_-]{24,}",
    // GitHub, GitLab.
    r"(?-u:\b)gh[pousr]_[A-Za-z0-9]{30,}",
    r"(?-u:\b)(?:github_pat_|glpat-)[A-Za-z0-9_-]{20,}",
    // Services for models. A digit is needed, because words with hyphens look the same.
    r"(?-u:\b)sk-[A-Za-z_-]{0,20}[0-9A-Z][A-Za-z0-9_-]{18,}",
    r"(?-u:\b)xox[a-z]-[A-Za-z0-9-]{10,}",
    r"PVEAPIToken=([^ \t\r\n\x22']+)",
    // A header, and a token without its header.
    r#"(?i-u)(?:authorization["']?[ ]{0,3}[:=][ ]{0,3}["']?(?:[a-z]{1,20}[ ]{1,3})?|\bbearer[ ]{1,3})([A-Za-z0-9._~+/=-]{16,})"#,
    // The password in an address.
    r"://[^ \t\r\n/:@]{0,200}:([^ \t\r\n/@]+)@",
];

pub(super) fn all() -> Result<Vec<Regex>, regex::Error> {
    FORMS.iter().map(|form| Regex::new(form)).collect()
}

pub(super) fn secret_parts(form: &Regex, text: &str) -> Vec<Range<usize>> {
    let found = form.captures_iter(text);
    found
        .filter_map(|found| found.get(1).or_else(|| found.get(0)))
        .map(|secret| secret.range())
        .collect()
}
