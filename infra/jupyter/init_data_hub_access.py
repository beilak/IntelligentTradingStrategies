"""Create the local workspace credential once; never print its contents."""

import os
import secrets
import tempfile
from pathlib import Path


def initialize_token(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    staging: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as output:
            staging = Path(output.name)
            output.write(secrets.token_urlsafe(48) + "\n")
        # Only the init container mounts this volume for writing. Data Backend
        # and the unprivileged notebook user receive read-only mounts.
        staging.chmod(0o444)
        try:
            path.hardlink_to(staging)
        except FileExistsError:
            pass
    finally:
        if staging is not None:
            staging.unlink(missing_ok=True)
    if not path.read_text(encoding="utf-8").strip():
        raise RuntimeError("The Data Hub workspace credential file is empty.")


if __name__ == "__main__":
    initialize_token(
        Path(os.environ.get("DATA_HUB_TOKEN_FILE", "/run/its-data-hub/token"))
    )
