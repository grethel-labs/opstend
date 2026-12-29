"""The merge queue's run proves a release only when it left nothing out. The jobs that are
skipped there in the normal case are exactly those the proof knows: a new one of that kind
breaks this test, not the releases."""

from __future__ import annotations

import ast
import importlib.util
import re

from test_ci import PROOF, jobs, proof, queue_run

spec = importlib.util.spec_from_file_location("queue_proof", PROOF)
assert spec and spec.loader
queue_proof = importlib.util.module_from_spec(spec)
spec.loader.exec_module(queue_proof)

# A queue run of an ordinary change in which everything passes and Trivy could check.
QUEUE = {
    "cancelled()": "False",
    "always()": "True",
    "github.event_name": "'merge_group'",
    "needs.changes.outputs.docs_only": "'false'",
    "needs.changes.outputs.full": "'true'",
    "needs.package.result": "'success'",
    "needs.trivy.outputs.checked": "'true'",
}


def true_in_the_queue(condition):
    text = condition.strip().removeprefix("${{").removesuffix("}}")
    for name, value in QUEUE.items():
        text = text.replace(name, value)
    text = re.sub(r"!(?!=)", " not ", text.replace("&&", " and ").replace("||", " or "))

    def value(node):
        match node:
            case ast.Constant():
                return node.value
            case ast.UnaryOp(op=ast.Not()):
                return not value(node.operand)
            case ast.BoolOp():
                each = [value(v) for v in node.values]
                return all(each) if isinstance(node.op, ast.And) else any(each)
            case ast.Compare(ops=[ast.Eq() | ast.NotEq() as op]):
                same = value(node.left) == value(node.comparators[0])
                return same if isinstance(op, ast.Eq) else not same
        raise AssertionError(f"a condition this test cannot read: {condition}")

    return value(ast.parse(" ".join(text.split()), mode="eval").body)


def left_out():
    all_jobs = jobs("ci.yml")
    skipped: set[str] = set()
    before = -1
    while before != len(skipped):
        before = len(skipped)
        for key, job in all_jobs.items():
            needs = job.get("needs") or []
            needs = [needs] if isinstance(needs, str) else needs
            if "if" in job:
                runs = true_in_the_queue(str(job["if"]))
            else:
                runs = not skipped.intersection(needs)
            if not runs:
                skipped.add(key)
    return {all_jobs[key].get("name", key) for key in skipped}


def test_the_proof_knows_exactly_the_jobs_a_queue_run_skips():
    assert left_out() == set(queue_proof.LEFT_OUT)


def test_a_queue_run_in_which_trivy_could_check_is_proof(tmp_path):
    listed = {"CI passed": "success"} | dict.fromkeys(queue_proof.LEFT_OUT, "skipped")
    _, output, _ = proof(tmp_path, lambda sha, tree: [queue_run(sha, tree)], jobs_of_run=listed)
    assert output == "proven=true\n"


def test_a_queue_run_in_which_trivy_could_not_check_is_no_proof(tmp_path):
    listed = {"CI passed": "success", "Trivy could not check": "failure"}
    _, output, _ = proof(
        tmp_path,
        lambda sha, tree: [queue_run(sha, tree, conclusion="failure")],
        jobs_of_run=listed,
    )
    assert output == "proven=false\n"
