#!/usr/bin/env python3
"""Generate deterministic, secret-free n8n workflow exports."""

from __future__ import annotations

import json
from pathlib import Path
import uuid

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "workflows"
NS = uuid.UUID("81ffb876-88c0-4e6b-9d06-0f1bc20c2a45")
CORE_CREDENTIAL_ID = str(uuid.uuid5(NS, "vqd-bridge-auth"))
OPERATOR_CREDENTIAL_ID = str(uuid.uuid5(NS, "vqd-operator-auth"))
ERROR_WORKFLOW_ID = str(uuid.uuid5(NS, "workflow::VQD | 99 Workflow Error"))


def stable_id(*parts: str) -> str:
    return str(uuid.uuid5(NS, "::".join(parts)))


def node(workflow: str, name: str, kind: str, parameters: dict, position: tuple[int, int], *, version: int | float = 1, **extra) -> dict:
    value = {
        "parameters": parameters,
        "id": stable_id(workflow, name),
        "name": name,
        "type": kind,
        "typeVersion": version,
        "position": list(position),
    }
    value.update(extra)
    return value


def connect(connections: dict, source: str, target: str, output: int = 0) -> None:
    branches = connections.setdefault(source, {}).setdefault("main", [])
    while len(branches) <= output:
        branches.append([])
    branches[output].append({"node": target, "type": "main", "index": 0})


def workflow(
    name: str,
    nodes: list[dict],
    connections: dict,
    *,
    error_workflow: bool = True,
    save_success: bool = False,
) -> dict:
    settings = {
        "executionOrder": "v1",
        "timezone": "Europe/London",
        "saveDataErrorExecution": "all",
        "saveDataSuccessExecution": "all" if save_success else "none",
        "saveExecutionProgress": True,
        "saveManualExecutions": True,
        "callerPolicy": "workflowsFromSameOwner",
    }
    if error_workflow:
        settings["errorWorkflow"] = ERROR_WORKFLOW_ID
    return {
        "id": stable_id("workflow", name),
        "name": name,
        "nodes": nodes,
        "pinData": {},
        "connections": connections,
        "active": False,
        "settings": settings,
        "versionId": stable_id("version", name),
        "tags": [],
    }


def schedule(wf: str, name: str, position: tuple[int, int], minutes: int) -> dict:
    return node(
        wf,
        name,
        "n8n-nodes-base.scheduleTrigger",
        {"rule": {"interval": [{"field": "minutes", "minutesInterval": minutes}]}},
        position,
        version=1.2,
    )


def manual(wf: str, position: tuple[int, int] = (0, 100)) -> dict:
    return node(wf, "Manual test trigger", "n8n-nodes-base.manualTrigger", {}, position)


def code(wf: str, name: str, source: str, position: tuple[int, int]) -> dict:
    return node(
        wf,
        name,
        "n8n-nodes-base.code",
        {"jsCode": source},
        position,
        version=2,
    )


def bridge_http(wf: str, name: str, path: str, position: tuple[int, int], *, method: str = "POST", body: str | None = None) -> dict:
    parameters = {
        "method": method,
        "url": f"={{{{ $env.VQD_BRIDGE_URL + '{path}' }}}}",
        "authentication": "genericCredentialType",
        "genericAuthType": "httpHeaderAuth",
        "options": {"timeout": 30000},
    }
    if method != "GET":
        parameters.update(
            {
                "sendBody": True,
                "contentType": "raw",
                "rawContentType": "application/json",
                "body": body or "={{ JSON.stringify($json) }}",
            }
        )
    return node(
        wf,
        name,
        "n8n-nodes-base.httpRequest",
        parameters,
        position,
        version=4.2,
        credentials={
            "httpHeaderAuth": {
                "id": CORE_CREDENTIAL_ID,
                "name": "VQD Bridge Internal",
            }
        },
        retryOnFail=True,
        maxTries=3,
        waitBetweenTries=2000,
    )


def operator_webhook(wf: str, name: str, path: str, position: tuple[int, int], *, method: str = "POST") -> dict:
    return node(
        wf,
        name,
        "n8n-nodes-base.webhook",
        {
            "httpMethod": method,
            "path": path,
            "authentication": "headerAuth",
            "responseMode": "responseNode",
            "options": {},
        },
        position,
        version=2.1,
        webhookId=stable_id(wf, "webhook"),
        credentials={
            "httpHeaderAuth": {
                "id": OPERATOR_CREDENTIAL_ID,
                "name": "VQD Operator Header",
            }
        },
    )


def respond(wf: str, position: tuple[int, int], *, status_code: int = 202) -> dict:
    return node(
        wf,
        "Return response",
        "n8n-nodes-base.respondToWebhook",
        {
            "respondWith": "json",
            "responseBody": "={{ JSON.stringify($json) }}",
            "options": {"responseCode": status_code},
        },
        position,
        version=1.4,
    )


