#!/usr/bin/env python3
"""Validate cake-skills against Cake's SKILL.md contract and repo rules."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import unquote

try:
    import yaml
except ImportError:  # PyYAML is documented; Ruby's stdlib YAML is a fallback.
    yaml = None


FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})(.*)$")
INLINE_LINK_RE = re.compile(
    r"!?\[(?:[^\[\]]|\[[^\[\]]*\])*\]\(\s*"
    r"(<[^>\n]*>|[^)\s]+)"
    r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^)\n]*\)))?\s*\)"
)
REFERENCE_DEF_RE = re.compile(r"^\s{0,3}\[([^\]\n]+)\]:\s*(<[^>\n]+>|\S+)", re.M)
ATX_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})(?:\s+(.*?))?\s*$")
HTML_ID_RE = re.compile(r"\bid\s*=\s*(?:\"([^\"]+)\"|'([^']+)')", re.I)
HTML_ANCHOR_NAME_RE = re.compile(r"<a\b[^>]*\bname\s*=\s*(?:\"([^\"]+)\"|'([^']+)')", re.I)


def fail(message: str) -> None:
    print(f"error: {message}", file=sys.stderr)


def parse_yaml_text(
    text: str, frontmatter_line: int = 1
) -> tuple[Any, str | None]:
    """Parse YAML with PyYAML, falling back to Ruby's stdlib Psych parser."""
    if yaml is not None:
        try:
            return yaml.safe_load(text), None
        except yaml.YAMLError as error:
            mark = getattr(error, "problem_mark", None)
            problem = getattr(error, "problem", None) or str(error)
            if mark is not None:
                line = frontmatter_line + mark.line
                return None, f"line {line}, column {mark.column + 1}: {problem}"
            return None, str(error)

    ruby = shutil.which("ruby")
    if ruby is None:
        return None, (
            "PyYAML is required (python3 -m pip install pyyaml); "
            "Ruby's stdlib YAML is also accepted as a fallback"
        )

    script = (
        "require 'yaml'; require 'json'; "
        "begin; "
        "  data = YAML.safe_load(STDIN.read); puts JSON.generate(data); "
        f"rescue Psych::SyntaxError => e; "
        f"  warn \"line #{{{frontmatter_line} + [e.line - 1, 0].max}}, "
        "column #{e.column}: #{e.problem}\"; exit 2; "
        "rescue StandardError => e; "
        "  warn e.message; exit 2; "
        "end"
    )
    completed = subprocess.run(
        [ruby, "-e", script],
        input=text,
        text=True,
        capture_output=True,
    )
    if completed.returncode != 0:
        return None, (completed.stderr.strip() or "YAML parse failed")
    try:
        return json.loads(completed.stdout), None
    except json.JSONDecodeError as error:
        return None, f"YAML parser returned invalid JSON: {error}"


def split_frontmatter(text: str) -> tuple[str, int] | tuple[None, str]:
    """Extract YAML between the first two `---` lines, matching Cake's reader."""
    lines = text.splitlines()
    index = 0
    while index < len(lines) and lines[index].strip() == "":
        index += 1
    if index >= len(lines) or lines[index].strip() != "---":
        return None, "SKILL.md missing YAML frontmatter (expected '---' at start)"

    yaml_start = index + 1
    end = yaml_start
    while end < len(lines) and lines[end].rstrip() != "---":
        end += 1
    if end >= len(lines):
        return None, "SKILL.md frontmatter not closed (expected closing '---')"

    # Cake strips the trailing newline before parsing, as does "\n".join().
    return "\n".join(lines[yaml_start:end]), yaml_start + 1


