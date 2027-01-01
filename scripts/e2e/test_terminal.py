"""E2E: host terminal runs a command."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import Suite  # noqa: E402
from playwright.sync_api import expect


def main() -> int:
    with Suite("terminal") as s:
        page = s.page

        @s.step("run a command in the host terminal", needs="terminal.host")
        def run_command() -> None:
            s.goto("/terminal/")
            page.get_by_text("Connected").wait_for()
            page.get_by_role("textbox", name="Terminal input").focus()
            # Only a shell that ran it prints 42.
            windows = s.manifest.get("os") == "windows"
            page.keyboard.type(
                "echo athena-e2e-$(6*7)" if windows else "echo athena-e2e-$((6*7))"
            )
            page.keyboard.press("Enter")
            expect(page.locator(".xterm-rows")).to_contain_text(
                "athena-e2e-42", timeout=30_000
            )

        return s.result()


if __name__ == "__main__":
    sys.exit(main())
