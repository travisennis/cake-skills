#!/usr/bin/env python3
"""Optional compatibility checks for embedded jq filters and Cake's surface.

The check is intentionally optional: a missing `jq` or `cake` is reported as a
skip instead of a failure, so the script is safe to run where Cake is not
installed. When a tool is present, its findings are failures.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cake_fixture import REPO_ROOT, isolated_skill_workspace  # noqa: E402

FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})(.*)$")
SHELL_LANGUAGES = {"", "bash", "sh", "shell", "zsh", "console"}
SHELL_META = set("|;&()<>")
JQ_KEYWORDS = {
    "if",
    "then",
    "elif",
    "else",
    "while",
    "until",
    "do",
    "!",
    "time",
    "command",
    "exec",
}


def read_shell_word(
    text: str, pos: int, nested: list[tuple[int, str]] | None = None
) -> tuple[str, int]:
    """Read one shell word, unquoting it and collecting nested substitutions."""
    buffer: list[str] = []
    length = len(text)
    while pos < length:
        character = text[pos]
        if character in " \t\r\n" or character in SHELL_META:
            break
        if character == "'":
            pos += 1
            while pos < length and text[pos] != "'":
                buffer.append(text[pos])
                pos += 1
            if pos < length:
                pos += 1
            continue
        if character == '"':
            pos += 1
            while pos < length and text[pos] != '"':
                inner = text[pos]
                if inner == "\\" and pos + 1 < length:
                    following = text[pos + 1]
                    if following in '"\\$`':
                        buffer.append(following)
                        pos += 2
                        continue
                    if following == "\n":
                        pos += 2
                        continue
                    buffer.append("\\")
                    buffer.append(following)
                    pos += 2
                    continue
                if inner == "$" and pos + 1 < length and text[pos + 1] == "(":
                    end, substitutions = scan_shell(text, pos + 2, True)
                    if nested is not None:
                        nested.extend(substitutions)
                    buffer.append(text[pos:end])
                    pos = end
                    continue
                buffer.append(inner)
                pos += 1
            if pos < length:
                pos += 1
            continue
        if character == "$" and pos + 1 < length and text[pos + 1] == "(":
            end, substitutions = scan_shell(text, pos + 2, True)
            if nested is not None:
                nested.extend(substitutions)
            buffer.append(text[pos:end])
            pos = end
            continue
        if character == "\\" and pos + 1 < length:
            following = text[pos + 1]
            if following == "\n":
                pos += 2
                continue
            buffer.append(following)
            pos += 2
            continue
        buffer.append(character)
        pos += 1
    return "".join(buffer), pos


def scan_double_quote(
    text: str, pos: int, nested: list[tuple[int, str]]
) -> int:
    """Scan double-quoted text, finding command substitutions inside it."""
    length = len(text)
    while pos < length:
        character = text[pos]
        if character == "\\" and pos + 1 < length:
            pos += 2
            continue
        if character == '"':
            return pos + 1
        if character == "$" and pos + 1 < length and text[pos + 1] == "(":
            end, substitutions = scan_shell(text, pos + 2, True)
            nested.extend(substitutions)
            pos = end
            continue
        pos += 1
    return pos


def skip_inline_argument(text: str, pos: int) -> tuple[int, str | None]:
    length = len(text)
    while pos < length:
        if text[pos] in " \t\r":
            pos += 1
        elif text[pos] == "\\" and pos + 1 < length and text[pos + 1] == "\n":
            pos += 2
        else:
            break
    if pos >= length or text[pos] in "\n|;&()<>`":
        return pos, None
    word, pos = read_shell_word(text, pos)
    return pos, word


def parse_jq_program(text: str, pos: int) -> tuple[str | None, int]:
    """Read jq's options from `pos` and return its inline filter, if any."""
    length = len(text)
    one_argument = {"--indent", "-L"}
    two_arguments = {"--arg", "--argjson", "--argfile", "--slurpfile", "--rawfile"}

    while pos < length:
        while pos < length:
            if text[pos] in " \t\r":
                pos += 1
            elif text[pos] == "\\" and pos + 1 < length and text[pos + 1] == "\n":
                pos += 2
            else:
                break
        if pos >= length or text[pos] in "\n|;&()<>`":
            return None, pos

        word, next_pos = read_shell_word(text, pos)
        if word == "--":
            pos, _ = skip_inline_argument(text, next_pos)
            if pos >= length or text[pos] in "\n|;&()<>`":
                return None, pos
            program, end = read_shell_word(text, pos)
            return (program or None), end
        if word.startswith("--"):
            name = word.split("=", 1)[0]
            if name == "--from-file":
                pos, _ = skip_inline_argument(text, next_pos)
                return None, pos
            if name in two_arguments:
                pos, _ = skip_inline_argument(text, next_pos)
                pos, _ = skip_inline_argument(text, pos)
                continue
            if name in one_argument:
                pos, _ = skip_inline_argument(text, next_pos)
                continue
            pos = next_pos
            continue
        if word.startswith("-") and word != "-":
            chars = word[1:]
            saw_from_file = False
            index = 0
            while index < len(chars):
                option = chars[index]
                if option == "f":
                    saw_from_file = True
                    if index == len(chars) - 1:
                        next_pos, _ = skip_inline_argument(text, next_pos)
                elif option == "L" and index == len(chars) - 1:
                    next_pos, _ = skip_inline_argument(text, next_pos)
                index += 1
            if saw_from_file:
                return None, next_pos
            pos = next_pos
            continue
        return word, next_pos

    return None, pos


