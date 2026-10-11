"""Contract tests for the importable n8n control-plane workflows."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

from n8n.generate_workflows import CORE_CREDENTIAL_ID, OPERATOR_CREDENTIAL_ID, build_workflows


ROOT = Path(__file__).resolve().parents[1]


EXPECTED = {
    "00-startup-reconciliation.json",
    "01-cycle-scheduler.json",
    "02-job-monitor.json",
    "03-public-health.json",
    "10-operator-force-delivery.json",
    "11-operator-coverage.json",
    "12-operator-job-status.json",
    "99-error-handler.json",
}


def test_workflow_pack_is_quote_only_secret_free_and_wired_for_credentials():
    workflows = build_workflows()

    assert set(workflows) == EXPECTED
    serialized = json.dumps(workflows).lower()
    forbidden_other_product = "news" + " bot"
    assert forbidden_other_product not in serialized
    assert "twitter" not in serialized
    assert "x.com" not in serialized
    assert "bearer sk-" not in serialized
    assert "openai_api_key" not in serialized

    for document in workflows.values():
        assert document["active"] is False
        assert document["settings"]["timezone"] == "Europe/London"
        assert document["nodes"]
        node_names = {node["name"] for node in document["nodes"]}
        assert set(document["connections"]).issubset(node_names)
        for node in document["nodes"]:
            if node["type"] == "n8n-nodes-base.httpRequest" and "Public" not in node["name"]:
                assert node["credentials"]["httpHeaderAuth"]["id"] == CORE_CREDENTIAL_ID
            if node["type"] == "n8n-nodes-base.webhook":
                assert node["credentials"]["httpHeaderAuth"]["id"] == OPERATOR_CREDENTIAL_ID


def test_bootstrap_imports_the_same_credential_ids_referenced_by_workflows():
    bootstrap = (ROOT / "n8n" / "bootstrap.mjs").read_text()
    assert CORE_CREDENTIAL_ID in bootstrap
    assert OPERATOR_CREDENTIAL_ID in bootstrap


def test_operator_job_status_returns_a_sanitized_200_response():
    document = build_workflows()["12-operator-job-status.json"]
    nodes = {node["name"]: node for node in document["nodes"]}

    assert "Sanitize job status" in nodes
    sanitize_source = nodes["Sanitize job status"]["parameters"]["jsCode"]
    assert "outputTail" not in sanitize_source
    assert "logPath" not in sanitize_source
    assert "pid" not in sanitize_source
    assert nodes["Return response"]["parameters"]["options"]["responseCode"] == 200
    assert document["connections"]["Read private job status"]["main"][0] == [
        {"node": "Sanitize job status", "type": "main", "index": 0}
    ]


def test_operator_request_requires_canonical_uuid_shape():
    node_binary = shutil.which("node")
    assert node_binary is not None
    document = build_workflows()["10-operator-force-delivery.json"]
    validate = next(
        node for node in document["nodes"] if node["name"] == "Validate operator request"
    )
    source = validate["parameters"]["jsCode"]

    def execute(request_id: str) -> subprocess.CompletedProcess[str]:
        wrapper = (
            f"const $json={{body:{{requestId:{json.dumps(request_id)}}}}};"
            f"const result=(()=>{{{source}}})();"
            "process.stdout.write(JSON.stringify(result));"
        )
        return subprocess.run(
            [node_binary, "-e", wrapper],
            text=True,
            capture_output=True,
            check=False,
        )

    valid = execute("00000000-0000-4000-8000-000000000001")
    malformed = execute("------------------------------------")

    assert valid.returncode == 0
    assert malformed.returncode != 0


def test_job_monitor_counts_successes_and_persists_bounded_summaries():
    document = build_workflows()["02-job-monitor.json"]
    summarize = next(
        node for node in document["nodes"] if node["name"] == "Summarize jobs without payloads"
    )

    assert "succeeded:count('succeeded')" in summarize["parameters"]["jsCode"]
    assert document["settings"]["saveDataSuccessExecution"] == "all"


def test_public_health_fails_closed_and_persists_the_bounded_check():
    document = build_workflows()["03-public-health.json"]
    nodes = {node["name"]: node for node in document["nodes"]}

    assert "Validate public health" in nodes
    validate_source = nodes["Validate public health"]["parameters"]["jsCode"]
    assert "$json.ok !== true" in validate_source
    assert document["connections"]["Read Public quote status"]["main"][0] == [
        {"node": "Validate public health", "type": "main", "index": 0}
    ]
    assert document["settings"]["saveDataSuccessExecution"] == "all"


def test_error_handler_persists_its_sanitized_record():
    document = build_workflows()["99-error-handler.json"]

    assert "errorWorkflow" not in document["settings"]
    assert document["settings"]["saveDataSuccessExecution"] == "all"

