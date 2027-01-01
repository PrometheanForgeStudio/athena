"""Check the host account's password before an action needs it (macOS `sudo`)."""

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from athena.api.elevation import host_password
from athena.auth.deps import Authed, DbSession

router = APIRouter(tags=["system"])


class HostPasswordIn(BaseModel):
    password: str = Field(min_length=1, max_length=1024, repr=False)


@router.post(
    "/system/host-password/check",
    operation_id="checkHostPassword",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        403: {"description": "The password didn't work"},
        409: {"description": "This host doesn't ask for a password"},
        429: {"description": "Too many wrong passwords"},
    },
)
async def check_host_password(
    body: HostPasswordIn, request: Request, user: Authed, db: DbSession
) -> Response:
    """Run a harmless `sudo true` with the password, so the UI can reject a typo before the
    real action. The password is used for this request only; never stored or logged.

    Only offered when some capability on this host asks for a password (`elevation:
    "password"`), and throttled per admin like a sign-in."""
    manifest = await request.app.state.capabilities.get()
    if not any(c.elevation == "password" for c in manifest.capabilities):
        raise HTTPException(status.HTTP_409_CONFLICT, "This computer doesn't ask for a password")
    await host_password(request, db, user.user.username, body.password)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