def scan_shell(
    text: str, start: int = 0, stop_at_close_paren: bool = False
) -> tuple[int, list[tuple[int, str]]]:
    """Find jq invocations in shell code, returning (end, [(offset, filter)])."""
    results: list[tuple[int, str]] = []
    pos = start
    length = len(text)
    command_start = True
    paren_depth = 0

    while pos < length:
        character = text[pos]
        if character in " \t\r":
            pos += 1
            continue
        if character == "\n":
            pos += 1
            command_start = True
            continue
        if character == "\\" and pos + 1 < length and text[pos + 1] == "\n":
            pos += 2
            continue
        if character == "#":
            while pos < length and text[pos] != "\n":
                pos += 1
            continue
        if character == "'":
            pos += 1
            while pos < length and text[pos] != "'":
                pos += 1
            if pos < length:
                pos += 1
            command_start = False
            continue
        if character == '"':
            pos = scan_double_quote(text, pos + 1, results)
            command_start = False
            continue
        if character == "$" and pos + 1 < length and text[pos + 1] == "(":
            end, substitutions = scan_shell(text, pos + 2, True)
            results.extend(substitutions)
            pos = end
            command_start = False
            continue
        if character == "`":
            end = text.find("`", pos + 1)
            pos = length if end < 0 else end + 1
            command_start = False
            continue
        if character == "(":
            if stop_at_close_paren:
                paren_depth += 1
            pos += 1
            command_start = True
            continue
        if character == ")":
            if stop_at_close_paren and paren_depth == 0:
                return pos + 1, results
            if stop_at_close_paren:
                paren_depth -= 1
            pos += 1
            command_start = True
            continue
        if character in "|&;":
            if character in "|&" and pos + 1 < length and text[pos + 1] == character:
                pos += 2
            else:
                pos += 1
            command_start = True
            continue
        if character in "<>":
            pos += 1
            continue

        word_start = pos
        word, pos = read_shell_word(text, pos, results)
        if command_start:
            if word in JQ_KEYWORDS:
                command_start = True
                continue
            if word.rsplit("/", 1)[-1] == "jq":
                program, pos = parse_jq_program(text, pos)
                if program is not None:
                    results.append((word_start, program))
                command_start = False
                continue
            if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", word):
                command_start = True
                continue
        command_start = False

    return pos, results


def extract_jq_filters() -> list[tuple[str, int, str]]:
    """Return (relative_file, line, filter) for jq commands in skill Markdown."""
    findings: list[tuple[str, int, str]] = []
    for markdown_path in sorted((REPO_ROOT / "skills").rglob("*.md")):
        display = markdown_path.relative_to(REPO_ROOT).as_posix()
        lines = markdown_path.read_text(encoding="utf-8").splitlines()
        fence_marker: str | None = None
        fence_language = ""
        block: list[str] = []
        block_start_line = 0
        for line_number, line in enumerate(lines, 1):
            match = FENCE_RE.match(line)
            if fence_marker is None:
                if match:
                    fence_marker = match.group(1)
                    info = match.group(2).strip().split()
                    fence_language = info[0].lower() if info else ""
                    block = []
                    block_start_line = line_number + 1
                continue
            if (
                match
                and match.group(1)[0] == fence_marker[0]
                and len(match.group(1)) >= len(fence_marker)
                and match.group(2).strip() == ""
            ):
                if fence_language in SHELL_LANGUAGES:
                    block_text = "\n".join(block)
                    _, found = scan_shell(block_text)
                    for offset, program in found:
                        report_line = block_start_line + block_text.count(
                            "\n", 0, offset
                        )
                        findings.append((display, report_line, program))
                fence_marker = None
                continue
            block.append(line)
    return findings


