def test_a_fix_for_a_newer_release_is_not_offered_for_an_older_one():
    """Regression, found in the lab: curl on Debian 13 was told to update to the version
    that fixed it in Debian 14, which Debian 13 does not have."""
    from opstend.security.scanner import parse_osv_vuln

    record = {
        "id": "DEBIAN-CVE-2026-0001",
        "upstream": ["CVE-2026-0001"],
        "affected": [
            {"package": {"name": "curl", "ecosystem": "Debian:13"},
             "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}]}]},
            {"package": {"name": "curl", "ecosystem": "Debian:14"},
             "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "9.0-1"}]}]},
        ],
    }  # fmt: skip
    found = parse_osv_vuln(record, "linux:a", "curl", "8.0-1", "Debian:13")
    assert found.fixed is None and found.cve == "CVE-2026-0001"
    assert "9.0" not in found.recommendation
    newer = parse_osv_vuln(record, "linux:b", "curl", "8.0-1", "Debian:14")
    assert newer.fixed == "9.0-1"
    unnamed = parse_osv_vuln(record, "linux:c", "curl", "8.0-1", None)
    assert unnamed.fixed == "9.0-1"
