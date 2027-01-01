"""E2E: cloud storage page, with or without rclone."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import Suite  # noqa: E402


def main() -> int:
    with Suite("cloud") as s:
        page = s.page

        @s.step("the cloud page shows remotes or offers to install rclone")
        def renders() -> None:
            s.goto("/cloud/")
            page.get_by_role("heading", name="Cloud", exact=True).wait_for()
            missing = page.get_by_text("Cloud storage needs rclone")
            assert missing.is_visible() == ("cloud.rclone" not in s.ready)

        return s.result()


if __name__ == "__main__":
    sys.exit(main())