def strip_jq_variables(stderr: str) -> list[str]:
    return [
        match.group(1)
        for match in re.finditer(
            r"\$([A-Za-z_][A-Za-z0-9_]*) is not defined", stderr
        )
    ]


def check_jq_filters(jq: str, failures: list[str]) -> int:
    filters = extract_jq_filters()
    if not filters:
        print("ok: jq: no embedded jq filters found")
        return 0

    failures_before = len(failures)
    compiled = 0
    for display, line, program in filters:
        if not program.strip():
            continue
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", suffix=".jq", delete=False
        ) as handle:
            handle.write(program)
            filter_path = handle.name
        try:
            arguments: list[str] = []
            supplied_variables: set[str] = set()
            error: str | None = None
            for _ in range(32):
                completed = subprocess.run(
                    [jq, "-n", *arguments, "-f", filter_path],
                    stdin=subprocess.DEVNULL,
                    text=True,
                    capture_output=True,
                    timeout=10,
                )
                stderr = completed.stderr or ""
                missing = [
                    name
                    for name in strip_jq_variables(stderr)
                    if name not in supplied_variables and name not in {"ENV", "__loc__"}
                ]
                if missing:
                    for name in missing:
                        supplied_variables.add(name)
                        arguments.extend(["--arg", name, "null"])
                    continue
                if (
                    "at <top-level>" in stderr
                    or "syntax error" in stderr
                    or "compile error" in stderr
                ):
                    error = stderr.strip() or f"jq exited {completed.returncode}"
                break
            if error is not None:
                failures.append(f"{display}:{line}: jq filter does not compile: {error}")
            else:
                compiled += 1
        except subprocess.TimeoutExpired:
            failures.append(f"{display}:{line}: jq filter compilation timed out")
        finally:
            Path(filter_path).unlink(missing_ok=True)

    if len(failures) == failures_before:
        print(f"ok: jq: checked {compiled} embedded filter(s)")
    else:
        print(
            f"jq: checked {compiled} embedded filter(s); "
            f"{len(failures) - failures_before} failed",
            file=sys.stderr,
        )
    return compiled


def help_has_command(help_text: str, name: str) -> bool:
    return re.search(
        rf"(?m)^\s{{2,}}{re.escape(name)}(?:\s{{2,}}|$)", help_text
    ) is not None


def help_has_flag(help_text: str, flag: str) -> bool:
    return re.search(
        rf"(?<![\w-]){re.escape(flag)}(?![\w-])", help_text
    ) is not None


def require_fields(
    label: str,
    payload: Any,
    expected: set[str],
    failures: list[str],
) -> None:
    if not isinstance(payload, dict):
        failures.append(f"{label} is not an object")
        return
    missing = sorted(expected.difference(payload.keys()))
    if missing:
        failures.append(f"{label} is missing fields: {', '.join(missing)}")


def run_cake(
    cake: str,
    arguments: list[str],
    cwd: Path,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [cake, *arguments],
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
    )


def parse_document(
    label: str, completed: subprocess.CompletedProcess[str], failures: list[str]
) -> dict[str, Any] | None:
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        failures.append(
            f"{label} exited {completed.returncode}"
            + (f": {detail}" if detail else "")
        )
        return None
    try:
        document = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        failures.append(f"{label} did not emit valid JSON: {error}")
        return None
    if not isinstance(document, dict):
        failures.append(f"{label} did not emit a JSON object")
        return None
    return document


