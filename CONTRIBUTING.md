# Contributing

This repo holds the user-facing skills for cake. Each skill is a directory under
`skills/` containing a `SKILL.md`:

```text
skills/<name>/
├── SKILL.md                 # YAML frontmatter + markdown body
└── reference/...            # optional bundled assets, linked from SKILL.md
```

Cake discovers `SKILL.md` metadata at startup and reads a skill body on demand.

## Authoring rules

- **Write valid YAML frontmatter with string `name` and `description`.** Cake
  parses those two keys and ignores other keys; do not rely on extra frontmatter
  fields. Quote any value that contains a colon followed by a space (`: `).
- **`name` must equal the directory name.** Cake keys skills by `name` and uses
  it for `--skills`, `[skills].only`, profiles, and collision precedence.
- **Keep descriptions at or under 400 decoded Unicode characters.** Cake trims
  trailing whitespace before counting. Its default
  `[skills].description_budget` is 400, and this repo validates a fixed
  400-character budget. Over-budget descriptions are shortened at a word
  boundary with `…` before any catalog omission, which can remove the routing
  trigger; `cake debug skills` reports the over-budget and shortened counts.
- **Write the description as a router.** "Use when …" clauses, symptom phrases,
  and sibling-skill routing (`Use <other-skill> for …`) are what make a skill
  fire on the right task. Keep names and routing consistent with the actual
  sibling descriptions, and keep "Use when …" trigger wording intact.
- **Stay self-contained.** Bundle assets under the skill's `reference/` and
  link them with paths that resolve from the skill directory. Relative links
  must stay inside the skill directory, resolve to an existing file, and use an
  existing heading or explicit HTML anchor when they include a fragment. Do not
  use absolute links or link into cake's source repository. Links inside fenced
  or inline code and HTML comments are ignored by the validator.
