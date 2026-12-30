# cake-skills

User-facing [skills](https://github.com/travisennis/cake) for `cake`, the
sandboxed AI coding assistant CLI. Each skill is a `SKILL.md` bundle that Cake
discovers at startup and whose body is read on demand when the skill is
activated.

These are the skills a cake **user** installs. They are self-contained: each one
works when copied to `~/.agents/skills/`, with no access to cake's source tree or
its contributor runbooks.

## Skills

| Skill | Use it when |
| --- | --- |
| [`debugging-cake`](skills/debugging-cake/SKILL.md) | A recent run broke: `None`/empty/truncated output, a bare `Tool error:`, a crash, hang, mid-stream interrupt, or the user says their last run failed. Names what broke; not a full session review. Routes to `debugging-cake-sandbox` for sandbox denials and `analyzing-cake-sessions` for review. |
| [`debugging-cake-sandbox`](skills/debugging-cake-sandbox/SKILL.md) | A command works outside cake but fails in the Bash tool with `Operation not permitted (os error 1)`, `Permission denied`, or a sandbox-init error; Git/SCM/SSH metadata, keys, or agents misbehave; cargo/flock/fcntl behave differently under cake; a nested `cake` process fails at startup; or Seatbelt, `sandbox-exec`, Landlock, `--sandbox`, or `CAKE_SANDBOX` comes up. |
| [`analyzing-cake-sessions`](skills/analyzing-cake-sessions/SKILL.md) | A retrospective review of a persisted session (`~/.local/share/cake/sessions/{uuid}.jsonl` or `$CAKE_DATA_DIR/sessions/`): find issues, recommend setup improvements, or score how cake performed. Routes to `debugging-cake` for reactive triage and `debugging-cake-sandbox` for sandbox errors. |
| [`configuring-cake`](skills/configuring-cake/SKILL.md) | Set up or specialize cake ("configure yourself"): system prompt, settings, profiles, skills, hooks, toolbox tools, MCP servers, external Bash gates; add a `.cake/` agent harness to a project; or find which cake file controls a behavior and where it resolves from. |

## Install

Copy the skills into your user-level skills directory:

```sh
git clone https://github.com/travisennis/cake-skills.git ~/Projects/cake-skills
mkdir -p ~/.agents/skills
cp -R ~/Projects/cake-skills/skills/. ~/.agents/skills/
```

Or link them so edits apply on the next cake run (Cake follows symlinked skill
directories):

```sh
cd ~/Projects/cake-skills && just link
```

Both are wrapped as `just install` (copy) and `just link` (symlink). `just link`
exits 1 if a destination under `~/.agents/skills/` already exists and is not a
symlink (a real directory or file); it leaves that destination untouched. Run
`just install` to refresh copies, or remove them before linking. After updating
this repo, re-run `just install` or `just link`; after upgrading Cake, verify
with `cake debug skills`, which lists the discovered skills, their scopes and
locations, budget use, and any diagnostics.

Discovery follows symlinked skill directories, but a sandbox grant covers the
skill directory it discovers, not an arbitrary symlink target. If the checkout
is outside the granted roots, reading a skill body through `~/.agents/skills`
can be denied. Use `just install` for real copies, or grant the checkout target
(for example with `--add-dir`) for that run.

## Discovery and configuration

Cake discovers skill roots in this order, with earlier roots winning name
collisions:

1. project `<cwd>/.agents/skills/` (`project` scope; no trust required)
2. roots configured by `[skills].path`, in path order (`configured` scope)
3. user `~/.agents/skills/` (`user` scope)

The setting is `[skills].path` (singular): a single platform-separated path
string (`:` on macOS and Linux, `;` on Windows). `~` expands, and relative paths
resolve from the invocation working directory. A project `.cake/settings.toml`
`[skills].path` is authority-bearing and requires `cake trust`; the default
project `.agents/skills/` root does not. Profiles can overlay
`[profiles.<name>.skills]` keys.

```toml
[skills]
path = "~/my-skills:/shared/team-skills"
catalog_budget = 16000
description_budget = 400
```

`[skills]` also supports `disabled` and `only`. `--no-skills` disables skills
for one run, and `--skills name1,name2` selects a one-run allowlist. On
diagnostic commands, place those flags after the subcommand (for example
`cake debug skills --skills debugging-cake`); root options such as `--profile`
go before the subcommand.

Discovery scans skill directories recursively. It skips `.git`, `node_modules`,
and `target`, has a depth cap of 4 and a directory cap of 2,000, and follows
symlinked skill directories. Duplicate names within one scope use the first
found and emit a warning. A collision across scopes keeps the higher-precedence
skill and emits a shadowing diagnostic for the lower-precedence copy.

## Budgets

Cake renders the selected skills as XML in the system prompt. Two positive
integer budgets apply; neither accepts `"unlimited"`:

- **`description_budget`** defaults to 400 decoded Unicode characters after
  Cake trims trailing whitespace. Cake shortens an over-budget description at a
  word boundary with `…` before omitting any skill, and `cake debug skills`
  reports the over-budget and shortened counts. This repository keeps every
  description at or under 400 characters and `just validate` enforces that.
- **`catalog_budget`** caps the rendered `<available_skills>` XML in Unicode
  characters, including XML escaping, `<location>` values, and any omission
  notice. When unset, Cake uses 8,000 characters if the invocation has no
  resolved model context window (including `cake debug skills`). With a known
  `context_window`, Cake reserves roughly 2% of the window at four characters
  per token (`window * 8 / 100`), clamped to 1,000–67,108,864 characters.

If the catalog is still over budget after descriptions are shortened and
`SkillSearch` is available, Cake omits skills from the end of discovery order
(user, then configured, then project) while retaining the first discovered
skill and adding a bounded omission notice. A catalog that cannot fit even its
first skill is reported as over budget. If `SkillSearch` is unavailable, Cake
keeps the full catalog and emits an over-budget warning instead. On
`cake debug skills`, Cake assumes `SkillSearch` is available and reports the
effective budgets, rendered size, shortened and omitted counts, and discovery
diagnostics.

## Compatibility

These skills target **Cake v0.4.0**. They rely on user-facing surfaces that Cake
versions deliberately:

- `SKILL.md` discovery, the frontmatter `name`/`description` contract, and the
  `[skills]` discovery and budget settings above;
- session JSONL format 4, exit codes, `CAKE_DATA_DIR`, and log, telemetry, and
  sandbox settings;
- `--json` diagnostic documents with `schema_version: 1` from `cake debug ...`
  commands.

Skills feature-probe newer commands and fields where older builds differ, and a
skill should state a newer requirement in its body. Install a snapshot from
this repo that matches the Cake release you run, and re-install after upgrading
when a skill reports behavior you do not see. If a skill is out of date, report
it in this repository; if Cake itself misbehaves, use the
[Cake issue tracker](https://github.com/travisennis/cake/issues).

## Develop

Authoring rules live in [CONTRIBUTING.md](CONTRIBUTING.md). Agents editing this
repo should read [AGENTS.md](AGENTS.md). Run `just hooks` once per clone to
install the commit-msg hook, and `just validate` before committing.

- `just validate` runs `scripts/validate-skills.sh`, which needs Python 3 and
  Bash. It parses the YAML frontmatter with PyYAML
  (`python3 -m pip install pyyaml`), falling back to Ruby's stdlib YAML parser
  when PyYAML is unavailable. It checks name/directory match, the
  400-decoded-character description budget, and relative links and anchors
  under each skill. Cake is not required; CI runs this same gate without Cake.
- `just catalog` runs `scripts/check-catalog.py` and needs Cake on `PATH` plus
  Python 3. It creates an isolated temporary `HOME`, XDG config/cache/data
  roots, `CAKE_DATA_DIR`, and workspace containing only this repository's skills
  as project skills, then runs `cake debug skills --json`. It verifies the
  default 8,000/400 budgets, exact selected names, project scope, `in_prompt`,
  and a clean diagnostics report. User skills and settings cannot affect it,
  and a Cake failure is preserved.
- `just compat` runs `scripts/check-compat.py` and is optional. With `jq` on
  `PATH`, it compiles embedded `jq` filters found in fenced shell examples.
  With `cake` on `PATH`, it checks Cake's CLI commands and flags plus the
  `debug skills`/`debug config` JSON fields. Missing tools are reported as
  skips, not failures.

## License

MIT — see [LICENSE](LICENSE).