def check_debug_skills_document(
    cake: str, work: Path, env: dict[str, str], failures: list[str]
) -> None:
    document = parse_document(
        "cake debug skills --json",
        run_cake(cake, ["debug", "skills", "--json"], work, env),
        failures,
    )
    if document is None:
        return
    require_fields(
        "debug skills document",
        document,
        {"schema_version", "command", "status", "summary", "checks", "data"},
        failures,
    )
    if document.get("schema_version") != 1:
        failures.append(
            f"debug skills schema_version is {document.get('schema_version')!r}"
        )
    if document.get("command") != "debug skills":
        failures.append(f"debug skills command field is {document.get('command')!r}")
    summary = document.get("summary")
    require_fields(
        "debug skills summary",
        summary,
        {
            "count",
            "catalog_budget",
            "description_budget",
            "rendered_bytes",
            "rendered_characters",
            "estimated_tokens",
            "catalog_over_budget",
            "catalog_over_budget_characters",
            "descriptions_over_budget",
            "descriptions_shortened",
            "omitted_count",
            "omitted_skills",
        },
        failures,
    )
    data = document.get("data")
    require_fields(
        "debug skills data", data, {"skills", "project_trust"}, failures
    )
    if isinstance(data, dict):
        skills = data.get("skills")
        if not isinstance(skills, list):
            failures.append("debug skills data.skills is not an array")
        elif skills:
            if not isinstance(skills[0], dict):
                failures.append("debug skills data.skills contains a non-object row")
            else:
                require_fields(
                    "debug skills row",
                    skills[0],
                    {
                        "name",
                        "description",
                        "scope",
                        "location",
                        "base_directory",
                        "description_characters",
                        "description_over_budget",
                        "in_prompt",
                    },
                    failures,
                )
        require_fields(
            "debug skills project_trust",
            data.get("project_trust"),
            {"state", "authority", "changes"},
            failures,
        )


def check_debug_config_document(
    cake: str, work: Path, env: dict[str, str], failures: list[str]
) -> None:
    document = parse_document(
        "cake debug config --json",
        run_cake(cake, ["debug", "config", "--json"], work, env),
        failures,
    )
    if document is None:
        return
    require_fields(
        "debug config document",
        document,
        {"schema_version", "command", "status", "summary", "checks", "data"},
        failures,
    )
    if document.get("schema_version") != 1:
        failures.append(
            f"debug config schema_version is {document.get('schema_version')!r}"
        )
    if document.get("command") != "debug config":
        failures.append(f"debug config command field is {document.get('command')!r}")
    require_fields(
        "debug config summary",
        document.get("summary"),
        {
            "profile",
            "model",
            "model_configured",
            "credential_present",
            "policy",
            "policy_source",
            "sandbox_enforced",
            "settings_source_count",
            "skill_count",
            "filtered_skill_count",
            "hook_source_count",
            "hook_group_count",
            "toolbox_directory_count",
            "toolbox_candidate_count",
            "builtin_tool_count",
            "warning_count",
        },
        failures,
    )
    data = document.get("data")
    require_fields(
        "debug config data",
        data,
        {
            "working_directory",
            "profile",
            "model",
            "settings_sources",
            "settings",
            "system_prompt",
            "project_trust",
            "grants",
            "tools",
            "skills",
            "hooks",
            "toolbox",
        },
        failures,
    )
    if not isinstance(data, dict):
        return
    settings = data.get("settings")
    require_fields(
        "debug config data.settings",
        settings,
        {
            "directories",
            "sandbox",
            "skills",
            "tools_enabled",
            "limits",
            "images",
            "compaction",
            "judge",
        },
        failures,
    )
    if isinstance(settings, dict):
        require_fields(
            "debug config data.settings.skills",
            settings.get("skills"),
            {
                "disabled",
                "only",
                "path",
                "catalog_budget",
                "description_budget",
                "resolved_paths",
            },
            failures,
        )
        require_fields(
            "debug config data.settings.compaction",
            settings.get("compaction"),
            {
                "enabled",
                "strategy",
                "soft_tokens",
                "soft_percent",
                "mid_task_tokens",
                "mid_task_percent",
                "threshold_percent",
                "trigger_tokens",
                "keep_recent_tokens",
                "summary_tokens",
                "summary_timeout_secs",
                "summarizer_model",
                "summarizer_profile",
                "summarizer_reasoning_effort",
                "summary_instructions_file",
                "effective",
                "validation_error",
            },
            failures,
        )
    skills = data.get("skills")
    require_fields(
        "debug config data.skills",
        skills,
        {"selection", "reason", "selected", "filtered", "diagnostics"},
        failures,
    )
    if isinstance(skills, dict):
        selected = skills.get("selected")
        if isinstance(selected, list) and selected:
            require_fields(
                "debug config selected skill row",
                selected[0],
                {"name", "scope", "location", "base_directory"},
                failures,
            )
    require_fields(
        "debug config data.project_trust",
        data.get("project_trust"),
        {"state", "mode", "one_run", "authority", "changes"},
        failures,
    )


