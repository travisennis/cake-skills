---
name: configuring-cake
description: Configure cake itself for a specialized task by writing a system prompt, settings, profiles, skills, hooks, toolbox tools, MCP servers, and external Bash gates. Use when asked to set up, specialize, or "configure yourself" for a task, when a project needs an agent harness in .cake/, or when you need to know which cake file controls a behavior and where it resolves from.
---

# Configuring Cake

Cake is configured by files on disk, not by an API. Use this skill to turn
"configure yourself for task X" into concrete files.

## Start here: where to look

- **When changes apply:** Settings, profiles, hooks, MCP/toolbox discovery,
  and startup `AGENTS.md` load when an invocation starts; edit them for the
  next run. Skill metadata and the catalog load at startup, but `SKILL.md`
  bodies are read on demand when a skill is activated. Scoped `AGENTS.md`
  files are discovered lazily from directories tool calls enter and injected
  after that tool batch. See [Skills](#skills) and [Startup and scoped
  AGENTS.md](#startup-and-scoped-agentsmd).
- **Authority:** Project configuration is trusted by capability, not as a
  whole; trust is a user review decision: obtain user approval before
  `cake trust` records a snapshot, and one-run flags never persist.
  Extensions (hooks, external gates, toolbox tools, and MCP servers) run with
  Cake's ambient host authority, while the OS sandbox and configured grants
  enforce filesystem limits. `--tools`/`--skills` narrow model visibility, not
  host protection. See [Precedence and project
  trust](#precedence-and-project-trust), [Default filesystem access and
  sandbox policy](#default-filesystem-access-and-sandbox-policy), and [External
  Bash gates](#external-bash-gates).
- **Files and precedence:** [Where things live](#where-things-live), [Models
  and profiles](#models-and-profiles), and [Prompts, AGENTS.md, and resume
  context](#prompts-agentsmd-and-resume-context). More specific/later sources
  win on conflict; each surface states its order.
- **Apply and verify:** [Scaffolding, diagnostics, and exit
  behavior](#scaffolding-diagnostics-and-exit-behavior), [Worked workflow for
  "configure yourself for task X"](#worked-workflow-for-configure-yourself-for-task-x),
  and [Stop rules](#stop-rules).

## Where things live

`<config>` means a non-empty `$XDG_CONFIG_HOME`, or `~/.config` otherwise.
Project files are relative to the invocation working directory; a resumed
session resolves its project files from the session's recorded working
directory.

| Surface       | Project                                      | Global                        |
| ------------- | -------------------------------------------- | ----------------------------- |
| System prompt | `.cake/system.md`                            | `<config>/cake/system.md`     |
| Settings      | `.cake/settings.toml`                        | `<config>/cake/settings.toml` |
| Hooks         | `.cake/hooks.json`, `.cake/hooks.local.json` | `<config>/cake/hooks.json`    |
| Toolbox tools | `.cake/tools/`                               | `<config>/cake/tools/`        |
| MCP servers   | `.cake/mcp.json`                             | `<config>/cake/mcp.json`      |
| Skills        | `.agents/skills/`                            | `~/.agents/skills/`           |
| Agent context | `./AGENTS.md`                                | `~/.cake/AGENTS.md`, `<config>/AGENTS.md` |
| Trust record  | —                                            | `<config>/cake/trust/<project-key>.json` |

Configured skill roots (`skills.path`) also scan between the project and user
roots. A resumed session's file-bound choices come from its session record, not
from the shell's current directory; see "Resume, drift, and rebind".

## Precedence and project trust

Settings and profiles resolve in this order:

1. CLI flags
2. project profile
3. global profile
4. project top-level settings
5. global top-level settings

Unknown keys warn on stderr and are ignored; `cake doctor` reports the same
warnings. Within that order:

- `directories`, `[sandbox].read_only`, and `[sandbox].writable` merge as a
  union across global, project, and profile sources.
- `[limits]`, `[images]`, and `[compaction]` override per key. A profile section
  overrides only the keys it sets. Compaction alias precedence is described
  below.
- `[tools].enabled` replaces lower-precedence values. A project selection may
  only narrow the inherited global selection; naming a tool absent from the
  inherited list is a settings error.
- `[skills]` profile overlays replace only the fields they set.
- `[tools.bash].gates` replaces the list; `[gates.<name>]` profile overlays merge
  field by field, and `config` merges key by key.
- Hook files append in load order; later MCP config sources replace earlier
  servers with the same name; earlier toolbox directories win name conflicts.

**Model definitions are global-only.** A project `.cake/settings.toml` may
select a global `[[models]]` entry by name, but a project `[[models]]` entry is
a settings error even after `cake trust`. Profiles may select a model and
overlay behavior but may not define model providers. To migrate a project
model, move its `[[models]]` entry to `<config>/cake/settings.toml`, then keep
only `default_model`/profile selections in the project.

### Trust classes

Project `.cake/` configuration is trusted by capability, not as a whole.

**Low-authority** settings load without a trust record:

- `default_model` and profile `default_model` naming a global model; profile
  selection and non-authority profile overlays;
- `[tools].enabled` when it only narrows, `[limits]`, `[images]`, and
  `[compaction]` except `summary_instructions_file`;
- project `AGENTS.md`, `.cake/system.md` (untrusted prompt input), and default
  project-root `.agents/skills/`.

**Authority-bearing** settings require an explicit trust record:

- `directories`, `[sandbox].read_only`, `[sandbox].writable`;
- `[tools.bash].gates`, every `[gates.<name>]` table, and the legacy
  `[tools.bash.judge]` table;
- `system_prompt`, `skills.path`, and `[compaction].summary_instructions_file`;
- `.cake/hooks.json`, `.cake/hooks.local.json`, `.cake/mcp.json`, and every
  file under `.cake/tools/`.

The same keys inside a project profile overlay are authority-bearing too.
Project `[[models]]` is rejected regardless of trust.

The trust record is a versioned SHA-256 manifest of the project `.cake/` tree,
stored owner-only (`0600`, parent `0700`) and keyed to the canonical project
root. It is revalidated on every invocation. A changed, added, removed, or
executable-bit-changed file invalidates it. A new checkout or worktree has a
different canonical root and starts untrusted. Generated `.cake/worktrees/`
directories are not configuration and are excluded. Symlinked `.cake/` files
are rejected.

Review and record trust deliberately; this is a user review decision, not an
automatic step:

```text
cake trust --status [--json] # report state and authority without writing
cake trust                   # record the user-reviewed snapshot
cake trust --check           # exit 3 unless trusted (useful in CI)
cake trust --revoke          # remove the record for this root
```

Ask the user to review the authority list and the exact `.cake/` files and run
`cake trust` only if they approve; trust is code-execution and configuration
authority. Do not run `cake trust` or accept `--trust-project` on the user's
behalf without explicit review and approval. After any authority-bearing edit,
`cake trust --status` reports `changed`; the user must review and decide
again. A new worktree requires its own trust decision.

When authority-bearing configuration is present and untrusted, cake exits `3`
before resolving a provider credential, running a hook, describing or executing
a toolbox tool, starting an MCP server or gate, creating a writable grant,
registering a tool, or opening a session. Read-only inspection commands report
the untrusted state without applying it; `cake gates doctor` and
`cake bash check` enforce the trust check. A stored `--toolbox` or
`--mcp-config` path under a project's `.cake/` tree is rechecked against that
project's current record on resume; a different checkout needs its own record.

One-run modes never write a record:

- `--trust-project` or `CAKE_TRUST_PROJECT=1` accepts the current snapshot for
  one invocation.
- `--no-project-config` or `CAKE_PROJECT_CONFIG=off` ignores project `.cake/`
  settings, hooks, toolbox tools, MCP servers, project prompt, and automatic
  project context for one invocation. Repository content such as `AGENTS.md`
  and default-root skills remains untrusted model input.

The two modes conflict and fail closed. These flags are rejected on `sessions`,
`usage`, `replay`, `init`, `schema`, and `trust`.

Project prompt content is covered by the trust decision where it is authority:
a project `[compaction].summary_instructions_file` must resolve inside the
trusted `.cake/` directory to a regular manifest-covered file and its bytes
must match the reviewed digest. Project `.cake/system.md` is untrusted prompt
content: `--no-project-config` skips it, and a symlinked `.cake/system.md` is
skipped rather than followed.

## Default filesystem access and sandbox policy

Under the default `workspace-write` policy:

- The working directory is writable; under `--sandbox read-only` it is
  read-only.
- `<config>/cake` is readable by `Read`, `ReadImage`, and Bash but **not
  writable** by `Edit` or `Write`. You can inspect global settings,
  `system.md`, hooks, MCP configuration, trust manifests, and `tools/`; you
  cannot change them.
- `~/.agents/skills` is readable and writable, even with `--no-skills`. A
  missing root is created on the first writable run. Under `read-only` it is
  read-only.
- Cake state roots (`~/.cache/cake`, `~/.local/share/cake/sessions`, or their
  `CAKE_DATA_DIR` equivalents) are read-only. Session transcripts and payload
  blobs live there.
- `<config>/AGENTS.md` and `~/.cake/AGENTS.md` are loaded at startup but are
  not granted to tools.
- Built-in toolchain and system paths are readable (and toolchain caches are
  writable by Bash under `workspace-write`), but `Edit`/`Write` still require an
  explicit writable grant.
- A fixed credential denylist wins over ordinary grants; Bash is not subject to
  the in-process denylist.

`sandbox` policies:

- `read-only` demotes the workspace and configured writable paths to read-only,
  keeps Cake-managed temporary paths writable, removes `Bash`, `BashSession`,
  `Edit`, and `Write`, and skips toolbox discovery and MCP startup.
- `workspace-write` is the default.
- `workspace-write-interactive` is `workspace-write` plus macOS `lsopen` and
  `appleevent-send`, so commands such as `open` and `osascript` can launch and
  automate other applications. It has the same filesystem grants, tool set,
  and gate behavior; an application launched this way runs outside Cake's
  sandbox. On Linux it behaves as `workspace-write`. Select it with `--sandbox`
  (only `--sandbox` names policies; `CAKE_SANDBOX` recognizes only the off
  aliases such as `off`/`0`/`false`/`no`).
- `danger-full-access` removes the Bash OS sandbox. In-process `Edit`/`Write`
  still reject the global config directory and credential paths.

`--add-dir` grants read-only access for one run. `[sandbox].read_only`,
`[sandbox].writable`, skill directories, the global config directory, state
roots, and `directories` are all authority grants. A grant covers its
configured root, not a symlink target outside it. During writable run
initialization, missing `directories` and `[sandbox].writable` targets and their
parents are created before tools start; inspection commands report
`would-create` without creating them. Under `--sandbox read-only` missing
writable targets are ignored and existing ones are demoted.

To change global configuration, pick one and tell the user exactly which:

1. **Ask the user to edit the file outside cake**, then re-run. Safest for a
   one-off change.
2. **Ask the user to grant the global config directory writable.** Add to the
   global `<config>/cake/settings.toml`, outside cake:

   ```toml
   [sandbox]
   writable = ["<config>/cake"]
   ```

   This lets the model rewrite global settings, hooks, toolbox tools, and trust
   manifests. Recommend it only for repeated global edits and name the risk.
3. **Put the configuration in the project instead.** `.cake/` is writable and
   becomes active after `cake trust`; prefer it for project-specific settings.

To create or edit `<config>/AGENTS.md` or `~/.cake/AGENTS.md`, the user must do
it outside cake, or grant the parent directory (`<config>` or `~/.cake`)
writable, which exposes unrelated siblings.

## Scaffolding, diagnostics, and exit behavior

### Scaffolding with `cake init`

- `cake init` creates `.cake/` and a commented, behavior-preserving
  `.cake/settings.toml` (no active grants, gates, or model definitions).
- `cake init --hooks` also writes an inert `.cake/hooks.json.example`; `.example`
  files are never loaded.
- `cake init --global` writes `<config>/cake/settings.toml`. It prompts on a
  terminal for the model entry name, provider model ID, base URL, API key
  environment variable, and API type; scripted setup uses `--name`,
  `--model-id`, `--base-url`, `--api-key-env`, and `--api-type`.
  `cake init --global --template` writes a commented reference with no active
  model.
- If a target already exists, the command reports the conflict and exits
  nonzero without writing anything.
- Generated files need no trust record. Adding an authority-bearing setting,
  activating a hook, enabling a toolbox tool, or adding a project MCP server
  requires `cake trust`.

### Diagnostics

Most inspection commands are read-only inventories: they call no model, start
no provider, hook, gate, toolbox tool, or MCP server, and create no missing
directories. `--json` emits one versioned diagnostic document; warnings exit
`0`, while a settings load failure exits `3`.

Unprobed inventories include `cake doctor`, `cake debug config`, `cake debug
grants`, `cake debug tools`, `cake debug skills`, `cake debug compaction`,
`cake gates list`, and `cake mcp list`/`get`; none starts external code or
probes toolbox/MCP candidates. Active probes are separate: `cake debug mcp`
connects to MCP servers, `cake gates doctor` starts configured gates, and
`cake bash check -- <command>` runs the gate pipeline, which may call a gate's
provider.

| Question | Command |
| --- | --- |
| Are settings valid, and what grants do they configure? | `cake doctor` |
| What model, profile, trust state, limits, prompts, tools, skills, hooks, MCP, images, and compaction will this run use? | `cake debug config` |
| What filesystem grants are effective, and which source produced each path? | `cake debug grants` |
| Why is a built-in, toolbox, or MCP tool missing or filtered? | `cake debug tools` |
| Which skills loaded, and is the catalog over budget? | `cake debug skills` |
| Which MCP servers connect, and what tools do they expose? | `cake debug mcp` |
| What compaction threshold, strategy, scheduling point, and stored session operation is effective? | `cake debug compaction [--session <UUID>]` |
| What global models are defined? | `cake debug models` |
| What happened in one stored session, or are its blobs healthy? | `cake debug session <UUID>`, `cake debug blobs` |
| What gate pipeline is configured, and does it load? | `cake gates list`, `cake gates doctor` |
| What would the pipeline decide for a command? | `cake bash check -- <command>` |
| Is the project snapshot trusted? | `cake trust --status` |

`cake doctor` groups checks as Settings, Model, Sandbox, and Project. It reports
configured grant settings, not the complete effective grant value; use
`cake debug grants` for the authority view. `cake debug config` reports resolved
settings and trust without credential values. `cake debug tools` lists
`Bash`, `BashSession`, `Read`, `ReadImage`, `ReadToolOutput`, `Edit`, and `Write`
with enabled/filtered status, `ToolSearch` conditional/absent state, toolbox
candidates as `unprobed`, and MCP sources without connecting or printing
environment values. `cake debug skills` reports selected skills, scopes,
locations, description budgets, rendered catalog size, shortened/omitted
counts, and over-budget state. `cake debug compaction` reports policy,
defaults, limits, aliases, scheduling points, and optional stored-session
operations without locking or writing; absent fields on older records mean
unknown, not zero.

Pass only the one-run flags a command accepts (check
`cake <command> --help`) to describe that view without changing defaults: for
example `cake debug config` accepts `--sandbox`, `--add-dir`,
`--skills`/`--no-skills`, `--tools`/`--no-tools`, and `--toolbox`; `cake debug
tools` accepts `--sandbox`, `--tools`/`--no-tools`; `cake debug grants` accepts
`--sandbox`, `--add-dir`, and `--skills`/`--no-skills`; `cake debug skills`
accepts skill selection and budget flags; `cake debug mcp` accepts
`--mcp-config`; `cake doctor` accepts `--json`. Root options such as
`--profile` and `--model` belong before the subcommand; global options
`--no-gate` and the one-run trust flags are accepted only where documented,
and the trust flags are rejected on `sessions`, `usage`, `replay`, `init`,
`schema`, and `trust`.

Probe `cake --help` and `cake debug --help` before relying on a newer command
or field; even on a binary reporting 0.3.0, probe `summary_instructions_file`
support independently (for example, whether `cake debug config --json` exposes
`data.settings.compaction.summary_instructions_file`). A build without adaptive
compaction reports only the legacy `[compaction]` keys. `cake bash check
--diagnostic` has been removed; use the standalone gate's own diagnostic
command (for example `cake-safety-judge check --diagnostic`) and treat its
output as sensitive.

A permission denial usually means the grant or gate is narrower than the
command expects: start with `cake debug grants` and follow
`debugging-cake-sandbox`; for a broken run follow `debugging-cake`.

### Exit behavior and streams

Exit codes: `0` success; `1` agent/tool execution error; `2` authentication,
rate-limit, network, or request-timeout error; `3` invalid input, flags,
configuration, project trust, or missing credentials. A `5xx` or `529` is
retried but exits `1` if it still fails because the provider answered; class `2`
covers auth (`401`/`403`), rate limiting (`429`), request timeouts (`408`), and
transport failures. Settings load failures, project `[[models]]` definitions,
untrusted project authority, and post-trust project prompt failures exit `3`.

`--output-format json` emits one final object; `--output-format stream-json`
emits newline-delimited events. Once a stream-json task has started, ordinary
agent, provider, and tool failures are represented by the final `task_complete`
record and the process exits `0`; an unsatisfied `--output-schema` remains
nonzero, and interruption exits `130`. A hit `max_turns` or `max_tool_calls`
limit is an in-stream outcome: stream-json exits `0`, text and JSON modes exit
`1`. A consumer that closes stdout early (for example `head -1`) is treated as
normal cancellation with exit `0`. `--fail-on-error` makes stream-json use the
failed outcome's exit class (`1` or `2`); the stream shape is unchanged, an
unsatisfied schema exits `1`, broken pipe still exits `0`, and interruption
still exits `130`. A root agent-run prompt or run-only flag combined with a
subcommand exits `3`. Ctrl-C and SIGTERM close the active task with an
interrupted `task_complete`, flush telemetry, and exit `130`.

## Models and profiles

### Global model definitions

```toml
default_model = "openrouter"

[[models]]
name = "openrouter"                  # lowercase letters, numbers, hyphens
model = "openai/gpt-5"               # raw provider model id
base_url = "https://openrouter.ai/api/v1/"
api_key_env = "OPENROUTER_API_KEY"
api_type = "chat_completions"        # or "responses"
max_output_tokens = 8000
context_window = 200000
supports_images = false
reasoning_effort = "high"
stream = true
```

Every model requires `name`, `model`, `base_url`, and `api_key_env`.
`api_key_env` must be a conventional environment-variable name
(`[A-Za-z_][A-Za-z0-9_]*`); a pasted credential is rejected at settings load
and never echoed. Never put secrets in TOML. Optional fields include `api_type`,
`provider`, `provider_headers`, `temperature`, `top_p`, `top_k`,
`max_output_tokens`, `context_window`, `reasoning_effort`, `reasoning_efforts`,
`reasoning_summary`, `reasoning_max_tokens`, `providers`, `supports_images`, and
`stream`. `stream = false` disables SSE request streaming for an unreliable
provider while keeping CLI output unchanged. `supports_images = true` enables
`ReadImage` for that entry; a text-only model never receives the tool or its
image bytes. `context_window` enables budget reporting and context-pressure
classification. Provider certificates verify against the OS trust store; add a
private CA with `CAKE_CA_BUNDLE` or `SSL_CERT_FILE`. A terminal text run can
offer a per-host leaf pin after verification failure; JSON, stream-json, and
other noninteractive runs never prompt.

### Reasoning-effort variants

By default each `[[models]]` entry expands to `name-none`, `name-low`,
`name-medium`, `name-high`, `name-xhigh`, and `name-max`, and the base name
itself remains defined. Set `reasoning_efforts = ["max", "xhigh", "low"]` to
generate only those suffixes, or `reasoning_efforts = []` to generate none.
Generated names are ordinary model names: they work with `--model`,
`default_model`, profiles, compaction, the Bash gate, and gates. Duplicate
levels fail settings load. A generated name colliding with another entry is an
error; with the default set, an explicit entry named `<name>-<level>` replaces
that generated variant. A model whose own name already ends in a level suffix
does not itself expand the default set unless it lists `reasoning_efforts`. A
variant inherits every field from its base; define an explicit `[[models]]`
block for a variant that needs different sampling, token limits, or image
support.

### Profiles

A `[profiles.<name>]` overlays behavior and is selected with
`cake --profile <name>`:

```toml
[profiles.review]
default_model = "openrouter"
directories = ["../standards"]

[profiles.review.skills]
only = ["review"]

[profiles.review.tools]
enabled = ["Read"]

[profiles.review.limits]
max_turns = 10
```

Profiles can overlay `default_model`, `directories`, `sandbox`, `system_prompt`,
`skills`, `tools`, `limits`, `images`, `compaction`, and `[gates.<name>]`, but
they cannot define `[[models]]`. Profiles may narrow a tool selection.

### Session model pinning

Sessions are pinned to the `[[models]]` entry name they were created with,
alongside a sanitized `provider_identity` snapshot (endpoint without query,
query digest, API type, provider strategy, model identity, credential source
kind, and request-shape controls). Resume and fork compare that snapshot with
current settings before reading a credential; a changed endpoint, query, API
type, provider strategy, model identity, credential source, or request-shape
control exits `3` with a non-secret diff. `--allow-session-model-change` accepts
a changed resolution for one resume or fork, warns, and leaves the stored
snapshot unchanged; start a new session for a permanent change. Old sessions
with only a provider model ID resume if that ID matches exactly one entry; use
an explicit `--model <name>` otherwise. Rotating the value behind `api_key_env`
does not invalidate a session because only the variable name is recorded.

## Prompts, AGENTS.md, and resume context

### System prompt and runtime context

Resolution order, first readable source wins:

1. `--system-prompt <PATH>` (CLI)
2. `.cake/system.md`
3. settings `system_prompt` (project or selected profile)
4. `<config>/cake/system.md`
5. the built-in prompt embedded in the binary

An override **replaces** the built-in prompt entirely; it is not appended. In
addition to the system prompt, cake sends separate developer messages for
discovered `AGENTS.md` files, the skills catalog, and a mutable runtime-context
block (working directory, effective sandbox policy, date, platform,
architecture, shell, terminal). `--no-runtime-context` suppresses only that
mutable runtime-context message; it is not a sandbox or security control.

Project `.cake/system.md` is untrusted prompt content, not authority; a project
`system_prompt` path is authority-bearing because it can read arbitrary host
files. `--no-project-config` skips the project prompt, and a symlinked
`.cake/system.md` is skipped. Relative `system_prompt`, `skills.path`,
`directories`, and `[sandbox]` values resolve from the invocation working
directory. Compaction `summary_instructions_file` is different: relative
global values resolve from `<config>/cake`, and relative project values from
the trusted project `.cake/` directory.

### Startup and scoped AGENTS.md

Startup reads these instruction files, in order; non-empty files complement
rather than replace earlier ones:

1. `~/.cake/AGENTS.md`
2. `<config>/AGENTS.md`
3. `./AGENTS.md`

Cake also discovers scoped `AGENTS.md` files lazily from directories a task
enters. After a successful `Read`, `Edit`, or `Write` inside the invocation
working directory, or a `Bash` call whose effective `cwd` is inside it, cake
walks parent-first from that directory toward the working directory and appends
newly encountered `AGENTS.md` files as one Developer message after that tool
batch. The workspace-root `AGENTS.md` is already in startup context and is not
repeated. Each file is injected once per task (and re-injected on first use in
a resumed task). Scoped discovery does not scan shell command text,
`ReadImage`, `BashSession`, MCP, or toolbox output, and ignores paths outside
the working directory.

Scoped instructions apply under their directory and override workspace
instructions for that subtree, but never override user-level
(`~/.cake/AGENTS.md`) or config-level (`<config>/AGENTS.md`) instructions. More
specific nested files win on conflict. Scoped content is capped at 64 KiB per
injection: the crossing file is truncated on a UTF-8 boundary, later files are
named in an omission notice, and injection remains enabled. Scoped files are
not part of the startup `context_identity` snapshot; they are persisted as
ordinary Developer messages.

### Resume, drift, and rebind

A resumed session is bound to the `working_directory` in its header; cake
rebuilds instructions, skills, MCP, project settings, hooks, and tool execution
from that directory. Running `--resume` from a different directory exits `3`
before loading project resources. `--allow-session-cwd-change` accepts the
current directory for one run without rewriting the stored directory;
`--resume --worktree` also requires that flag. `--fork` is not bound and starts
a new session in the invocation directory.

A normal resume compares the rebuilt context with `session_meta.context_identity`
in two stages. Before toolbox/MCP startup, the preflight checks the working
directory and canonical project root, system-prompt source/path/digest,
`AGENTS.md` digests, selected skills and `SKILL.md` digests, MCP configuration
paths, sandbox policy, and the profile's request-shaping settings. A hard
mismatch exits `3` with a field-level diff; `--strict-context-drift` also exits
`3` for preflight warnings. Changing `enabled`, `strategy`, or soft/mid-task
thresholds (including legacy hard aliases) does not trip the context-identity
check; compaction budgets, summary timeout, and summarizer selection remain
request-shaping drift, as do tool, skill, limit, image, and other settings.
After resources load, the full comparison adds the non-MCP tool catalog digest,
the built-in prompt digest, and the tool names of MCP servers started before
the first request; deferred servers that connect on demand do not drift the
session. Sessions without the snapshot warn and skip the check.

A resume or fork may reuse a stored leading prompt prefix only when the prefix
fingerprint matches the current context identity, provider identity is known
and unchanged, stable prompt bytes equal the current rebuild, and runtime
context presence matches. Candidate prefixes are checked newest first. The
runtime-context message is always rebuilt. Any mismatch rebuilds the whole
prefix; `--refresh-context` forces a rebuild for one invocation. An explicit
working-directory rebind records `context_rebind` in telemetry and does not
rewrite stored identity.

On `--resume`, an explicit CLI flag wins; otherwise stored `run_config` choices
(profile, sandbox policy, resolved `--add-dir`/`--toolbox`/`--mcp-config`, tool
and skill selections, an explicit `--system-prompt` path, and
`--no-runtime-context`) are reapplied before settings load. A stored profile
that no longer exists fails settings load; a changed request-affecting profile
definition fails the drift check. Project trust is never inherited: stored
authority-bearing project configuration and extensions still require the
current invocation's trust decision. A flag present with an empty value is an
explicit override (`--tools ''` selects no tools; `--system-prompt ''`
suppresses the stored path). `--fork` does not inherit the parent's
`run_config`.

## Skills

A skill is a directory with a `SKILL.md` whose YAML frontmatter has `name` and
`description`. Cake lists the metadata and the model reads the body on demand,
so `description` is what triggers loading — make it specific. Frontmatter must
be valid YAML; a parse failure names the file, line, and column and the skill
is not loaded. Quote values containing `: `.

Discovery roots and collision precedence:

1. project `.agents/skills/`
2. configured `skills.path` roots, in path order
3. user `~/.agents/skills/`

Project wins on name collision, then configured roots, then user.

```toml
[skills]
disabled = false
only = ["review"]
path = "~/my-skills:/shared/team-skills"
catalog_budget = 16000
description_budget = 400
```

`only = []` permits all discovered skills. `--skills a,b` and `--no-skills`
override for one run. Profiles may overlay `disabled`, `only`, `path`,
`catalog_budget`, and `description_budget`.

Catalog budgets are measured in Unicode characters over the complete rendered
`<available_skills>` XML. `description_budget` defaults to 400 characters; a
longer description is shortened at a word boundary before any skill is removed.
`catalog_budget` when absent reserves roughly 2% of the resolved model's
`context_window` converted at four characters per token, clamped between 1,000
and 64 MiB; a model without a configured window uses 8,000 characters. If the
catalog still exceeds its budget and `SkillSearch` is available, cake omits
entries from the end of discovery order (user before configured before project)
and adds a bounded `<omitted_skills>` notice. A non-empty catalog always retains
its first discovered skill; if the budget cannot fit even one entry, the
catalog is reported over budget rather than emptied. `SkillSearch` searches the
complete discovered catalog by name and description, returns at most five
matches by default (maximum twenty), and returns `SKILL.md` locations, never
bodies. If `SkillSearch` is excluded from tool selection, cake keeps the
complete catalog and logs an over-budget warning instead of making skills
unreachable.

A run receives the catalog only when it can read a `SKILL.md`: `Read` when
selected, otherwise a shell-capable tool such as `Bash` (`cat <location>`). A
run with neither (for example `--no-tools`) gets no catalog. `SkillActivated`
session records are `Read`-only; a skill loaded through Bash is not recorded.

Inspect with `cake debug skills`; it reports the selected skills, scope,
location, `ok`/`over` description status, prompt membership, effective budgets,
rendered size in bytes/characters, estimated tokens, shortened/omitted counts,
and over-budget state. `--skills`, `--no-skills`, `--catalog-budget`, and
`--description-budget` describe one-run overrides.

## Tool selection

```toml
[tools]
enabled = ["Read", "Edit"]   # absent = all tools; [] = no tools
```

Names are case-sensitive registered names: `Bash`, `BashSession`, `Read`,
`ReadImage`, `ReadToolOutput`, `Edit`, `Write`, `ToolSearch`, `SkillSearch`,
and discovered `tb__<name>` / `mcp__<server>__<tool>` names. Selecting `Bash`
also exposes `BashSession`. Selecting `Bash`, any `mcp__*` tool, or any `tb__*`
tool also exposes `ReadToolOutput` so an externalized result remains
retrievable; a selection with no phase-one tool does not add it automatically.
`BashSession` alone is valid but cannot start a command.

The list replaces lower-precedence values; a project selection may only narrow
the inherited selection, and a profile can narrow it further. `--tools a,b`
replaces the whole chain for one run, splits on commas and trims whitespace,
and `--no-tools` wins when both are passed. Unknown or unavailable names warn
and are dropped; they are never registered. Selection is applied after model
capability and sandbox filtering: a text-only model filters `ReadImage`,
`read-only` removes `Bash`, `BashSession`, `Edit`, `Write`, and toolbox tools,
and `[tools] enabled = []` omits tool definitions from provider requests.

`--tool-choice auto|none|required` sets the provider's request-level choice
without changing the exposed tool set; it is ignored when no tools are
exposed, rejected with `--reuse-last-request`, and can interact with compaction
continuation (see below). When a non-empty exact-name selection excludes
`ToolSearch`, permitted deferred MCP tools are registered directly and
`cake debug tools` reports `fallback: "direct"`. `cake debug tools` shows why
each built-in is enabled or filtered and lists toolbox and MCP sources without
probing them.

## Limits, Bash sessions, and images

### Agent-loop and tool limits

`[limits]` accepts positive integers, or `"unlimited"` where the key supports
it. `max_turns` and `max_tool_calls` are off by default; when set they bound
independent resources and whichever fires first stops the loop before starting
a turn or executing a batch that would exceed the cap. The outcome is
`limit_exceeded`, with the last assistant message as a partial result.

```toml
[limits]
max_turns = 10
max_tool_calls = 50
read_default_end_line = 500
read_max_output_bytes = 100000
edit_max_file_bytes = 16777216
read_max_line_bytes = 10000
read_image_max_bytes = 33554432
hook_output_limit = 65536
bash_output_max_bytes = 2088960
bash_session_output_max_bytes = 2088960
bash_session_max = 16
bash_session_max_seconds = 3600
bash_session_exited_ttl_seconds = 600
```

Defaults and behavior:

- `read_default_end_line` defaults to 500; `"unlimited"` reads to EOF.
  `read_max_output_bytes` defaults to 100,000 bytes and truncates on a line
  boundary with a `start_line` resume hint; `"unlimited"` disables it.
  `read_max_line_bytes` defaults to 10,000 bytes per line.
  `edit_max_file_bytes` defaults to 16 MiB and rejects larger input files
  before reading; `"unlimited"` disables the cap.
- `read_image_max_bytes` defaults to 32 MiB for source images (the request
  `[images]` budgets are separate); images whose longest edge exceeds 2048
  pixels are downscaled in memory. `"unlimited"` disables the source cap.
- `hook_output_limit` defaults to 64 KiB per hook invocation.
- `bash_session_max` defaults to 16 concurrent running commands;
  `bash_session_max_seconds` is the hard wall clock per command (3600 s);
  `bash_session_exited_ttl_seconds` retains completed sessions for late reads
  (600 s). Completed sessions are retained up to four times the concurrent cap.
  `bash_read_cap` is a legacy key, parsed but ignored for session output.
- `bash_output_max_bytes` and `bash_session_output_max_bytes` default to the
  shared producer cap, 2,088,960 bytes; values above it are clamped, as is
  `"unlimited"`. Output above the effective cap is replaced by a head/tail
  preview that says it was not retained (Bash also writes it to a secure temp
  file); a session's canonical history retains at most 64 MiB of oversized
  tool-result text, after which later results become not-retained previews.
  Results of at least 16 KiB of UTF-8 text are externalized to the session blob
  store and can be retrieved with `ReadToolOutput` under a session-scoped
  handle.
- Bash's `timeout` is a foreground yield window (default 60 s, clamped to
  1–60): a still-running command or `background: true` returns output plus a
  `bash_…` session ID and continues under the same sandbox. `BashSession.read`
  defaults to a 10 s wait, capped at 600 s; `0` polls. Session IDs do not
  survive a Cake restart.

### Images

```toml
[images]
max_images = 8          # images per request (default 8)
max_bytes = 16777216    # encoded image bytes per request (default 16 MiB)
max_pixels = 24000000   # decoded pixels per request (default 24 MP)
```

Each key is a positive integer; `0`, negatives, and `"unlimited"` are rejected.
The request budget is applied while building the projection, in source order:
each image is downscaled to fit (longest edge 2048) when possible, and an image
that would exceed the aggregate count, byte, or pixel budget is omitted with an
`[image omitted: <reason>; <media>, <dimensions>, <bytes> bytes; <advice>]`
marker. Admission is prefix-extending so provider prompt caches remain usable;
a request never fails because of an image budget. Supported codecs are PNG,
JPEG, GIF, and WebP; an animated image keeps its first frame when downscaled.
A pinned image that cannot be reduced below a per-image limit fails rather
than being omitted, and compaction selection must preserve pinned images. A
model with `supports_images = false` never sees `ReadImage`; stored images are
omitted from requests on resume with one stderr warning and remain in history.
Serve prompt attachments are stricter: an accepted prompt whose images would
not fit is rejected before acceptance, and a queued prompt that later cannot
fit is recorded as audit-only `undelivered: true` and fails its task; see
`cake serve` behavior in the CLI help.

## External Bash gates

Cake contains **no in-process judge, rubric, provider client, or TypeSafe
client**. Bash commands are checked by the ordered external gate pipeline
configured under `[tools.bash]` and `[gates]`. Gates are trusted executables
that run unsandboxed with Cake's ambient host authority, outside the Bash
sandbox. Only enable gates and gate configuration you trust.

```toml
[tools.bash]
gates = ["safety"]

[gates.safety]
command = "cake-safety-judge"
transport = "stdio"        # stdio or oneshot
mode = "enforce"           # enforce, shadow, or off
timeout_secs = 45          # per-check deadline, minimum 1 (default 30)
startup_timeout_secs = 10  # describe/init deadline, minimum 1 (default 10)
fail = "closed"            # closed or open
short_circuit_on_allow = false
allowlist = ["git status --short"]
env = ["EXTRA_VAR"]
models = ["judge"]         # [[models]] names; "default" is reserved
config = { model = "judge", rubric_file = ".cake/judge-rubric.md" }
```

- `command` is required. A value with a path separator resolves from the
  invocation working directory; a bare name resolves on `PATH`. `args` are
  inserted before `describe`/`serve`. The table key is the local instance name,
  which may differ from the executable's described name so one binary can be
  configured twice with different `config`.
- `transport` is `stdio` (one long-lived process per run) or `oneshot` (one
  process per check); the gate's `describe` must declare it. `mode` is
  `enforce` (changes authorization), `shadow` (records its would-be decision
  and never changes authorization; requires the `shadow` capability), or `off`
  (removed without deleting config). A profile may set `mode = "off"` to drop
  one gate.
- `fail = "closed"` blocks on a per-check failure; `open` records a failed-open
  decision and continues. A `describe` or `init` startup failure is always
  pipeline-fatal and removes `Bash`/`BashSession` for the run regardless of
  `fail`, unless an explicit bypass is active.
- `allowlist` holds exact normalized `input.command` strings whose `block`
  from this gate is overridden to allow; the command is still checked by every
  gate, the override is recorded, and failures, protocol errors, and the
  no-gate rule are never overridden. `env` names extra environment variables
  (the credential variable names for resolved models are passed
  automatically); never put credentials in `config` or JSON. `models` requires
  the gate's `resolved-models` capability and environment-backed models; a
  `default` model is omitted for a file-backed credential rather than leaking
  a path. `config` is gate-defined JSON capped at 64 KiB.
- `short_circuit_on_allow` lets an `allow` decision that sets `short_circuit`
  stop later enforce gates; `warn` and `abstain` never short-circuit.
- Protocol: the gate answers `describe` with `cake-gate/1` metadata, `init`
  with `ready`, and each check with one decision (`allow`, `warn`, `block`, or
  `abstain`) or an `error` frame. Gate processes are bounded, restarted after
  crashes/timeouts, and disabled for the run after two consecutive process-level
  failures; later checks follow `fail`. Shutdown is best effort.
- A profile `[profiles.<name>.tools.bash] gates` replaces the list and a
  profile `[profiles.<name>.gates.<name>]` merges field by field, with `config`
  merging key by key. `env`, `models`, and `allowlist` overlays replace; the
  legacy judge `allowlist` keeps union behavior.

### Selection, no-gate rule, and bypasses

- An explicit `[tools.bash].gates` list wins, including an explicitly empty
  list. With no explicit list, cake selects the implicit `safety` gate running
  `cake-safety-judge`. If that auto-selected executable is absent from `PATH`,
  cake prints one warning and runs Bash under the OS sandbox without an external
  command gate. Listing `safety` explicitly makes an absent command fail closed.
- A listed gate name with no `[gates.<name>]` table, an unknown transport,
  mode, or fail, a missing command, or an invalid timeout/env/config is a
  settings error at load (exit `3`) unless explicitly bypassed. A selected gate
  that fails `describe` or `init`, or cannot resolve/start, is a startup
  failure: Bash and BashSession are removed for the run. When the auto-selected
  safety command is present but fails `describe`/`init`, the no-gate rule
  removes Bash and BashSession rather than silently downgrading.
- **No-gate rule:** if an explicit selection or profile leaves no usable
  `enforce` gate covering `pre_tool`/`bash.exec`, `Bash` and `BashSession` are
  removed from the registry with one startup diagnostic; cake never falls back
  to running ungated. `gates = []` means no gates and triggers this rule.
- `CAKE_GATE=off`, `--no-gate`, and legacy `CAKE_JUDGE=off` are explicit recorded
  bypasses: no gate process starts, every Bash call records a bypass, and the
  OS sandbox still applies. Only the exact value `off` disables the pipeline;
  `--no-gate` wins over the environment. A bypass skips only post-parse
  structural validation, not TOML or unknown-key errors.
- Because a gate approval is never a sandbox bypass, a `block` prevents the
  command and a `warn` runs it with the gate's guidance prepended.

### Migrating from the legacy judge

`[tools.bash.judge]` is accepted for migration only. There is no in-process
judge, model call, rubric, or TypeSafe evaluation. With no explicit
`[tools.bash].gates` list, cake translates the legacy table into the implicit
`safety` gate's `config`:

- `model` → the gate's `config.model` and model descriptor name (`default`
  means the run's resolved model);
- `timeout_secs` + `retry_budget_secs` → the gate's per-check `timeout_secs`;
- `rubric_file` → `config.rubric_file` (relative paths resolve from the
  invocation working directory; the external gate reads the rubric);
- `allowlist` → that gate's exact-command allowlist;
- `[tools.bash.judge.typesafe]` → `config.typesafe`, with
  `TYPESAFE_AI_API_KEY` added to the gate environment when present.

`enabled = false` and `CAKE_JUDGE=off` remain global migration bypasses.
When an explicit `gates` list is present, the legacy judge table is ignored,
including its `enabled` flag; use `--no-gate`/`CAKE_GATE=off` for a bypass. An
invalid legacy model is ignored only when an explicit gate selection or a
legacy bypass is active. The standalone gate owns its rubric, prompt, provider
calls, retries, verdict vocabulary, and TypeSafe behavior; write a rubric only
for that gate. The old verdict codes and `--diagnostic` belong to the past
in-process implementation and are not Cake surfaces. `builtin-safety` is
rejected at load time.

### Script collection versus `cake bash check`

Before Bash spawns, Cake may collect one directly referenced script for a
literal `bash`, `sh`, `zsh`, `dash`, `ksh`, `ksh93`, `ash`, `mksh`, or `pdksh`
invocation (including `/bin/` and `/usr/bin/` spellings, quoted paths, and
optional `--`). It reads one regular UTF-8 file of at most 32 KiB under the
configured Read grants and sends its contents to the selected gate as
untrusted script evidence. Missing, denied, oversized, binary, non-UTF-8, or
unreadable recognized files fail closed before a gate request is sent. The
model-visible note says only that the script was collected; it does not claim
the gate inspected it. Interpreter flags, expansions, wrappers, nested
dependencies, and other shell forms are not inspected. Emergency bypass skips
collection.

`cake bash check -- <command>` runs the configured pipeline (including shadow
gates) **without executing the command and without collecting host files**, so
its verdict can differ from a real Bash preflight. It exits `3` with the
no-gate diagnostic when the pipeline has no usable enforce gate unless
explicitly bypassed (then `0`, `bypassed: true`); an absent auto-selected safety
command is treated as a bypass with the warning. Verdicts, allowlist overrides,
and bypasses exit `0`; gate failure classes exit `2` for timeout, network, auth,
and rate limit, `1` for transport, malformed, refusal, protocol, crash,
unsupported, and internal, and `3` for configuration. `--diagnostic` is
rejected; use the standalone gate's diagnostic and treat its output as a
session transcript. `cake bash check --json` is a metadata-only gate-decision
document.

Inspect and diagnose the pipeline with `cake gates list` (configured and
auto-detected gates, command resolution, transports, modes, timeouts, declared
phase/action coverage; informational and exits `0` when settings load, even
when a gate is broken) and `cake gates doctor [-- <command>]` (runs `describe`
and `init`, reports missing commands, unlisted tables, protocol/capability
mismatches, unresolved models, file-backed model issues, missing environment
variables, and the no-gate condition; exits `0` healthy, `1` configuration or
coverage problem, `2` gate process failure, `3` settings load error; with `--`
it also runs one check and may spend tokens, but never executes the command).

## Hooks

Hooks are trusted commands configured in load order:

1. `<config>/cake/hooks.json`
2. `.cake/hooks.json` (requires project trust)
3. `.cake/hooks.local.json` (requires project trust)

Files append in that order and must declare `"version": 1`. Missing files are
ignored; malformed files stop startup. Project-local hooks should normally be
committed only when every project user is expected to trust them. Hooks run
outside the model tool sandbox with the project root as cwd (or the invocation
working directory when no project root applies), with Cake's ambient authority.
Hook stdout and stderr are bounded by `[limits].hook_output_limit` (default
64 KiB). Do not enable hooks you have not reviewed.

Supported events: `SessionStart`, `UserPromptSubmit`, `PreToolUse`,
`PostToolUse`, `PostToolUseFailure`, `Stop`, `ErrorOccurred`, and `SessionEnd`.
Matchers are accepted only for `SessionStart`, `PreToolUse`, `PostToolUse`, and
`PostToolUseFailure`; omit `matcher` for the other events. For matcher-capable
events, a missing matcher or `"*"` matches all sources and `|` separates exact
matches. Each hook receives one JSON object on stdin with common fields
(`session_id`, `task_id`, `transcript_path`, `cwd`, `hook_event_name`, `model`,
`timestamp`). Tool events add tool identity and parsed `tool_input` plus raw
`tool_input_json`; post-tool events add the result; `SessionEnd` adds `reason`
(`success`, `error`, or `interrupted`). Hook timeout defaults to 60 s, clamped
to 1–600 s.

Behavior from exit status and stdout:

- exit `0`, empty stdout → continue;
- exit `0`, stdout is a JSON decision → act on it;
- exit `2` → block;
- any other failure → logged and ignored unless `fail_closed` applies.

Decision JSON:

```json
{
  "continue": true,
  "permission": "allow",
  "reason": "why",
  "updated_input": {},
  "additional_context": "extra model context",
  "follow_up": false
}
```

`continue: false` stops and has highest priority. `permission` overrides
`decision`; `deny`, `block`, and `ask` all block because Cake has no interactive
ask flow. `PreToolUse` may return one `updated_input` object, which cake
revalidates before the tool acts on it. Any event may add
`additional_context`. A failing hook is logged and ignored unless `fail_closed`
applies; `SessionEnd` is always best-effort and never changes the task outcome,
output, or exit code.

`Stop` runs after every successful turn. A `Stop` hook may return
`follow_up: true` with non-empty `additional_context` to request one more
agent turn in the same invocation. Cake appends the context as a synthetic user
message whose first line is `[Stop hook follow-up]`, then runs the request
again; the earlier assistant message is an intermediate result. The cap is one
follow-up per task; the `Stop` payload carries `follow_up_index` (follow-ups
already run) and `max_follow_ups`, so a hook can stop asking before the cap.
Cake skips the follow-up when `--output-schema` is set, context is empty, the
budget is spent, or after an error, cut-off, limit, or interrupt. In text mode
the intermediate response is printed with a stderr marker; JSON keeps the final
assistant message in `result` and adds `intermediate_results` only when a
follow-up ran; stream-json records the synthetic user message and response as
ordinary message records.

`SessionEnd` runs at most once per root invocation after the send result or an
early setup failure is known, with `reason` `success`, `error`, or
`interrupted`; it is best-effort and a failing or invalid hook never changes
the invocation outcome. A completed dispatch is never repeated. A `cake serve`
owner makes `SessionStart` and `SessionEnd` process-scoped (executed once for
the process, not once per task), while `UserPromptSubmit` and `Stop` remain
task-scoped with task IDs that change between tasks. In one-shot runs,
`SessionEnd` and `task_complete` run once at the end. `ErrorOccurred` is a
lifecycle hook; pre-request failures may abort the invocation, while
post-result hooks cannot replace an existing model or tool outcome.

## Toolbox tools

An executable becomes a model tool by answering `TOOLBOX_ACTION`. Discovery
order:

1. `CAKE_TOOLBOX` colon-separated directories (when set and non-empty; this
   replaces the global default),
2. `<config>/cake/tools` as the global default when `CAKE_TOOLBOX` is unset,
3. repeated `--toolbox` directories,
4. the active project's `.cake/tools` directory (the active worktree's
   `.cake/tools` under `--worktree`).

An explicitly empty `CAKE_TOOLBOX` suppresses only the global default scan;
`--toolbox` and project-local directories are still scanned. Relative
`CAKE_TOOLBOX` and `--toolbox` entries resolve from the invocation directory.
Earlier directories win name conflicts. Hidden files, `.md`/`.txt` files,
directories, and non-executable files are skipped. Under `--no-project-config`,
directories inside any checkout's `.cake/` tree are filtered out, including
explicit paths. Under `--sandbox read-only`, toolbox discovery is skipped
entirely. Project `.cake/tools/` executables require project trust and broken
tools are skipped with a warning rather than blocking startup.

Protocol:

- `TOOLBOX_ACTION=describe`: print JSON (`args` map or a draft 2020-12
  `inputSchema` object) or line-based text (`name:`, `description:`,
  `path: string? ...`, `replay: safe|never`). Descriptions are bounded and
  timed out; invalid, duplicate, or unencodable tools are skipped. Registered
  names use the prefix `tb__<name>` and names use letters, numbers, `_`, or `-`.
  `replay` defaults to `never` and is a future-replay hint only.
- `TOOLBOX_ACTION=execute`: JSON-described tools receive the raw argument object
  on stdin; text-described tools receive `key=value` lines (line breaks in
  names/values are rejected). Stdout becomes the model-visible tool result;
  non-zero status is an error. Output above the shared producer cap is not
  retained and returns a bounded preview with a marker. Execution time and
  stderr are bounded, and timeout kills the process group.
- The process runs in the session working directory with `AGENT=cake`,
  `AI_AGENT=cake`, and the session id in `CAKE_THREAD_ID` and `AGENT_THREAD_ID`.
  Toolbox executables are trusted and unsandboxed; calls may run concurrently,
  and Cake cannot infer mutation targets for same-path serialization. Validate
  your own arguments at execute time; the advertised schema is validated at
  describe time.

`cake debug tools` lists discovered directories and executable candidates with
`unprobed` status without running `describe`.

## MCP servers

Cake is an MCP client over **stdio** only (HTTP transports are not implemented).
Server definitions use the ecosystem `mcpServers` JSON shape:

```json
{
  "mcpServers": {
    "safari-mcp": {
      "command": "/usr/bin/safaridriver",
      "args": ["--mcp"],
      "description": "Safari browser automation",
      "hint": "Enable remote automation in Safari first.",
      "exposure": "deferred",
      "timeout_secs": 60,
      "env": {
        "API_KEY": "${MY_SERVICE_API_KEY}",
        "REGION": "us-east-1"
      }
    }
  }
}
```

Sources resolve in increasing precedence, with later files replacing earlier
servers of the same name:

1. `<config>/cake/mcp.json` (user-owned)
2. `.cake/mcp.json` (requires project trust)
3. each `--mcp-config <path>` in command-line order

A missing auto-discovered file is ignored; a missing, unreadable, or malformed
explicit `--mcp-config` is an input error and exits `3`. Malformed
auto-discovered files, unsupported transports, and invalid entries warn and
skip only the affected file/server. `--no-project-config` also ignores an
explicit `--mcp-config` inside a checkout's `.cake/` tree.

Entry fields: `command` (required), `args`, `env`, `disabled`, `timeout_secs`
(per request, default 60, clamped 1–3600), `description` (one line shown in the
model's MCP server summary), `hint` (display-only human guidance, one line up to
200 characters), `exposure`, and `type` (must be `stdio` when present; `url` is
rejected with a warning). Server names are 1–32 ASCII letters, digits, `_`, or
`-`. In `env`, a whole value of the form `${NAME}` copies that variable from
Cake's environment at launch; the name must match `[A-Za-z_][A-Za-z0-9_]*`.
Malformed references or an unset variable prevent only that server from
starting; an empty variable is set. Other values are literal (including
`Bearer ${TOKEN}`); `command` and `args` are unchanged. Only variable names are
reported by diagnostics, never values. Servers inherit Cake's environment plus
the configured `env`, `AGENT=cake`, and `AI_AGENT=cake`.

`exposure` controls when and whether tools reach the model:

- `deferred` (default): the server is not started at invocation time; the
  prompt shows only the server's name and description with tools marked loading
  on demand. The first `ToolSearch` that can use the server connects it and
  builds a searchable catalog; `ToolSearch` ranks registered names,
  descriptions, and argument-schema text, returns at most five matches by
  default (twenty maximum), and activates selected definitions for the next
  turn. A search may include an optional `server` argument to connect only one
  server. Each successful activation is recorded as `mcp_tools_activated` and
  restored on resume/fork. A failed deferred connection stays settled for the
  run and reports a stable reason.
- `direct`: every discovered tool is registered eagerly and listed with the
  other tools.
- `hidden`: neither started nor shown to the model.

`[tools].enabled` and `--tools` select MCP tools by registered name
(`mcp__<server>__<tool>`, with provider-invalid characters replaced by `_` and
long names truncated with a stable hash suffix). When the exact-name allowlist
excludes `ToolSearch`, Cake starts deferred servers eagerly and registers the
permitted tools directly; if another tool owns `ToolSearch`, it also falls back
to direct registration with a warning. A server reporting
`notifications/tools/list_changed` is re-listed before the next model request,
replacing its tool surface; a failed re-list keeps the previous tools until the
next notification. Supported protocol eras are legacy `initialize`
(`2025-11-25`) and modern per-request metadata (`2026-07-28`); resources,
prompts, sampling, elicitation, roots, tasks, extensions, HTTP, and OAuth are
not implemented.

A server that fails to spawn, handshake, or list tools is skipped without
stopping the run or affecting other tools. Failures carry a `stage` (`spawn`,
`initialize`, `protocol`, `tool_list`, or `connection` for a previously
connected server that closed) and a bounded `reason` code (`missing_executable`,
`spawn_failed`, `initialize_timeout`, `initialize_failed`,
`protocol_unsupported`, `protocol_failed`, `tool_list_failed`, or
`connection_lost`). `cake debug mcp` connects and reports servers, tools,
exposure, `description`, `hint`, and failure fields; `cake mcp list` and
`cake mcp get` resolve definitions without starting servers. One-shot and
deferred-connection failures print a human warning with the configured `hint`
on stderr; hints are never sent to the model, executed, or treated as proof of
an authentication failure. Server stderr is drained in bounded chunks and is
never logged, displayed, stored, or included in model context (it can contain
credentials). A server that prompts on stdin or opens a browser during
initialization can hang until timeout; configure a noninteractive mode in a
terminal first. Under `--sandbox read-only`, no MCP server is started. Project
`.cake/mcp.json` is authority-bearing and requires trust. MCP servers run as
trusted unsandboxed executables, and `exposure` controls model visibility only.

Manage the user-owned global file with `cake mcp add <name> ...`,
`cake mcp list`, `cake mcp get <name>`, and `cake mcp remove <name>`; `add`
accepts `--description`, `--hint`, `--exposure`, `--timeout-secs`, and `--env`,
and replaces an entry of the same name. These commands edit only
`<config>/cake/mcp.json` atomically with owner-only permissions and preserve
other keys and entries.

## Compaction

`[compaction]` configures adaptive automatic compaction for persisted CLI and
serve sessions. In Cake v0.3.0 **`enabled` defaults to `true` for supported
persisted sessions** (nonzero conversation-model `context_window`, a resolvable
summarizer, and a valid summary backend). An explicit `enabled = true` keeps
the fail-before-start errors when those conditions fail; `enabled = false`
disables creation on every session, while existing checkpoints still restore
and are used. Thresholds still resolve and validate while disabled. Read
`.data.settings.compaction.enabled` from `cake debug config --json` rather than
assuming a default.

All keys are optional and override per key: project profile > global profile >
project `[compaction]` > global `[compaction]`. Values are positive integers
(no `"unlimited"`); percentages are 1–99. Legacy aliases migrate:
`trigger_tokens`/`threshold_percent` → soft line;
`hard_tokens`/`hard_limit_tokens`/`hard_percent`/`hard_limit_percent` → the
best-effort mid-task line (changed semantics). Canonical keys beat aliases in a
source; tokens beat percentages for a line; an inherited token still beats a
higher-precedence percentage. `strategy` is `auto` (default), `continuation`,
or `transcript`; separate summarizer keys (`model`, effective `profile`
`default_model`, `reasoning_effort`), `--output-schema`, or forced
`--tool-choice required` force transcript under `auto` and fail explicit
`continuation`. Runtime fallback is only for `limit_exceeded`.

Thresholds resolve against the conversation `context_window`: soft default
`min(25% of window, 80,000)`; mid-task default `min(80% of window, safety - 1)`
(raised to `soft + 1` when needed); derived safety
`window - max(floor(window * 10 / 100), 1)`; ordering `soft < mid_task <
safety`. Explicit lines at or above safety fail validation even while
disabled. The preferred post-compaction target is `floor(3 * soft / 4)`;
mid-task, safety, and `overflow` recovery may accept `floor(3 * mid_task / 4)`;
every checkpoint must reduce estimated input by at least 10% or report
`no_fit`. `keep_recent_tokens` defaults to 20,000 (clamped to `window / 4`),
`summary_tokens` to 4096 (clamped to `window / 16`), and
`summary_timeout_secs` to 180; best-effort mid-task and pending next-task
attempts get at most half.

`summary_instructions_file` **replaces** the built-in base summary
instructions; Cake still appends its mandatory visible-budget, return-only,
corrective, and validation instructions. Defaults ask for a self-contained
handoff preserving goals, constraints, decisions, progress, verification,
artifacts, remaining work, and references to plans or handoff documents. A
project value must resolve inside the trusted project `.cake/` directory to a
regular manifest-covered file without symlink traversal; relative global values
resolve from `<config>/cake`; files over 1 MiB, unreadable, non-regular, or
invalid UTF-8 fail. Provenance records `builtin` or `custom` plus a SHA-256,
never prompt text or the path. The setting is authority-bearing because it
reads host text into future context. Probe support for this field
independently even on 0.3.0 (for example, whether `cake debug config --json`
exposes `data.settings.compaction.summary_instructions_file`); see
[Diagnostics](#diagnostics).

Schedule soft compaction after a successful persisted task (after any `Stop`
follow-up, before `task_complete`), mid-task best-effort before a request below
safety, mandatory safety before every request, and at most one `overflow`
checkpoint/retry per invocation after provider pressure. A failed optional
attempt arms a persisted next-task retry latch and preserves the answer and
task success; a safety failure stops with raw history preserved. After a
non-committed optional or mid-task attempt, further optional attempts are
suppressed until projection growth reaches the current growth: base
`max(line / 10, 1)`, doubling after each consecutive transient timeout or
provider failure up to 4× base, and resetting to base after a non-transient
outcome. A commit clears all suppression and failure history; task completion
clears mid-task suppression. Suppression and retry state survive resume.
`cake debug compaction [--session <UUID>]` reports policy, scheduling, stored
operations, `retry_state`, and simulated projection decisions; absent fields
are unknown, not zero.

Use one compactor per session, never both native compaction and `cake-compact`.
To switch, set `enabled = true`, stop `cake-compact run`, and resume; wrapper
checkpoints remain restoreable. To roll back, use Cake v0.2.0 with the wrapper
and set `enabled = false` (Cake v0.3.0 removed the `cake sessions checkpoint`
command the wrapper needs). See [reference/compaction.md](reference/compaction.md)
for complete field tables, alias precedence, scheduling points, diagnostics,
and build fallbacks.

## Worked workflow for "configure yourself for task X"

1. **Classify X:** prompt/tone, a bundled mode (profile), a repeatable
   procedure or knowledge (skill), a callable capability (toolbox tool or MCP),
   policy (hook, gate, sandbox grant), or durable project facts (`AGENTS.md`).
   Most cases are "profile + system prompt".
2. **Read current state** so you extend rather than clobber: existing
   `.cake/settings.toml`, `.cake/system.md`, `.cake/hooks.json`,
   `.cake/tools/`, `.cake/mcp.json`, `.agents/skills/`, `AGENTS.md`, plus the
   global `<config>/cake/` files, `~/.agents/skills/`, and project trust status.
   Run `cake init` first if there is no `.cake/`.
3. **Write the smallest set of files** that gets X. Project files are writable;
   global files need the user's manual edit or an explicit writable grant (see
   "Default filesystem access and sandbox policy"). Prefer a file reference
   (`system_prompt = "..."`) over an unmanaged prompt, and a toolbox tool over
   a hook when the model should call the behavior. Use global-only `[[models]]`
   and select them by name; never put secrets in TOML.
4. **Hand trust to the user** if project files contain authority-bearing
   settings, hooks, toolbox tools, MCP servers, or gates: inspect with
   `cake trust --status`, show the exact authority list and files, and let the
   user decide whether to run `cake trust`. Never persist trust automatically;
   after any authority edit, ask for a new user decision.
5. **Validate cheaply:** unprobed inventories are `cake doctor`, `cake debug
   config`, `cake debug grants`, `cake debug tools`, `cake debug skills`,
   `cake debug compaction`, and `cake gates list`; `cake debug mcp` (connects
   to servers), `cake gates doctor` (starts gates), and `cake bash check` (runs
   the gate pipeline) are active probes. Unknown keys warn. Pass only flags the
   command accepts (`cake --help` and `cake <command> --help`). For a permission
   denial, compare `cake debug grants` with the failing invocation before
   changing a grant.
6. **Hand off explicitly:** state which files you wrote, what the user must
   review or run, and the exact re-run command (often `cake --resume <UUID>
   "..."` or a new run). Settings, profiles, hooks, startup `AGENTS.md`, and
   MCP/toolbox discovery changes apply on the next invocation; skill bodies
   and newly reached scoped `AGENTS.md` files are read on demand and may affect
   the current run.

## Stop rules

- Do not write config the task does not need. Every hook, gate, toolbox tool,
  MCP server, and writable grant is trusted code or authority the user must
  review; prefer the least powerful artifact.
- Do not put secrets in TOML or gate/MCP JSON; use `api_key_env` and
  environment variables.
- Do not claim a startup-loaded edit changes the current invocation: settings,
  profiles, hooks, startup `AGENTS.md`, and MCP/toolbox discovery load at
  startup. A skill body read later or a scoped `AGENTS.md` first reached in a
  touched directory can affect the current run; state which case applies
  rather than claiming all mid-run changes are impossible.
- Do not claim you wrote a global file when the default grants make it
  read-only. State the manual edit or grant the user must apply, and do not
  silently widen the sandbox yourself.
- Do not enable an in-process judge; Cake has none. Configure an external gate
  for the user to review and trust explicitly, and never treat a gate approval
  as a sandbox bypass.
- Do not assume a different trust record, worktree, or checkout, and never
  persist trust automatically: trust is keyed to the canonical project root,
  revalidated every invocation, and requires a fresh user review when changed.
