"""E2E: share links. Makes a file, shares it, opens the link signed out."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import Suite  # noqa: E402


def main() -> int:
    with Suite("shares") as s:
        page = s.page

        name = "athena-test-share.txt"
        source = s.out / name
        source.write_text("shared by the e2e test\n")
        links: list[str] = []

        def visit(url: str, text: str) -> None:
            visitor = s.browser.new_context()
            vpage = visitor.new_page()
            vpage.goto(url)
            vpage.get_by_text(text).first.wait_for()
            visitor.close()

        @s.step("create a read link from a file's menu", needs="files")
        def create() -> None:
            s.goto("/files/")
            page.locator("input[type=file]").first.set_input_files(source)
            page.get_by_role("button", name=f"Actions for {name}", exact=True).click()
            page.get_by_role("menuitem", name="Share").click()
            with page.expect_response(
                lambda r: r.request.method == "POST" and "shares" in r.url
            ) as got:
                page.get_by_role("button", name="Create link").click()
            assert got.value.ok, f"create link: {got.value.status}"
            body = got.value.json()
            links.append(f"{s.base}/s/{body['token']}")
            page.get_by_text("Link created").first.wait_for()

        @s.step("a signed-out visitor sees the shared file", needs="files")
        def visitor_sees() -> None:
            visit(links[0], name)

        @s.step("an unknown link is refused", needs="files")
        def unknown() -> None:
            visit(f"{s.base}/s/does-not-exist", "This link doesn't work")

        return s.result()


if __name__ == "__main__":
    sys.exit(main())