def check_cake_surface(cake: str, failures: list[str]) -> None:
    surface_failures = len(failures)
    env = os.environ.copy()
    version = run_cake(cake, ["--version"], REPO_ROOT, env)
    version_label = (version.stdout or "").strip() or "unknown version"
    if version.returncode != 0:
        failures.append(
            f"cake --version exited {version.returncode}: "
            f"{(version.stderr or version.stdout).strip()}"
        )
    else:
        print(f"ok: cake: {version_label}")

    with isolated_skill_workspace() as (work, env):
        top_help = run_cake(cake, ["--help"], work, env)
        if top_help.returncode != 0:
            failures.append(
                f"cake --help exited {top_help.returncode}: "
                f"{(top_help.stderr or top_help.stdout).strip()}"
            )
        else:
            for command in (
                "doctor",
                "debug",
                "sessions",
                "usage",
                "bash",
                "gates",
                "init",
                "mcp",
                "replay",
                "schema",
                "serve",
                "trust",
            ):
                if not help_has_command(top_help.stdout, command):
                    failures.append(f"cake --help is missing command `{command}`")

        debug_help = run_cake(cake, ["debug", "--help"], work, env)
        if debug_help.returncode != 0:
            failures.append(
                f"cake debug --help exited {debug_help.returncode}: "
                f"{(debug_help.stderr or debug_help.stdout).strip()}"
            )
        else:
            for command in (
                "compaction",
                "config",
                "session",
                "blobs",
                "skills",
                "grants",
                "tools",
                "models",
                "mcp",
            ):
                if not help_has_command(debug_help.stdout, command):
                    failures.append(f"cake debug --help is missing `{command}`")

        flags = {
            ("debug", "skills"): [
                "--json",
                "--catalog-budget",
                "--description-budget",
                "--no-skills",
                "--skills",
            ],
            ("debug", "config"): [
                "--json",
                "--sandbox",
                "--add-dir",
                "--no-skills",
                "--skills",
                "--no-tools",
                "--tools",
                "--toolbox",
            ],
        }
        for (command, subcommand), expected_flags in flags.items():
            completed = run_cake(cake, [command, subcommand, "--help"], work, env)
            if completed.returncode != 0:
                failures.append(
                    f"cake {command} {subcommand} --help exited "
                    f"{completed.returncode}: "
                    f"{(completed.stderr or completed.stdout).strip()}"
                )
                continue
            for flag in expected_flags:
                if not help_has_flag(completed.stdout, flag):
                    failures.append(
                        f"cake {command} {subcommand} --help is missing {flag}"
                    )

        check_debug_skills_document(cake, work, env, failures)
        check_debug_config_document(cake, work, env, failures)
        if len(failures) == surface_failures:
            print(
                "ok: cake: CLI commands/flags and debug skills/config diagnostic fields"
            )


def main() -> int:
    failures: list[str] = []
    skipped: list[str] = []

    jq = shutil.which("jq")
    if jq is None:
        skipped.append("jq not found on PATH; skipped embedded jq filter checks")
    else:
        check_jq_filters(jq, failures)

    cake = shutil.which("cake")
    if cake is None:
        skipped.append(
            "cake not found on PATH; skipped Cake CLI and diagnostic field checks"
        )
    else:
        check_cake_surface(cake, failures)

    for message in skipped:
        print(f"skip: {message}")

    if failures:
        for failure in failures:
            print(f"error: {failure}", file=sys.stderr)
        print(
            f"\n{len(failures)} compatibility problem(s) found.", file=sys.stderr
        )
        return 1
    if skipped and jq is None and cake is None:
        print("Compatibility checks skipped: neither jq nor cake is available.")
    elif skipped:
        print("\nCompatibility checks passed (unavailable tools were skipped).")
    else:
        print("\nCompatibility checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
