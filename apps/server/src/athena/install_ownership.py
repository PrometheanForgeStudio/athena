"""Linux: the installed code belongs to root, only the data dir to the service user.

`sudo athena update` runs what's in `/opt/athena` as root, so only root may change it.
`service install` (which a self-update runs as root) restores that on installs from older
versions; re-running the installer also replaces the files with fresh ones.
"""

import os
import stat
import sys
from pathlib import Path

CODE_DIR = Path("/opt/athena")
GROUP_OTHER_WRITE = stat.S_IWGRP | stat.S_IWOTH


def _root_on_linux() -> bool:
    geteuid = getattr(os, "geteuid", None)
    return sys.platform.startswith("linux") and geteuid is not None and geteuid() == 0


def lock_code_dir(code_dir: Path = CODE_DIR) -> None:
    """Give `code_dir` to root and drop group/other write. Never follows a symlink.

    Does nothing unless root on Linux runs the Athena installed in that folder.
    """
    if not _root_on_linux() or not Path(sys.prefix).is_relative_to(code_dir):
        return
    for folder, subfolders, files in os.walk(code_dir):
        for name in (".", *subfolders, *files):
            path = os.path.join(folder, name)
            os.lchown(path, 0, 0)
            mode = os.lstat(path).st_mode
            if not stat.S_ISLNK(mode) and mode & GROUP_OTHER_WRITE:
                os.chmod(path, stat.S_IMODE(mode) & ~GROUP_OTHER_WRITE)


def use_root_home() -> None:
    """`sudo` may keep the caller's HOME, where uv would read settings and cached packages
    that the caller (or code running as them) can write."""
    if not _root_on_linux():
        return
    os.environ["HOME"] = "/root"
    for name in ("XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        os.environ.pop(name, None)
