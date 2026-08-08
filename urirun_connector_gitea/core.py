"""Gitea/Forgejo adapter for the provider-neutral forge contract."""

from __future__ import annotations

import importlib
import os
import urllib.parse
from importlib.metadata import version
from typing import Any

import urirun
from urirun_connector_forge import ForgeHttpClient, operation_receipt, repository_identity, require_ref, require_sha

CONNECTOR_ID = "gitea"
_make_connector = getattr(urirun, "connector", None) or importlib.import_module("urirun._connector").connector
_load_manifest = getattr(urirun, "load_manifest", None) or importlib.import_module("urirun._connector").load_manifest
conn = _make_connector(CONNECTOR_ID, scheme="gitea")


def _client() -> ForgeHttpClient:
    reference = os.environ.get("GITEA_TOKEN_REF", "getv://GITEA_TOKEN").strip()
    if not reference.startswith(("getv://", "secret://", "{getv:", "{secret:")):
        raise RuntimeError("gitea_token_ref_invalid")
    token = urirun.resolve_secret(reference, secret_allow=os.environ.get("URIRUN_SECRET_ALLOW", reference))
    if not token:
        raise RuntimeError("gitea_auth_unavailable")
    return ForgeHttpClient(
        os.environ.get("GITEA_API_URL", "https://gitea.com/api/v1"),
        {"Authorization": f"token {token}"},
    )


def _repo(owner: str, repository: str) -> str:
    repository_identity(owner, repository)
    return f"/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(repository, safe='')}"


def _inputs(branch: str, expected_head: str, idempotency_key: str) -> tuple[str, str]:
    if not idempotency_key:
        raise ValueError("forge_idempotency_key_required")
    return require_ref(branch), require_sha(expected_head)


def _branch(client: ForgeHttpClient, base: str, branch: str) -> tuple[int, Any]:
    status, payload, _ = client.request(
        "GET", f"{base}/branches/{urllib.parse.quote(branch, safe='')}", expected=(200, 404)
    )
    return status, payload


@conn.handler("auth/query/status", isolated=True, meta={"label": "Gitea authentication status"})
def auth_status() -> dict[str, Any]:
    try:
        _, user, _ = _client().request("GET", "/user")
        return urirun.ok(authenticated=True, provider="gitea", username=user.get("login", ""))
    except (RuntimeError, ValueError) as error:
        return urirun.fail(str(error), authenticated=False, provider="gitea")


@conn.handler("repository/query/snapshot", isolated=True, meta={"label": "Gitea repository snapshot"})
def repository_snapshot(owner: str = "", repository: str = "") -> dict[str, Any]:
    try:
        base = _repo(owner, repository)
        client = _client()
        _, metadata, _ = client.request("GET", base)
        _, branches, _ = client.request("GET", f"{base}/branches", query={"limit": 100})
        _, changes, _ = client.request("GET", f"{base}/pulls", query={"state": "open", "limit": 100})
    except (RuntimeError, ValueError) as error:
        return urirun.fail(str(error), provider="gitea")
    return urirun.ok(
        schema="urirun.forge-repository-snapshot/v1",
        provider="gitea",
        implementation=metadata.get("website", "gitea-or-forgejo"),
        repository=f"{owner}/{repository}",
        default_branch=metadata.get("default_branch", ""),
        branches=[{
            "name": row.get("name", ""), "head_sha": row.get("commit", {}).get("id", ""),
            "merged": False, "protected": bool(row.get("protected")),
        } for row in branches],
        change_requests=[{
            "number": row.get("number"), "title": row.get("title", ""),
            "head_branch": row.get("head", {}).get("ref", ""), "head_sha": row.get("head", {}).get("sha", ""),
            "base_branch": row.get("base", {}).get("ref", ""), "draft": bool(row.get("draft")),
            "mergeability": "mergeable" if row.get("mergeable") else "blocked",
            "check_state": row.get("mergeable_state", "unknown"), "url": row.get("html_url", ""),
        } for row in changes],
        complete=len(branches) < 100 and len(changes) < 100,
    )


@conn.handler("change-request/command/close", isolated=True, meta={"label": "Close Gitea pull request"})
def close_change_request(owner: str = "", repository: str = "", number: int = 0,
                         expected_head: str = "", idempotency_key: str = "") -> dict[str, Any]:
    try:
        head = require_sha(expected_head)
        if int(number) < 1 or not idempotency_key:
            raise ValueError("forge_change_request_input_invalid")
        base = _repo(owner, repository)
        client = _client()
        path = f"{base}/pulls/{int(number)}"
        _, before, _ = client.request("GET", path)
        if before.get("head", {}).get("sha") != head:
            raise ValueError("forge_expected_head_changed")
        already = before.get("state") == "closed"
        if not already:
            client.request("PATCH", path, body={"state": "closed"}, expected=(200, 201))
        _, after, _ = client.request("GET", path)
        if after.get("state") != "closed":
            raise RuntimeError("forge_readback_failed")
        return urirun.ok(**operation_receipt(
            provider="gitea", operation="forge.change_request.close", repository=f"{owner}/{repository}",
            expected_head=head, observed_before=str(before.get("state", "unknown")), observed_after="closed",
            idempotency_key=idempotency_key, evidence_uri="gitea://host/change-request/query/state",
            status="already_satisfied" if already else "validated",
        ))
    except (RuntimeError, ValueError) as error:
        return urirun.fail(str(error), provider="gitea")


