"""E2E: file manager (new folder, upload, edit, rename, copy, trash). Works in My files."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import Suite  # noqa: E402
from playwright.sync_api import expect


def main() -> int:
    with Suite("files") as s:
        page = s.page

        folder, name, renamed = (
            "athena-test-folder",
            "athena-test.txt",
            "athena-test-renamed.txt",
        )
        source = s.out / name
        source.write_text("first line\n")

        def entry(text: str):
            return page.get_by_role("button", name=f"Actions for {text}", exact=True)

        def fill_name(value: str) -> None:
            box = page.get_by_role("dialog").get_by_label("Name")
            # The dialog focuses the box and selects the stem itself: filling before that
            # left the old extension behind ("x.txt.txt").
            expect(box).to_be_focused()
            box.fill(value)
            expect(box).to_have_value(value)

        def menu(text: str, item: str) -> None:
            entry(text).click()
            page.get_by_role("menuitem", name=item).click()

        @s.step("create a folder", needs="files")
        def create_folder() -> None:
            s.goto("/files/")
            page.get_by_role("button", name="New folder").click()
            fill_name(folder)
            page.get_by_role("dialog").get_by_role("button", name="Create").click()
            entry(folder).wait_for()

        @s.step("upload a file", needs="files")
        def upload() -> None:
            page.locator("input[type=file]").first.set_input_files(source)
            entry(name).wait_for()

        @s.step("edit the file and read it back", needs="files")
        def edit() -> None:
            page.get_by_text(name, exact=True).first.click()
            editor = page.get_by_role("textbox", name=f"Contents of {name}")
            editor.fill("athena-test-marker")
            page.get_by_role("button", name="Save").click()
            page.get_by_text(f"Saved {name}").first.wait_for()
            s.goto("/files/")
            page.get_by_text(name, exact=True).first.click()
            page.get_by_text("athena-test-marker").wait_for()

        @s.step("rename the file", needs="files")
        def rename() -> None:
            s.goto("/files/")
            menu(name, "Rename")
            fill_name(renamed)
            page.get_by_role("dialog").get_by_role("button", name="Rename").click()
            entry(renamed).wait_for()

        @s.step("copy the file into the folder", needs="files")
        def copy() -> None:
            menu(renamed, "Copy to")
            dialog = page.get_by_role("dialog")
            dialog.get_by_role("button", name=folder).click()
            dialog.get_by_role("button", name="Copy here").click()
            dialog.wait_for(state="hidden")
            page.get_by_text(folder, exact=True).first.click()
            entry(renamed).wait_for()

        @s.step("delete the file to the trash", needs="files")
        def delete() -> None:
            s.goto("/files/")
            menu(renamed, "Delete")
            page.get_by_role("alertdialog").get_by_role(
                "button", name="Delete", exact=True
            ).click()
            entry(renamed).wait_for(state="detached")

        return s.result()


if __name__ == "__main__":
    sys.exit(main())
