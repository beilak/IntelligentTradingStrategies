import importlib.util
from pathlib import Path
from typing import Annotated
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from its.authz.context import AuthContext
from its.authz.dependencies import get_auth_context, require_permissions
from its.authz.permissions import Permissions
from its.data_hub.access import NOTEBOOK_PERMISSIONS, get_data_hub_auth_context
from its.tech_system.auth.security import create_jwt_token


def client_with_data_hub_access(*, override: bool = True) -> TestClient:
    app = FastAPI()
    if override:
        app.dependency_overrides[get_auth_context] = get_data_hub_auth_context

    @app.get("/read")
    def read(
        auth: Annotated[
            AuthContext, Depends(require_permissions(Permissions.DATA_PRICES_READ))
        ],
    ) -> dict[str, object]:
        return {"email": auth.email, "permissions": auth.permissions}

    @app.post("/write")
    def write(
        auth: Annotated[
            AuthContext, Depends(require_permissions(Permissions.DATA_UPLOAD_CREATE))
        ],
    ) -> dict[str, str]:
        return {"email": auth.email}

    return TestClient(app)


def test_workspace_token_grants_only_data_reads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "token"
    path.write_text("workspace-secret\n")
    monkeypatch.setenv("DATA_HUB_TOKEN_FILE", str(path))
    client = client_with_data_hub_access()
    headers = {"Authorization": "Bearer workspace-secret"}

    response = client.get("/read", headers=headers)

    assert response.status_code == 200
    assert response.json() == {
        "email": "local-notebook@its.local",
        "permissions": list(NOTEBOOK_PERMISSIONS),
    }
    assert client.post("/write", headers=headers).status_code == 403
    assert (
        client_with_data_hub_access(override=False)
        .get("/read", headers=headers)
        .status_code
        == 401
    )


@pytest.mark.parametrize("file_state", ["unset", "missing", "empty", "invalid"])
def test_absent_workspace_credential_does_not_authorize(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, file_state: str
) -> None:
    monkeypatch.delenv("DATA_HUB_TOKEN_FILE", raising=False)
    path = tmp_path / "token"
    if file_state != "unset":
        monkeypatch.setenv("DATA_HUB_TOKEN_FILE", str(path))
    if file_state == "empty":
        path.write_text(" \n")
    if file_state == "invalid":
        path.write_bytes(b"\xff")
    client = client_with_data_hub_access()

    assert client.get("/read").status_code == 401
    assert (
        client.get(
            "/read", headers={"Authorization": "Bearer workspace-secret"}
        ).status_code
        == 401
    )


def test_wrong_workspace_credential_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "token"
    path.write_text("workspace-secret\n")
    monkeypatch.setenv("DATA_HUB_TOKEN_FILE", str(path))
    client = client_with_data_hub_access()

    assert (
        client.get(
            "/read", headers={"Authorization": "Bearer wrong-secret"}
        ).status_code
        == 401
    )


@pytest.mark.parametrize("file_exists", [False, True])
def test_user_jwt_authentication_keeps_original_permissions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, file_exists: bool
) -> None:
    path = tmp_path / "token"
    monkeypatch.setenv("DATA_HUB_TOKEN_FILE", str(path))
    if file_exists:
        path.write_text("workspace-secret")
    token, _ = create_jwt_token(
        subject=uuid4(),
        email="modeler@example.com",
        role_version=1,
        token_type="access",
        roles=["test"],
        permissions=[Permissions.DATA_UPLOAD_CREATE],
    )
    client = client_with_data_hub_access()
    headers = {"Authorization": f"Bearer {token}"}

    assert client.post("/write", headers=headers).status_code == 200
    assert client.get("/read", headers=headers).status_code == 403


def test_initializer_preserves_existing_credential(tmp_path: Path) -> None:
    script = Path(__file__).parents[2] / "infra/jupyter/init_data_hub_access.py"
    spec = importlib.util.spec_from_file_location("init_data_hub_access", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    path = tmp_path / "workspace" / "token"

    module.initialize_token(path)
    original = path.read_text()
    module.initialize_token(path)

    assert path.read_text() == original
    assert len(original.strip()) == 64
    assert path.stat().st_mode & 0o777 == 0o444
    assert list(path.parent.iterdir()) == [path]
