"""Read-only credentials for the shared local modeling workspace."""

import hmac
import os
from pathlib import Path
from typing import Annotated
from uuid import NAMESPACE_URL, uuid5

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials

from its.authz.context import AuthContext
from its.authz.dependencies import bearer_scheme, get_auth_context
from its.authz.permissions import Permissions

NOTEBOOK_PERMISSIONS = (
    Permissions.DATA_SOURCES_READ,
    Permissions.DATA_INSTRUMENTS_READ,
    Permissions.DATA_PRICES_READ,
    Permissions.DATA_DIVIDENDS_READ,
)


def get_data_hub_auth_context(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> AuthContext:
    """Accept the configured notebook credential in Data Hub only, or a user JWT.

    This dependency is installed only by Data Backend. Other services continue
    to require the regular user token. An absent or unreadable credential file
    disables notebook access without affecting regular authentication.
    """
    token_path = os.getenv("DATA_HUB_TOKEN_FILE")
    if token_path and credentials and credentials.scheme.lower() == "bearer":
        try:
            expected = Path(token_path).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            expected = ""
        if expected and hmac.compare_digest(
            credentials.credentials.encode("utf-8"), expected.encode("utf-8")
        ):
            return AuthContext(
                user_id=uuid5(NAMESPACE_URL, "its:local-modeling-workspace"),
                email="local-notebook@its.local",
                role_version=1,
                roles=("local_notebook",),
                permissions=NOTEBOOK_PERMISSIONS,
                env_scopes=("research",),
            )
    return get_auth_context(credentials)
