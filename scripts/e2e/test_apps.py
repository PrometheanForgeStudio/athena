"""E2E: a custom compose app: deploy, stop, start, remove. Needs a container runtime."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import Suite  # noqa: E402
from playwright.sync_api import Error as PlaywrightError

COMPOSE = """services:
  web:
    image: nginx:1.29-alpine
    ports:
      - "18090:80"
"""


def main() -> int:
    with Suite("apps") as s:
        page = s.page

        name = "athena-test-e2e-app"

        def menu(item: str) -> None:
            s.goto("/apps/")
            page.get_by_role("button", name=f"Actions for {name}").click()
            page.get_by_role("menuitem", name=item).click()

        def reachable() -> bool:
            try:
                return page.request.get("http://127.0.0.1:18090", timeout=2_000).ok
            except PlaywrightError:  # refused while the app starts or after it stops
                return False

        def wait_status(running: bool) -> None:
            for _ in range(60):
                if reachable() is running:
                    return
                page.wait_for_timeout(1_000)
            raise AssertionError(
                f"app did not become {'reachable' if running else 'unreachable'}"
            )

        # A Windows runner's Docker runs Windows containers, which can't pull Linux images
        # (Athena still reports `containers` as ready there).
        if s.manifest.get("os") == "windows":
            print("    SKIPPED: Linux app images don't run on this runner")
            return s.result()

        @s.step("deploy a custom compose app", needs="containers")
        def deploy() -> None:
            s.goto("/apps/new/")
            page.locator("#app-name").fill(name)
            page.get_by_role("tab", name="Raw YAML").click()
            page.get_by_role("textbox", name="compose.yaml").fill(COMPOSE)
            page.get_by_role("button", name="Validate").click()
            page.get_by_text("The compose file is valid").wait_for()
            page.get_by_role("button", name="Deploy").click()
            page.wait_for_url(f"**/apps/view/?name={name}", timeout=180_000)
            wait_status(True)

        @s.step("stop and start it", needs="containers")
        def stop_start() -> None:
            menu("Stop")
            wait_status(False)
            menu("Start")
            wait_status(True)

        @s.step("remove it", needs="containers")
        def remove() -> None:
            menu("Remove")
            page.get_by_role("alertdialog").get_by_role("button", name="Remove").click()
            wait_status(False)

        return s.result()


if __name__ == "__main__":
    sys.exit(main())
