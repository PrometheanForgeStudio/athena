"""E2E: AI assistant with no provider configured (a fresh install)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import Suite  # noqa: E402


def main() -> int:
    with Suite("assistant") as s:
        page = s.page

        @s.step("the assistant asks for a model and links to Settings")
        def setup_prompt() -> None:
            s.goto("/assistant/")
            page.get_by_text("Set up a model first").wait_for()
            page.get_by_role("button", name="Open Settings").click()
            page.wait_for_url("**/settings/ai/")

        return s.result()


if __name__ == "__main__":
    sys.exit(main())
