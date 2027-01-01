"""E2E: package managers, read-only: every manager lists installed, updates and sources."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import Suite  # noqa: E402


def main() -> int:
    with Suite("packages") as s:
        page = s.page

        managers: list[dict] = []

        @s.step("list the package managers")
        def listing() -> None:
            r = page.request.get(f"{s.base}/api/packages")
            assert r.ok, f"GET /api/packages: {r.status}"
            managers.extend(m for m in r.json() if f"packages.{m['id']}" in s.ready)

        for manager in managers:

            @s.step(f"{manager['id']}: installed and updates load")
            def tabs(label=manager["label"]) -> None:
                s.goto("/packages/")
                page.get_by_role("tab", name=label).click()
                for tab in ("Installed", "Updates", "Search"):
                    page.get_by_role("tab", name=tab).click()
                    page.wait_for_load_state("networkidle")

        return s.result()


if __name__ == "__main__":
    sys.exit(main())