def strip_markdown_code(text: str) -> str:
    """Blank fenced and inline code so examples are not treated as links."""
    fenced: list[str] = []
    fence_marker: str | None = None
    for line in text.splitlines():
        match = FENCE_RE.match(line)
        if fence_marker is None:
            if match:
                fence_marker = match.group(1)
                fenced.append("")
                continue
            fenced.append(line)
        else:
            if (
                match
                and match.group(1)[0] == fence_marker[0]
                and len(match.group(1)) >= len(fence_marker)
                and match.group(2).strip() == ""
            ):
                fence_marker = None
            fenced.append("")

    cleaned = "\n".join(fenced)
    cleaned = re.sub(
        r"(`+)([^`\n]*?)\1",
        lambda match: " " * len(match.group(0)),
        cleaned,
    )
    cleaned = re.sub(
        r"<!--.*?-->",
        lambda match: re.sub(r"[^\n]", " ", match.group(0)),
        cleaned,
        flags=re.S,
    )
    return cleaned


def extract_link_targets(text: str) -> list[str]:
    cleaned = strip_markdown_code(text)
    targets = [match.group(1) for match in INLINE_LINK_RE.finditer(cleaned)]
    targets.extend(match.group(2) for match in REFERENCE_DEF_RE.finditer(cleaned))
    return targets


def slugify_heading(heading: str) -> str:
    """Approximate GitHub's heading slug for anchor checks."""
    text = re.sub(r"<[^>]+>", "", heading)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = text.strip().lower()
    output: list[str] = []
    for character in text:
        if character.isspace():
            output.append("-")
        elif character in "-_" or character.isalnum():
            output.append(character)
        elif unicodedata.category(character)[0] in {"L", "M", "N"}:
            output.append(character)
    return "".join(output)


def anchors_for(path: Path, cache: dict[Path, set[str]]) -> set[str]:
    key = path.resolve()
    if key in cache:
        return cache[key]

    anchors: set[str] = set()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        cache[key] = anchors
        return anchors

    lines = text.splitlines()
    index = 0
    while index < len(lines) and lines[index].strip() == "":
        index += 1
    if index < len(lines) and lines[index].strip() == "---":
        index += 1
        while index < len(lines) and lines[index].rstrip() != "---":
            index += 1
        if index < len(lines):
            index += 1

    fences: str | None = None
    slug_counts: dict[str, int] = {}
    for line in lines[index:]:
        fence_match = FENCE_RE.match(line)
        if fences is not None:
            if (
                fence_match
                and fence_match.group(1)[0] == fences[0]
                and len(fence_match.group(1)) >= len(fences)
                and fence_match.group(2).strip() == ""
            ):
                fences = None
            continue
        if fence_match:
            fences = fence_match.group(1)
            continue

        for match in HTML_ID_RE.finditer(line):
            anchors.add(match.group(1) or match.group(2))
        for match in HTML_ANCHOR_NAME_RE.finditer(line):
            anchors.add(match.group(1) or match.group(2))

        heading_match = ATX_HEADING_RE.match(line)
        if heading_match:
            heading = heading_match.group(2) or ""
            heading = re.sub(r"\s+#+\s*$", "", heading).strip()
            base = slugify_heading(heading)
            if base:
                count = slug_counts.get(base, 0)
                slug = base if count == 0 else f"{base}-{count}"
                slug_counts[base] = count + 1
                anchors.add(slug)

    cache[key] = anchors
    return anchors


def is_relative_to(path: Path, root: Path) -> bool:
    try:
        return path.is_relative_to(root)
    except AttributeError:  # Python < 3.9
        return path == root or str(path).startswith(str(root) + os.sep)


