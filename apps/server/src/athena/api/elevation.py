"""The one place a host password sent to the API is checked (Linux and macOS `sudo`).

Every route that takes the password goes through `host_password`, so wrong guesses share
one counter and nothing starts with a password that doesn't work.
"""

import asyncio

from fastapi import HTTPException, Request, status
from sqlmodel import Session

from athena import audit
from athena.api.files import _fail
from athena.auth.service import LoginThrottle
from athena.files.netshare import Elevation, ElevationDenied, run_command, with_elevation
from athena.files.paths import FileError


async def host_password(
    request: Request, db: Session, username: str, password: str | None
) -> Elevation:
    """The checked `sudo` elevation for this request. 403 without a working password, 429
    after too many wrong ones. The password is never stored, logged or audited."""
    if not password:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Enter your computer's password to continue")
    elevation = Elevation("sudo", password)
    throttle: LoginThrottle = request.app.state.host_password_throttle
    # One at a time, or parallel requests would all pass the throttle before any fails.
    async with request.app.state.host_password_lock:
        if wait := throttle.retry_after(username):
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                f"Too many wrong passwords. Try again in {wait} seconds.",
                headers={"Retry-After": str(wait)},
            )
        try:
            await asyncio.to_thread(
                with_elevation(elevation, lambda: run_command(["true"], "check the password"))
            )
        except ElevationDenied as exc:
            throttle.fail(username)
            audit.record(db, username, "host_password.check", "refused")
            raise _fail(exc) from exc
        except FileError as exc:
            raise _fail(exc) from exc
        throttle.reset(username)
    return elevation
