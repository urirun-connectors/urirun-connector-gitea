from __future__ import annotations

from typing import Any

import urirun
import urirun_connector_gitea.core as core


class FakeClient:
    def __init__(self) -> None:
        self.branch: dict[str, Any] | None = {"commit": {"id": "b" * 40}}
        self.pull = {"state": "open", "head": {"sha": "b" * 40}}

    def request(self, method: str, path: str, **kwargs: Any) -> tuple[int, Any, dict[str, str]]:
        if "/pulls/" in path:
            if method == "PATCH":
                self.pull["state"] = "closed"
            return 200, dict(self.pull), {}
        if "/branches/" in path:
            if method == "DELETE":
                self.branch = None
                return 204, {}, {}
            return (200, dict(self.branch), {}) if self.branch else (404, {}, {})
        raise AssertionError((method, path, kwargs))


def test_change_request_and_branch_receipts(monkeypatch: Any) -> None:
    client = FakeClient()
    monkeypatch.setattr(core, "_client", lambda: client)
    assert core.close_change_request("org", "repo", 3, "b" * 40, "plan:close")["status"] == "validated"
    assert core.delete_branch("org", "repo", "fix", "b" * 40, "plan:delete")["observed_after"] == "absent"


def test_bindings_match_manifest() -> None:
    registry = urirun.compile_registry(core.urirun_bindings())
    assert {row["uri"] for row in urirun.list_routes(registry)} == set(core.connector_manifest()["routes"])


def test_account_twin_maps_organizations_and_repositories(monkeypatch: Any) -> None:
    class TwinClient:
        def request(self, method: str, path: str, **kwargs: Any) -> tuple[int, Any, dict[str, str]]:
            if path == "/user":
                return 200, {"id": 1, "login": "tom", "full_name": "Tom"}, {}
            if path == "/user/orgs":
                return 200, [{"id": 2, "username": "subactor", "visibility": "private"}], {}
            if path == "/user/repos":
                return 200, [{"id": 3, "full_name": "subactor/core", "default_branch": "main",
                              "private": True, "owner": {"id": 2}, "has_issues": True}], {}
            raise AssertionError(path)

    monkeypatch.setattr(core, "_client", TwinClient)
    result = core.account_query_twin()
    assert result["ok"] and result["counts"] == {"scopes": 1, "repositories": 1}
    assert result["twin_fact"]["fact_quality"] == "fresh"
