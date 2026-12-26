"""Build an isolated Cake workspace containing only this repository's skills.

User-level skills and settings must never affect repository validation. Every
Cake command this helper runs sees a fresh HOME, XDG config/cache/data roots,
and CAKE_DATA_DIR, with the repository's skills copied into the temporary
workspace's project `.agents/skills/` directory as real directories.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = REPO_ROOT / "skills"


def skill_names() -> list[str]:
    """Return this repository's skill directory names, sorted."""
    if not SKILLS_DIR.is_dir():
        return []
    return sorted(
        entry.name
        for entry in SKILLS_DIR.iterdir()
        if entry.is_dir() and (entry / "SKILL.md").is_file()
    )


@contextmanager
def isolated_skill_workspace() -> Iterator[tuple[Path, dict[str, str]]]:
    """Yield (working_directory, environment) isolated from user state."""
    with tempfile.TemporaryDirectory(prefix="cake-skills-") as temporary:
        root = Path(temporary)
        home = root / "home"
        config = root / "config"
        data = root / "data"
        xdg_cache = root / "xdg-cache"
        xdg_data = root / "xdg-data"
        work = root / "work"
        project_skills = work / ".agents" / "skills"

        for directory in (home, config, data, xdg_cache, xdg_data, project_skills):
            directory.mkdir(parents=True, exist_ok=True)

        for name in skill_names():
            shutil.copytree(SKILLS_DIR / name, project_skills / name)

        env = os.environ.copy()
        env["HOME"] = str(home)
        env["XDG_CONFIG_HOME"] = str(config)
        env["XDG_CACHE_HOME"] = str(xdg_cache)
        env["XDG_DATA_HOME"] = str(xdg_data)
        for key in list(env):
            if key.startswith("CAKE_"):
                env.pop(key)
        env["CAKE_DATA_DIR"] = str(data)

        yield work, env
