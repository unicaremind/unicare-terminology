"""Pinned global CodeSystem resolution; no current-version fallback or local mappings."""
import hashlib
import json
from pathlib import Path
from jsonschema import Draft202012Validator

CONTRACT = json.loads((Path(__file__).parent / "contracts/terminology-1.0.schema.json").read_text())
PROVIDER_VERSION = "0.1.0"
MAX_RESOURCE_BYTES = 32 * 1024 * 1024
MAX_CONCEPTS = 100_000


class SnapshotError(ValueError):
    def __init__(self, code, status=409):
        super().__init__(code)
        self.code, self.status = code, status


def validate(value, definition):
    schema = {**CONTRACT, "$ref": "#/$defs/" + definition}
    if next(Draft202012Validator(schema).iter_errors(value), None) is not None:
        raise SnapshotError("terminology_contract_invalid", 422)


def reference(resource):
    if (not isinstance(resource, dict) or resource.get("resourceType") != "CodeSystem"
            or resource.get("content") != "complete" or resource.get("status") != "active"):
        raise SnapshotError("terminology_snapshot_not_complete_active")
    try:
        raw = json.dumps(resource, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        raise SnapshotError("terminology_snapshot_invalid") from None
    if len(raw) > MAX_RESOURCE_BYTES:
        raise SnapshotError("terminology_snapshot_too_large", 413)
    digest = hashlib.sha256(raw).hexdigest()
    ref = {"contract_version": "1.0", "provider": "unicare-terminology", "scope": "global",
           "system": resource.get("url"), "version": resource.get("version"),
           "snapshot_ref": "urn:sha256:" + digest, "digest": digest}
    validate(ref, "TerminologyRef")
    return ref


def resolve(resource, request):
    validate(request, "TerminologyResolutionRequest")
    actual = reference(resource)
    expected = request["terminology_ref"]
    if actual["system"] != expected["system"] or actual["version"] != expected["version"]:
        raise SnapshotError("terminology_version_mismatch")
    if expected["snapshot_ref"] != "urn:sha256:" + expected["digest"]:
        raise SnapshotError("terminology_snapshot_mismatch")
    if actual != expected:
        raise SnapshotError("terminology_digest_mismatch")
    nodes = resource.get("concept", [])
    if not isinstance(nodes, list):
        raise SnapshotError("terminology_snapshot_invalid")
    stack, statuses = list(nodes), {}
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            raise SnapshotError("terminology_snapshot_invalid")
        code = node.get("code")
        if not isinstance(code, str) or not code or code in statuses:
            raise SnapshotError("terminology_snapshot_invalid")
        if len(statuses) >= MAX_CONCEPTS:
            raise SnapshotError("terminology_snapshot_too_large", 413)
        props = node.get("property", [])
        children = node.get("concept", [])
        if not isinstance(props, list) or not isinstance(children, list):
            raise SnapshotError("terminology_snapshot_invalid")
        status = "active"
        for prop in props:
            if not isinstance(prop, dict):
                raise SnapshotError("terminology_snapshot_invalid")
            if prop.get("code") in {"inactive", "deprecated", "abstract", "notSelectable"} and type(prop.get("valueBoolean")) is not bool:
                raise SnapshotError("terminology_snapshot_invalid")
            if prop.get("code") == "status" and prop.get("valueCode") not in {"active", "retired", "inactive", "deprecated"}:
                raise SnapshotError("terminology_snapshot_invalid")
            if ((prop.get("code") in {"inactive", "deprecated"} and prop.get("valueBoolean") is True)
                    or (prop.get("code") == "status" and prop.get("valueCode") in {"retired", "inactive", "deprecated"})):
                status = "retired"
            elif prop.get("code") in {"abstract", "notSelectable"} and prop.get("valueBoolean") is True and status != "retired":
                status = "not_selectable"
        statuses[code] = status
        stack.extend(children)
    response = {"contract_version": "1.0", "provider_version": PROVIDER_VERSION,
                "tenant_id": request["tenant_id"], "request_id": request["request_id"],
                "terminology_ref": actual,
                "results": [{"code": code, "status": statuses.get(code, "unknown")} for code in request["codes"]]}
    validate(response, "TerminologyResolution")
    return response