def job_submit_workflow(name: str, trigger_nodes: list[dict], compose_source: str) -> dict:
    nodes = trigger_nodes + [
        code(name, "Compose immutable job request", compose_source, (280, 0)),
        bridge_http(name, "Submit quote-core job", "/v1/jobs", (560, 0)),
        node(name, "Submission recorded", "n8n-nodes-base.noOp", {}, (840, 0)),
    ]
    connections: dict = {}
    for trigger in trigger_nodes:
        connect(connections, trigger["name"], "Compose immutable job request")
    connect(connections, "Compose immutable job request", "Submit quote-core job")
    connect(connections, "Submit quote-core job", "Submission recorded")
    return workflow(name, nodes, connections)


def startup() -> dict:
    name = "VQD | 00 Startup Reconciliation"
    source = """const stamp = new Date().toISOString().replace(/\\.\\d{3}Z$/, 'Z');\nreturn [{json:{operation:'cycle',args:{settleMinutes:0},idempotencyKey:`startup:${stamp}`}}];"""
    return job_submit_workflow(name, [manual(name, (0, 0))], source)


def cycle() -> dict:
    name = "VQD | 01 Five Minute Quote Cycle"
    source = """const bucket = Math.floor(Date.now() / 300000);\nreturn [{json:{operation:'cycle',args:{settleMinutes:20},idempotencyKey:`cycle:${bucket}`}}];"""
    return job_submit_workflow(
        name,
        [schedule(name, "Every five minutes", (0, -100), 5), manual(name, (0, 100))],
        source,
    )


def monitor() -> dict:
    name = "VQD | 02 Job Monitor"
    nodes = [
        schedule(name, "Every minute", (0, -100), 1),
        manual(name),
        bridge_http(name, "Read private job ledger", "/v1/jobs?limit=20", (280, 0), method="GET"),
        code(
            name,
            "Summarize jobs without payloads",
            """const jobs = Array.isArray($json.jobs) ? $json.jobs : [];\nconst count = s => jobs.filter(j => j.status === s).length;\nreturn [{json:{checkedAt:new Date().toISOString(),queued:count('queued'),running:count('running'),succeeded:count('succeeded'),failed:count('failed'),interrupted:count('interrupted'),latest:jobs.slice(0,5).map(j=>({id:j.id,operation:j.operation,status:j.status,createdAt:j.createdAt,finishedAt:j.finishedAt,exitCode:j.exitCode}))}}];""",
            (560, 0),
        ),
    ]
    connections: dict = {}
    for trigger in ("Every minute", "Manual test trigger"):
        connect(connections, trigger, "Read private job ledger")
    connect(connections, "Read private job ledger", "Summarize jobs without payloads")
    return workflow(name, nodes, connections, save_success=True)


def public_health() -> dict:
    name = "VQD | 03 Public Health"
    public = node(
        name,
        "Read Public quote status",
        "n8n-nodes-base.httpRequest",
        {
            "method": "GET",
            "url": "={{ $env.VQD_PUBLIC_URL + '/status.json' }}",
            "options": {"timeout": 15000},
        },
        (280, 0),
        version=4.2,
        retryOnFail=True,
        maxTries=3,
        waitBetweenTries=2000,
    )
    validate = code(
        name,
        "Validate public health",
        """if ($json.ok !== true) {\n  const missing=Array.isArray($json.missingConfig)?$json.missingConfig.map(String).slice(0,20):[];\n  throw new Error(`quote-public unhealthy; missing=${missing.join(',')}; storageOk=${String($json.storageOk)}; volumeStatus=${String($json.volumeStatus||'unknown')}`.slice(0,500));\n}\nreturn [{json:{checkedAt:new Date().toISOString(),ok:true,heartbeat:$json.heartbeat||null,lastPoll:$json.lastPoll||null,queue:Number($json.queue||0),liveCount:Array.isArray($json.live)?$json.live.length:0,storageOk:$json.storageOk===true,volumeCountsValid:$json.volumeCountsValid===true,volumeStatus:String($json.volumeStatus||'unknown'),suitableCards:Number($json.suitableCards||0),heldCards:Number($json.heldCards||0),latestDeck:$json.latestDeck||null}}];""",
        (560, 0),
    )
    nodes = [schedule(name, "Every five minutes", (0, -100), 5), manual(name), public, validate]
    connections: dict = {}
    for trigger in ("Every five minutes", "Manual test trigger"):
        connect(connections, trigger, public["name"])
    connect(connections, public["name"], validate["name"])
    return workflow(name, nodes, connections, save_success=True)


