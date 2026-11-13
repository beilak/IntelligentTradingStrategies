"""Reset the local development admin password.

This script is intended for local development and manual testing only. It
connects to the database configured via ``DATABASE_URL`` (``.env`` by default),
creates the admin user when it is missing, and sets a known password:

    poetry run python scripts/reset_admin_password.py
    poetry run python scripts/reset_admin_password.py --email admin@example.com --password admin1234

The user is re-activated, marked as verified, and receives **all** roles from the
RBAC catalog. A dedicated ``local_dev_full_access`` role is also created and
assigned so the account has every permission in the catalog, including critical
ones that are normally spread across separate roles.
"""

from __future__ import annotations

import argparse
import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from its.db.models import AuthPermission, AuthRole, AuthRolePermission, AuthUser
from its.db.session import SessionLocal
from its.tech_system.auth.rbac_service import (
    assign_roles_to_user,
    get_effective_permission_codes,
    get_role_codes,
    seed_rbac_catalog,
    write_audit_event,
)
from its.tech_system.auth.security import hash_password, verify_password

DEFAULT_EMAIL = "admin@example.com"
DEFAULT_PASSWORD = "admin1234"
LOCAL_DEV_ROLE_CODE = "local_dev_full_access"


def ensure_local_dev_full_access_role(
    session: Session,
) -> tuple[AuthRole, list[str]]:
    """Return a local-only role that grants every permission in the catalog."""
    role = session.scalar(select(AuthRole).where(AuthRole.code == LOCAL_DEV_ROLE_CODE))
    if role is None:
        role = AuthRole(
            code=LOCAL_DEV_ROLE_CODE,
            title="Local development full access",
            description=(
                "Grants every permission from the local RBAC catalog. "
                "Created by scripts/reset_admin_password.py."
            ),
            is_system=False,
            is_assignable=False,
        )
        session.add(role)
        session.flush()

    existing_permission_ids = set(
        session.scalars(
            select(AuthRolePermission.permission_id).where(
                AuthRolePermission.role_id == role.id
            )
        )
    )
    permissions = list(
        session.scalars(select(AuthPermission).order_by(AuthPermission.code))
    )
    added_permissions: list[str] = []
    for permission in permissions:
        if permission.id in existing_permission_ids:
            continue
        session.add(AuthRolePermission(role_id=role.id, permission_id=permission.id))
        added_permissions.append(permission.code)

    return role, added_permissions


def reset_admin_password(
    *,
    email: str = DEFAULT_EMAIL,
    password: str = DEFAULT_PASSWORD,
) -> AuthUser:
    normalized_email = email.strip().lower()
    if not normalized_email:
        raise ValueError("Email must not be empty")
    if not password:
        raise ValueError("Password must not be empty")

    with SessionLocal() as session:
        seed_rbac_catalog(session)
        session.flush()

        user = session.scalar(
            select(AuthUser).where(AuthUser.email == normalized_email)
        )
        created = user is None
        if user is None:
            user = AuthUser(
                email=normalized_email,
                password_hash=hash_password(password),
            )
            session.add(user)
            session.flush()
            before = None
        else:
            before = {
                "is_active": user.is_active,
                "is_verified": user.is_verified,
                "role_version": user.role_version,
            }

        user.password_hash = hash_password(password)
        user.is_active = True
        user.is_verified = True
        user.role_version += 1

        local_role, added_permission_codes = ensure_local_dev_full_access_role(session)
        available_role_codes = list(
            session.scalars(select(AuthRole.code).order_by(AuthRole.code))
        )
        assigned_role_codes = assign_roles_to_user(
            session=session,
            user=user,
            role_codes=available_role_codes,
            assigned_by=None,
            reason="local development: full access",
        )

        write_audit_event(
            session=session,
            actor=None,
            action="auth.password.reset",
            object_type="auth_user",
            object_id=str(user.id),
            before=before,
            after={
                "email": user.email,
                "source": "scripts/reset_admin_password.py",
                "created": created,
                "roles": get_role_codes(session, user),
            },
        )
        session.commit()
        session.refresh(user)

        if not verify_password(password, user.password_hash):
            raise RuntimeError("Password verification failed after reset")

        role_codes = get_role_codes(session, user)
        permission_codes = get_effective_permission_codes(session, user)
        print(f"Password reset for {user.email} (id={user.id}, created={created})")
        print(f"Roles ({len(role_codes)}): {', '.join(role_codes) or '(none)'}")
        print(f"Permissions: {len(permission_codes)}")
        print(
            f"Full-access role: {local_role.code} "
            f"(+{len(added_permission_codes)} permissions)"
        )
        if assigned_role_codes:
            print(f"Newly assigned roles: {', '.join(assigned_role_codes)}")
        return user


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Reset the local development admin password."
    )
    parser.add_argument("--email", default=DEFAULT_EMAIL, help="Admin email")
    parser.add_argument("--password", default=DEFAULT_PASSWORD, help="New password")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        reset_admin_password(email=args.email, password=args.password)
    except Exception as exc:  # noqa: BLE001 - CLI entrypoint
        print(f"Failed to reset password: {exc}", file=sys.stderr)
        return 1
    print("Login with:")
    print(f"  email:    {args.email.strip().lower()}")
    print(f"  password: {args.password}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
