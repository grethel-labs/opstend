import json

from opstend.cli import main


def test_check_config_prints_ip_addresses_as_json(tmp_path, capsys):
    cfg = tmp_path / "opstend.yaml"
    cfg.write_text(
        "directory:\n"
        "  hostname: ipa.example.org\n"
        "  address: 10.0.0.5\n"
        "  ca_file: /etc/opstend/ipa-ca.pem\n"
        f"  ca_sha256: {'a' * 64}\n"
    )
    assert main(["check-config", "--config", str(cfg)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["directory"]["address"] == "10.0.0.5"
