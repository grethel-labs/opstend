"""What a joining node is told counts only with the cluster's signature."""

import json

import pytest

from opstend.cluster.enrollment import ClusterCA, EnrollmentError, check_answer, make_csr, new_key


def test_a_join_answer_counts_only_signed_for_this_request():
    ca, other = ClusterCA.create("home"), ClusterCA.create("elsewhere")
    csr = make_csr(new_key(), "node-b", [])
    answer = {"voters": ["a"], "peers": {"a": "https://a:47471"}, "data_key": {"k": "v"}}
    signed = {**answer, "signature": ca.sign_answer(csr, answer)}
    check_answer(ca.cert_pem, csr, json.loads(json.dumps(signed)))
    for forged in (
        {**signed, "peers": {"a": "https://attacker:47471"}},
        {**signed, "data_key": {"k": "theirs"}},
        {**signed, "extra": 1},
        answer,
        {**answer, "signature": other.sign_answer(csr, answer)},
        {**answer, "signature": "not a signature"},
    ):
        with pytest.raises(EnrollmentError):
            check_answer(ca.cert_pem, csr, forged)
    with pytest.raises(EnrollmentError):  # replayed to another node
        check_answer(ca.cert_pem, make_csr(new_key(), "node-c", []), signed)


def test_the_proof_covers_what_the_node_says_about_itself():
    csr = make_csr(new_key(), "node-b", [])
    said = {"address": "192.0.2.5", "site": "home"}
    proof = ClusterCA.proof(b"secret", csr, said)
    assert proof != ClusterCA.proof(b"secret", csr, {**said, "address": "192.0.2.66"})
    assert proof != ClusterCA.proof(b"secret", csr)