@conn.handler("branch/command/archive", isolated=True, meta={"label": "Archive Gitea branch as tag"})
def archive_branch(owner: str = "", repository: str = "", branch: str = "", expected_head: str = "",
                   tag: str = "", idempotency_key: str = "") -> dict[str, Any]:
    try:
        branch, head = _inputs(branch, expected_head, idempotency_key)
        tag = require_ref(tag)
        base = _repo(owner, repository)
        client = _client()
        status, current = _branch(client, base, branch)
        if status != 200 or current.get("commit", {}).get("id") != head:
            raise ValueError("forge_expected_head_changed")
        tag_path = f"{base}/tags/{urllib.parse.quote(tag, safe='')}"
        tag_status, existing, _ = client.request("GET", tag_path, expected=(200, 404))
        already = tag_status == 200
        if already and existing.get("commit", {}).get("sha", existing.get("commit", {}).get("id")) != head:
            raise ValueError("forge_archive_conflict")
        if not already:
            client.request("POST", f"{base}/tags", body={"tag_name": tag, "target": head}, expected=(201,))
        _, verified, _ = client.request("GET", tag_path)
        verified_head = verified.get("commit", {}).get("sha", verified.get("commit", {}).get("id"))
        if verified_head != head:
            raise RuntimeError("forge_readback_failed")
        return urirun.ok(**operation_receipt(
            provider="gitea", operation="forge.branch.archive", repository=f"{owner}/{repository}",
            expected_head=head, observed_before="tag_present" if already else "tag_absent", observed_after="tag_present",
            idempotency_key=idempotency_key, evidence_uri="gitea://host/tag/query/ref",
            status="already_satisfied" if already else "validated",
        ))
    except (RuntimeError, ValueError) as error:
        return urirun.fail(str(error), provider="gitea")


@conn.handler("branch/command/delete", isolated=True, meta={"label": "Delete Gitea branch"})
def delete_branch(owner: str = "", repository: str = "", branch: str = "", expected_head: str = "",
                  idempotency_key: str = "") -> dict[str, Any]:
    try:
        branch, head = _inputs(branch, expected_head, idempotency_key)
        base = _repo(owner, repository)
        client = _client()
        status, current = _branch(client, base, branch)
        already = status == 404
        if not already:
            if current.get("commit", {}).get("id") != head:
                raise ValueError("forge_expected_head_changed")
            client.request("DELETE", f"{base}/branches/{urllib.parse.quote(branch, safe='')}", expected=(204,))
        verified, _ = _branch(client, base, branch)
        if verified != 404:
            raise RuntimeError("forge_readback_failed")
        return urirun.ok(**operation_receipt(
            provider="gitea", operation="forge.branch.delete", repository=f"{owner}/{repository}",
            expected_head=head, observed_before="absent" if already else "present", observed_after="absent",
            idempotency_key=idempotency_key, evidence_uri="gitea://host/branch/query/ref",
            status="already_satisfied" if already else "validated",
        ))
    except (RuntimeError, ValueError) as error:
        return urirun.fail(str(error), provider="gitea")


@conn.handler("branch/command/restore", isolated=True, meta={"label": "Restore Gitea branch"})
def restore_branch(owner: str = "", repository: str = "", branch: str = "", expected_head: str = "",
                   tag: str = "", idempotency_key: str = "") -> dict[str, Any]:
    try:
        branch, head = _inputs(branch, expected_head, idempotency_key)
        tag = require_ref(tag)
        base = _repo(owner, repository)
        client = _client()
        _, archived, _ = client.request("GET", f"{base}/tags/{urllib.parse.quote(tag, safe='')}")
        archived_head = archived.get("commit", {}).get("sha", archived.get("commit", {}).get("id"))
        if archived_head != head:
            raise ValueError("forge_archive_head_changed")
        status, current = _branch(client, base, branch)
        already = status == 200
        if already and current.get("commit", {}).get("id") != head:
            raise ValueError("forge_restore_conflict")
        if not already:
            client.request("POST", f"{base}/branches", body={"new_branch_name": branch, "old_ref_name": head}, expected=(201,))
        _, verified = _branch(client, base, branch)
        if verified.get("commit", {}).get("id") != head:
            raise RuntimeError("forge_readback_failed")
        return urirun.ok(**operation_receipt(
            provider="gitea", operation="forge.branch.restore", repository=f"{owner}/{repository}",
            expected_head=head, observed_before="present" if already else "absent", observed_after="present",
            idempotency_key=idempotency_key, evidence_uri="gitea://host/branch/query/ref",
            status="already_satisfied" if already else "validated",
        ))
    except (RuntimeError, ValueError) as error:
        return urirun.fail(str(error), provider="gitea")


@conn.handler("doctor/query/report", isolated=True, meta={"label": "Gitea connector readiness"})
def doctor() -> dict[str, Any]:
    return urirun.ok(connector=CONNECTOR_ID, version=_version(), status="ready", implementations=["gitea", "forgejo"])


def _version() -> str:
    try:
        return version("urirun-connector-gitea")
    except Exception:
        return "0.1.0"


def urirun_bindings() -> dict[str, Any]:
    return conn.bindings()


def connector_manifest() -> dict[str, Any]:
    return conn.manifest(_load_manifest(__package__))


def main(argv: list[str] | None = None) -> int:
    return conn.cli(argv, manifest_prose=_load_manifest(__package__))