- **Write for cake users, not cake contributors.** Recommend settings,
  `--add-dir`, profiles, prompts, `AGENTS.md`, skills, hooks, and toolbox tools.
  Do not tell users to edit cake's source. When a behavior is a cake bug, say so
  and point users to the [Cake issue tracker](https://github.com/travisennis/cake/issues).
- **One skill, one job.** Split rather than growing a description until it
  matches everything.

These skills are a derived, adapted artifact of cake's contributor runbooks.
When cake changes a surface a skill reads, update the skill here — do not author
a second copy inside the cake repository.

## Discovery and budgets

Cake discovers skill roots in this order, with earlier roots winning collisions:

1. project `<cwd>/.agents/skills/` (`project`)
2. configured `[skills].path` roots, in path order (`configured`)
3. user `~/.agents/skills/` (`user`)

`[skills].path` is one platform-separated string (`:` on macOS/Linux, `;` on
Windows); `~` expands and relative values resolve from the invocation working
directory. A project `.cake/settings.toml` `[skills].path` requires
`cake trust`; the project default root does not. Profiles may overlay
`[skills]` keys. A name collision across scopes keeps the higher-precedence
skill and emits a shadowing diagnostic; a duplicate name within one scope uses
the first skill found and emits a warning. Discovery is recursive, skips
`.git`, `node_modules`, and `target`, stops at depth 4 or 2,000 scanned
directories, and follows symlinked skill directories.

The catalog is rendered XML in the system prompt:

- `description_budget` defaults to 400 decoded characters after trailing
  whitespace is trimmed.
- `catalog_budget` caps the rendered `<available_skills>` XML in Unicode
  characters, including escaping, `<location>`, and any omission notice. When
  unset, it is 8,000 characters if no model context window is resolved
  (including `cake debug skills`). With a resolved `context_window`, it is
  roughly 2% of the window at four characters per token (`window * 8 / 100`),
  clamped to 1,000–67,108,864 characters. Both budget settings are positive
  integers; `"unlimited"` is not accepted.
- Descriptions are shortened first. If the catalog still exceeds its budget and
  `SkillSearch` is available, Cake omits skills from the end of discovery order
  (user, then configured, then project), keeps the first discovered skill, and
  adds a bounded omission notice. If `SkillSearch` is unavailable, Cake keeps
  the full catalog and warns instead. `cake debug skills` assumes
  `SkillSearch` is available.

## Compatibility

These skills target **Cake v0.4.0**. The compatibility surfaces they read are:

- the `SKILL.md` frontmatter contract (`name` and `description`; other keys are
  ignored) and `[skills]` discovery/budget settings;
- session JSONL format 4, exit codes, `CAKE_DATA_DIR`, and log, telemetry, and
  sandbox settings;
- `--json` diagnostic documents with `schema_version: 1`.

Skills should feature-probe newer commands and fields where older builds may
differ, and say so in the skill body when a surface requires a newer Cake.

## Validate

```sh
just validate     # YAML, name/dir, 400-char budget, relative links and anchors
just catalog      # isolated Cake catalog check (needs `cake` on PATH)
just compat       # optional jq and Cake CLI/diagnostic compatibility checks
```

- **`just validate`** runs `scripts/validate-skills.sh` and checks the static
  contract with no Cake install. It needs Bash and Python 3. YAML is parsed with
  PyYAML (`python3 -m pip install pyyaml`); if PyYAML is unavailable, Ruby's
  stdlib YAML parser is used as a fallback, and if neither is available the
  script fails with a dependency message. It checks parsed YAML mappings,
  string and non-empty `name`/`description`, trailing-whitespace trimming,
  name/directory match, decoded description length, and every Markdown file
  under each skill for broken, absolute, or escaping relative links and missing
  heading/HTML anchors.
- **`just catalog`** runs `scripts/check-catalog.py` and needs Cake on `PATH`
  plus Python 3. It builds an isolated temporary `HOME`, XDG config/cache/data
  roots, `CAKE_DATA_DIR`, and workspace containing this repository's skills as
  real project skill directories; user skills, settings, and `CAKE_*`
  environment values cannot affect it. It runs `cake debug skills --json` and
  verifies schema version 1, command/status, a clean diagnostic report, the
  default 8,000/400 budgets, exact selected skill names, project scope,
  `in_prompt`, and description limits. A missing Cake reports exit 127; a Cake
  failure's exit status and output are preserved instead of being hidden by a
  cleanup command.
- **`just compat`** runs `scripts/check-compat.py` and is optional. It needs
  Python 3 and uses `jq` and `cake` when each is on `PATH`; a missing tool is
  reported as `skip:` and the check still exits 0 when nothing else fails. With
  `jq`, it finds `jq` invocations in fenced shell examples under `skills/`,
  compiles each filter, and reports syntax/compile errors while ignoring
  runtime errors. With `cake`, it checks the expected CLI commands, flags, and
  `debug skills`/`debug config` diagnostic fields from an isolated workspace.

The GitHub workflow runs `./scripts/validate-skills.sh` (the same gate as
`just validate`) on every push and pull request. It installs Python and PyYAML
and never requires Cake; keep the workflow and `just validate` green.

## Test install

```sh
just link         # symlink skills/ into ~/.agents/skills
cake debug skills # confirm discovery and check for diagnostics
```

`just link` skips and exits 1 for any destination under `~/.agents/skills/`
that exists as a non-symlink; `just install` refreshes real copies. Discovery
follows symlinked skill directories, but a sandbox grant covers the discovered
skill path rather than an arbitrary symlink target. If the checkout is outside
the granted roots, reading a skill body through the link can be denied; use
`just install` for copies or grant the checkout target for the run.

## Commits

Conventional Commits, scoped to the skill when one is involved, for example
`docs(debugging-cake): ...` or `feat(configuring-cake): ...`. Keep a change to one
skill in one commit where you can. Run `just hooks` once per clone to install
the `commit-msg` hook that rejects other subjects.