def operator_submit(filename: str, name: str, path: str, operation: str) -> tuple[str, dict]:
    source = f"""const body = $json.body || {{}};\nconst requestId = String(body.requestId || '');\nif (!/^[0-9a-fA-F]{{8}}-[0-9a-fA-F]{{4}}-[0-9a-fA-F]{{4}}-[0-9a-fA-F]{{4}}-[0-9a-fA-F]{{12}}$/.test(requestId)) throw new Error('requestId must be a UUID');\nreturn [{{json:{{operation:'{operation}',args:{{}},idempotencyKey:'operator:'+requestId.toLowerCase()}}}}];"""
    nodes = [
        operator_webhook(name, "Authenticated operator request", path, (0, 0)),
        code(name, "Validate operator request", source, (280, 0)),
        bridge_http(name, "Submit quote-core job", "/v1/jobs", (560, 0)),
        respond(name, (840, 0)),
    ]
    connections: dict = {}
    connect(connections, "Authenticated operator request", "Validate operator request")
    connect(connections, "Validate operator request", "Submit quote-core job")
    connect(connections, "Submit quote-core job", "Return response")
    return filename, workflow(name, nodes, connections)


def job_status() -> dict:
    name = "VQD | 12 Operator Job Status"
    nodes = [
        operator_webhook(name, "Authenticated operator request", "vqd/operator/jobs/:jobId", (0, 0), method="GET"),
        code(
            name,
            "Validate job ID",
            """const id=String($json.params?.jobId||'');\nif(!/^[0-9a-f]{32}$/.test(id)) throw new Error('invalid job id');\nreturn [{json:{jobId:id}}];""",
            (280, 0),
        ),
        node(
            name,
            "Read private job status",
            "n8n-nodes-base.httpRequest",
            {
                "method": "GET",
                "url": "={{ $env.VQD_BRIDGE_URL + '/v1/jobs/' + $json.jobId }}",
                "authentication": "genericCredentialType",
                "genericAuthType": "httpHeaderAuth",
                "options": {"timeout": 30000},
            },
            (560, 0),
            version=4.2,
            credentials={"httpHeaderAuth": {"id": CORE_CREDENTIAL_ID, "name": "VQD Bridge Internal"}},
        ),
        code(
            name,
            "Sanitize job status",
            """const value=$json||{};\nconst clean=v=>v==null?null:String(v).replace(/Bearer\\s+\\S+/gi,'Bearer [REDACTED]').slice(0,500);\nreturn [{json:{id:String(value.id||''),operation:String(value.operation||''),status:String(value.status||''),createdAt:value.createdAt||null,startedAt:value.startedAt||null,finishedAt:value.finishedAt||null,exitCode:Number.isInteger(value.exitCode)?value.exitCode:null,error:clean(value.error)}}];""",
            (840, 0),
        ),
        respond(name, (1120, 0), status_code=200),
    ]
    connections: dict = {}
    connect(connections, "Authenticated operator request", "Validate job ID")
    connect(connections, "Validate job ID", "Read private job status")
    connect(connections, "Read private job status", "Sanitize job status")
    connect(connections, "Sanitize job status", "Return response")
    return workflow(name, nodes, connections)


def error_handler() -> dict:
    name = "VQD | 99 Workflow Error"
    nodes = [
        node(name, "Workflow error", "n8n-nodes-base.errorTrigger", {}, (0, 0)),
        code(
            name,
            "Sanitize failure",
            """const execution=$json.execution||{}; const workflow=$json.workflow||{};\nreturn [{json:{workflow:String(workflow.name||'unknown').slice(0,120),executionId:String(execution.id||''),message:String(execution.error?.message||'workflow failed').replace(/Bearer\\s+\\S+/gi,'Bearer [REDACTED]').slice(0,500),observedAt:new Date().toISOString()}}];""",
            (280, 0),
        ),
    ]
    connections: dict = {}
    connect(connections, "Workflow error", "Sanitize failure")
    return workflow(
        name,
        nodes,
        connections,
        error_workflow=False,
        save_success=True,
    )


def build_workflows() -> dict[str, dict]:
    force_file, force = operator_submit(
        "10-operator-force-delivery.json",
        "VQD | 10 Operator Force Delivery",
        "vqd/operator/force-delivery",
        "force-deliver",
    )
    coverage_file, coverage = operator_submit(
        "11-operator-coverage.json",
        "VQD | 11 Operator Coverage",
        "vqd/operator/coverage",
        "coverage",
    )
    return {
        "00-startup-reconciliation.json": startup(),
        "01-cycle-scheduler.json": cycle(),
        "02-job-monitor.json": monitor(),
        "03-public-health.json": public_health(),
        force_file: force,
        coverage_file: coverage,
        "12-operator-job-status.json": job_status(),
        "99-error-handler.json": error_handler(),
    }


def write_workflows() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for path in OUT.glob("*.json"):
        path.unlink()
    for filename, document in build_workflows().items():
        (OUT / filename).write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    print(f"generated {len(build_workflows())} quote workflows")


if __name__ == "__main__":
    write_workflows()