def check_links(
    markdown_path: Path,
    skill_root: Path,
    repo_root: Path,
    anchor_cache: dict[Path, set[str]],
) -> list[str]:
    display = markdown_path.relative_to(repo_root).as_posix()
    try:
        text = markdown_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return [f"{display}: cannot read markdown file: {error}"]

    problems: list[str] = []
    resolved_root = skill_root.resolve()
    for raw_target in extract_link_targets(text):
        target = raw_target.strip()
        if target.startswith("<") and target.endswith(">"):
            target = target[1:-1].strip()
        if not target:
            continue
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", target) or target.startswith("//"):
            continue

        path_part, has_fragment, fragment = target.partition("#")
        path_part = path_part.split("?", 1)[0]

        if path_part == "":
            target_path = markdown_path
        else:
            decoded_path = unquote(path_part)
            if decoded_path.startswith("/"):
                problems.append(
                    f"{display}: absolute link is not self-contained: {raw_target}"
                )
                continue
            candidate = (markdown_path.parent / decoded_path).resolve()
            if not is_relative_to(candidate, resolved_root):
                problems.append(
                    f"{display}: link escapes the skill directory: {raw_target}"
                )
                continue
            if not candidate.exists():
                problems.append(f"{display}: broken relative link: {raw_target}")
                continue
            target_path = candidate

        if has_fragment and fragment:
            decoded_fragment = unquote(fragment)
            if (
                decoded_fragment
                and target_path.is_file()
                and target_path.suffix.lower() in {".md", ".markdown"}
            ):
                anchors = anchors_for(target_path, anchor_cache)
                if decoded_fragment not in anchors:
                    problems.append(
                        f"{display}: link anchor not found: {raw_target}"
                    )

    return problems


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    skills_dir = repo_root / "skills"
    try:
        description_budget = int(os.environ.get("DESCRIPTION_BUDGET", "400"))
    except ValueError:
        fail("DESCRIPTION_BUDGET must be a positive integer")
        return 2
    if description_budget <= 0:
        fail("DESCRIPTION_BUDGET must be a positive integer")
        return 2

    if not skills_dir.is_dir():
        fail(f"no skills found under {skills_dir}")
        return 1

    skill_files = sorted(
        path for path in skills_dir.glob("*/SKILL.md") if path.is_file()
    )
    if not skill_files:
        fail(f"no skills found under {skills_dir}")
        return 1

    failures = 0
    anchor_cache: dict[Path, set[str]] = {}

    for skill_md in skill_files:
        skill_dir = skill_md.parent
        skill_name = skill_dir.name
        rel = skill_md.relative_to(repo_root).as_posix()
        failures_before = failures

        try:
            content = skill_md.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            fail(f"{rel}: cannot read SKILL.md: {error}")
            failures += 1
            continue

        yaml_text, yaml_info = split_frontmatter(content)
        if yaml_text is None:
            fail(f"{rel}: {yaml_info}")
            failures += 1
            continue

        data, yaml_error = parse_yaml_text(yaml_text, yaml_info)
        if yaml_error is not None:
            fail(f"{rel}: frontmatter is not valid YAML: {yaml_error}")
            failures += 1
            continue
        if not isinstance(data, dict):
            fail(f"{rel}: frontmatter must be a YAML mapping")
            failures += 1
            continue

        raw_name = data.get("name")
        raw_description = data.get("description")
        name = raw_name.rstrip() if isinstance(raw_name, str) else None
        description = (
            raw_description.rstrip() if isinstance(raw_description, str) else None
        )

        if raw_name is None:
            fail(f"{rel}: frontmatter is missing 'name'")
            failures += 1
        elif not isinstance(raw_name, str):
            fail(f"{rel}: frontmatter 'name' must be a string")
            failures += 1
        elif not name:
            fail(f"{rel}: frontmatter 'name' is empty")
            failures += 1

        if raw_description is None:
            fail(f"{rel}: frontmatter is missing 'description'")
            failures += 1
        elif not isinstance(raw_description, str):
            fail(f"{rel}: frontmatter 'description' must be a string")
            failures += 1
        elif not description:
            fail(f"{rel}: frontmatter 'description' is empty")
            failures += 1

        if name and name != skill_name:
            fail(
                f"{rel}: frontmatter name '{name}' must match directory '{skill_name}'"
            )
            failures += 1

        if description:
            length = len(description)
            if length > description_budget:
                fail(
                    f"{rel}: description is {length} characters "
                    f"(budget {description_budget})"
                )
                failures += 1

        markdown_files = sorted(skill_dir.rglob("*.md"))
        for markdown_path in markdown_files:
            for problem in check_links(
                markdown_path, skill_dir, repo_root, anchor_cache
            ):
                fail(problem)
                failures += 1

        if failures == failures_before:
            print(f"ok: {rel}")

    if failures:
        print(f"\n{failures} problem(s) found.", file=sys.stderr)
        return 1
    print("\nAll skills valid.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
