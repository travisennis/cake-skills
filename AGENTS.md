# Agent Instructions

## Project

`cake-skills` holds user-facing skills for `cake`, the sandboxed AI coding
assistant CLI. Each skill is `skills/<name>/SKILL.md`: YAML frontmatter (`name`,
`description`) plus a markdown body Cake loads when the description matches the
task. These skills ship outside the cake repository and must work in a user's
`~/.agents/skills/` with no access to cake's source tree.

Compatibility surface: the `SKILL.md` frontmatter contract (Cake parses `name`
and `description` and ignores other keys), each skill's description text (which
Cake renders into the system prompt for routing), `[skills]` discovery and
budgets, session JSONL format 4, exit codes, `CAKE_DATA_DIR`, and diagnostic
JSON `schema_version: 1`. The current compatibility target is Cake v0.3.0.

Cake discovers project `.agents/skills/`, configured `[skills].path` roots
(one platform-separated string; `~` expands; a project value requires
`cake trust`), then user `~/.agents/skills/`. Earlier roots win name collisions
(`project`, then configured path order, then `user`) and emit shadow
diagnostics; within one scope, the first duplicate wins with a warning. The
recursive scan skips `.git`, `node_modules`, and `target`, has depth cap 4 and
2,000-directory cap, and follows symlinked skill directories.

## Editing a skill

- Keep `name` equal to the directory name and the description at or under 400
  decoded Unicode characters after trailing whitespace is trimmed. Cake's
  default `[skills].description_budget` is 400; longer descriptions are
  shortened at a word boundary with `…` before catalog omissions and counted by
  `cake debug skills`. Quote frontmatter values containing `: `.
- Keep a skill self-contained. Bundle assets under the skill's `reference/` and
  link them with relative paths that resolve from the skill directory, stay
  inside it, and use existing heading or HTML anchors. Do not link into the
  cake repository.
- Write for cake **users**: settings, `--add-dir`, profiles, prompts,
  `AGENTS.md`, skills, hooks, toolbox tools. Do not send users to edit cake's
  source. When a behavior is a cake bug, say how to report it.
- Preserve the "Use when …" trigger phrasing and sibling-skill routing in
  descriptions; that text decides whether a skill fires.
- Keep in mind the rendered catalog budget. It defaults to 8,000 XML characters
  when no model context window is resolved (including `cake debug skills`), or
  roughly 2% of a known context window (`window * 8 / 100` characters, clamped
  to 1,000–67,108,864); `[skills].catalog_budget` can override it. Descriptions
  shorten first; if still over budget and `SkillSearch` is available, skills
  are omitted from the end of discovery order (user, then configured, then
  project), keeping the first discovered skill. Without `SkillSearch`, the full
  catalog is kept with an over-budget warning.

These skills are a derived, adapted artifact of cake's contributor runbooks. If
cake changes a surface a skill reads (session JSONL, exit codes, `CAKE_DATA_DIR`,
sandbox settings, `[skills]`, diagnostic fields), update the skill here rather
than a second copy in cake.

## Verify

- `just validate` (`scripts/validate-skills.sh` → `validate-skills.py`): needs
  Bash, Python 3, and PyYAML (`python3 -m pip install pyyaml`), with Ruby's
  stdlib YAML parser as a fallback. No Cake. Checks parsed YAML, name/dir match,
  the 400-decoded-character description budget, and relative links, anchors,
  and self-containment under each skill.
- `just catalog` (`scripts/check-catalog.py`; needs Cake on `PATH` and Python
  3): builds an isolated workspace with only this repo's skills as project
  skills, runs `cake debug skills --json`, and verifies the default 8,000/400
  budgets, exact selected names, project scope, `in_prompt`, and no diagnostics,
  shortening, over-budget descriptions, or omissions. No user skills or
  settings apply; Cake failures keep their exit status and output.
- `just compat` (`scripts/check-compat.py`; optional): with `jq`, compiles jq
  filters in fenced shell examples; with `cake`, checks CLI commands, flags,
  and `debug skills`/`debug config` diagnostic fields. Missing tools skip.
- `just link` then `cake debug skills`: confirm discovery from
  `~/.agents/skills`. If the checkout is outside granted roots, reading a skill
  body through the symlink can be denied; use `just install` or grant the
  checkout target.

Run `just validate` before every commit.

## Repo facts

- Default branch is `master`; commit messages are Conventional Commits scoped to
  the skill (`docs(debugging-cake): ...`). `just hooks` installs the `commit-msg`
  hook that enforces the format.
- `just validate` is the gate the CI workflow runs; CI installs Python and
  PyYAML and never requires Cake. Keep it green.
