#!/usr/bin/env python3
"""Check this repository's skill catalog with Cake in an isolated workspace."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cake_fixture import isolated_skill_workspace, skill_names  # noqa: E402

EXPECTED_DESCRIPTION_BUDGET = 400
EXPECTED_CATALOG_BUDGET = 8000


def is_subset(expected: set[str], payload: dict[str, Any]) -> bool:
    return expected.issubset(payload.keys())


def is_plain_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def main() -> int:
    expected_names = skill_names()
    if not expected_names:
        print("error: no skills found in skills/", file=sys.stderr)
        return 1

    with isolated_skill_workspace() as (work, env):
        try:
            completed = subprocess.run(
                ["cake", "debug", "skills", "--json"],
                cwd=work,
                env=env,
                text=True,
                capture_output=True,
            )
        except FileNotFoundError:
            print(
                "error: cake was not found on PATH; `just catalog` needs Cake on PATH",
                file=sys.stderr,
            )
            return 127

        if completed.returncode != 0:
            if completed.stdout:
                print(completed.stdout, end="", file=sys.stderr)
            if completed.stderr:
                print(completed.stderr, end="", file=sys.stderr)
            print(
                "error: `cake debug skills --json` failed with exit code "
                f"{completed.returncode}",
                file=sys.stderr,
            )
            return (
                completed.returncode
                if completed.returncode > 0
                else 128 - completed.returncode
            )

        try:
            document = json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            print(f"error: invalid JSON from cake debug skills: {error}", file=sys.stderr)
            if completed.stderr:
                print(completed.stderr, end="", file=sys.stderr)
            return 1

    errors: list[str] = []

    if not isinstance(document, dict):
        errors.append("diagnostic document is not a JSON object")
    else:
        if document.get("schema_version") != 1:
            errors.append(
                f"unexpected schema_version {document.get('schema_version')!r}"
            )
        if document.get("command") != "debug skills":
            errors.append(f"unexpected command {document.get('command')!r}")
        if document.get("status") != "ok":
            errors.append(f"unexpected document status {document.get('status')!r}")

        checks = document.get("checks")
        if not isinstance(checks, list):
            errors.append("diagnostic checks is not an array")
        elif checks:
            ids = ", ".join(
                str(check.get("id"))
                for check in checks
                if isinstance(check, dict)
            )
            messages = "; ".join(
                str(check.get("message"))
                for check in checks
                if isinstance(check, dict) and check.get("message")
            )
            errors.append(
                f"diagnostics reported ({ids}): {messages or 'no messages'}"
            )

        summary = document.get("summary")
        data = document.get("data")
        if not isinstance(summary, dict):
            errors.append("diagnostic summary is missing")
            summary = {}
        if not isinstance(data, dict):
            errors.append("diagnostic data is missing")
            data = {}

        expected_summary_keys = {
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
        }
        if not is_subset(expected_summary_keys, summary):
            missing = sorted(expected_summary_keys.difference(summary.keys()))
            errors.append(f"summary is missing fields: {', '.join(missing)}")

        count = summary.get("count")
        if not is_plain_int(count) or count != len(expected_names):
            errors.append(
                f"selected {count!r} skills, expected {len(expected_names)}"
            )
        budget = summary.get("catalog_budget")
        if not is_plain_int(budget) or budget != EXPECTED_CATALOG_BUDGET:
            errors.append(
                f"effective catalog_budget is {budget!r}, "
                f"expected {EXPECTED_CATALOG_BUDGET}"
            )
        description_budget = summary.get("description_budget")
        if (
            not is_plain_int(description_budget)
            or description_budget != EXPECTED_DESCRIPTION_BUDGET
        ):
            errors.append(
                f"effective description_budget is {description_budget!r}, expected "
                f"{EXPECTED_DESCRIPTION_BUDGET}"
            )
        if summary.get("catalog_over_budget") is not False:
            errors.append("rendered catalog is over budget")
        overage = summary.get("catalog_over_budget_characters")
        if not is_plain_int(overage) or overage != 0:
            errors.append(
                f"rendered catalog overage is {overage!r}, expected 0"
            )
        over_budget_descriptions = summary.get("descriptions_over_budget")
        if not is_plain_int(over_budget_descriptions) or over_budget_descriptions != 0:
            errors.append(
                f"{over_budget_descriptions!r} description(s) are over budget"
            )
        shortened = summary.get("descriptions_shortened")
        if not is_plain_int(shortened) or shortened != 0:
            errors.append(f"{shortened!r} description(s) were shortened")
        omitted_count = summary.get("omitted_count")
        omitted_skills = summary.get("omitted_skills")
        if (
            not is_plain_int(omitted_count)
            or omitted_count != 0
            or not isinstance(omitted_skills, list)
            or omitted_skills
        ):
            errors.append(
                f"skills were omitted from the catalog: {omitted_skills!r}"
            )

        rendered_bytes = summary.get("rendered_bytes")
        rendered = summary.get("rendered_characters")
        estimated_tokens = summary.get("estimated_tokens")
        for field_name, value in (
            ("rendered_bytes", rendered_bytes),
            ("rendered_characters", rendered),
            ("estimated_tokens", estimated_tokens),
        ):
            if not is_plain_int(value) or value < 0:
                errors.append(f"summary.{field_name} is invalid: {value!r}")
        if is_plain_int(budget) and is_plain_int(rendered) and rendered > budget:
            errors.append(f"rendered catalog is {rendered} characters (budget {budget})")
        if (
            is_plain_int(rendered)
            and is_plain_int(estimated_tokens)
            and estimated_tokens != (rendered + 3) // 4
        ):
            errors.append(
                f"estimated_tokens is {estimated_tokens}, expected "
                f"{(rendered + 3) // 4} for {rendered} characters"
            )

        skills = data.get("skills")
        if not isinstance(skills, list):
            errors.append("data.skills is not an array")
            skills = []
        names = [
            row.get("name") for row in skills if isinstance(row, dict)
        ]
        if names != expected_names:
            errors.append(
                f"selected names {names!r} do not match expected {expected_names!r}"
            )

        required_row_fields = {
            "name",
            "description",
            "scope",
            "location",
            "base_directory",
            "description_characters",
            "description_over_budget",
            "in_prompt",
        }
        for row in skills:
            if not isinstance(row, dict):
                errors.append("data.skills contains a non-object row")
                continue
            name = row.get("name")
            missing = sorted(required_row_fields.difference(row.keys()))
            if missing:
                errors.append(
                    f"skill {name!r} row is missing fields: {', '.join(missing)}"
                )
            if row.get("in_prompt") is not True:
                errors.append(f"skill {name!r} is not in the bounded prompt catalog")
            if row.get("description_over_budget") is not False:
                errors.append(f"skill {name!r} is over the description budget")
            description = row.get("description")
            if not isinstance(description, str):
                errors.append(f"skill {name!r} description is not a string")
            desc_chars = row.get("description_characters")
            if not is_plain_int(desc_chars) or desc_chars < 0:
                errors.append(
                    f"skill {name!r} description_characters is invalid: {desc_chars!r}"
                )
            else:
                if desc_chars > EXPECTED_DESCRIPTION_BUDGET:
                    errors.append(
                        f"skill {name!r} description is {desc_chars} characters "
                        f"(budget {EXPECTED_DESCRIPTION_BUDGET})"
                    )
                if isinstance(description, str) and desc_chars != len(description):
                    errors.append(
                        f"skill {name!r} description_characters {desc_chars} "
                        f"does not match description length {len(description)}"
                    )
            if row.get("scope") != "project":
                errors.append(
                    f"skill {name!r} has scope {row.get('scope')!r}, expected 'project'"
                )

        trust = data.get("project_trust")
        if not isinstance(trust, dict) or trust.get("state") != "not_required":
            errors.append(
                "isolated workspace unexpectedly has project trust state "
                f"{trust.get('state') if isinstance(trust, dict) else trust!r}"
            )

        if not errors:
            print(
                "ok: catalog selected "
                + ", ".join(expected_names)
                + f"; all in_prompt; {rendered}/{budget} characters; no diagnostics."
            )

    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
