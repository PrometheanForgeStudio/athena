"""E2E: settings (colour mode, password change, system page). Restores the password."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import PASSWORD, Suite  # noqa: E402


def main() -> int:
    with Suite("settings") as s:
        page = s.page

        new = "e2e-new-pass-5678"

        def change(current: str, to: str) -> None:
            s.goto("/settings/account/")
            page.get_by_label("Current password").fill(current)
            page.get_by_label("New password", exact=True).fill(to)
            page.get_by_label("Confirm new password").fill(to)
            with page.expect_response(lambda r: "password" in r.url) as got:
                page.get_by_role("button", name="Change password").click()
            assert got.value.ok, f"change password: {got.value.status}"

        @s.step("dark and light mode apply and survive a reload")
        def modes() -> None:
            s.goto("/settings/appearance/")
            for mode, dark in (("Dark", True), ("Light", False)):
                page.get_by_role("button", name=mode, exact=True).click()
                page.wait_for_timeout(1_000)
                page.reload()
                page.wait_for_load_state("networkidle")
                has = page.evaluate(
                    "document.documentElement.classList.contains('dark')"
                )
                assert has is dark, f"{mode}: dark class is {has}"

        @s.step("change the password and change it back")
        def password() -> None:
            change(PASSWORD, new)
            change(new, PASSWORD)

        @s.step("the system switches render")
        def system() -> None:
            s.goto("/settings/system/")
            page.get_by_role("switch", name="Web terminal").wait_for()

        return s.result()


if __name__ == "__main__":
    sys.exit(main())
