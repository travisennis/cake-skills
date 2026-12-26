---
name: debugging-cake-sandbox
description: 'Diagnose sandbox denials in cake: `Operation not permitted (os error 1)`, `Permission denied`, or sandbox-init errors when a command works outside cake but fails in the Bash tool; Git/SCM/SSH metadata, keys, and agents; cargo/flock/fcntl behaving differently under cake; a nested `cake` process failing at startup; or mentions of Seatbelt, sandbox-exec, Landlock, `--sandbox`, or `CAKE_SANDBOX`.'
---

# Debugging Cake Sandbox Denials

Use this when a command works outside cake but fails inside the Bash tool with
`Operation not permitted`, `Permission denied`, `os error 1`, or an explicit
sandbox-initialization error. Cake uses macOS Seatbelt and Linux Landlock
differently, so identify the platform before tracing or changing anything.

This procedure diagnoses **filesystem enforcement**. Cake's Bash sandbox does
not restrict network access, and environment variables are not path-bounded.
The configured external command-policy gate is a separate pre-spawn layer:
its blocks and fail-closed rejections are not OS sandbox denials, and an
approval never bypasses the OS sandbox. `danger-full-access` removes only
Bash's OS profile; it does not widen the in-process grant table or disable the
credential denylist, and the configured gate still runs.

## 1. Establish the failure

Record: the OS, the cake invocation and `--profile`, the working directory,
the selected `--sandbox` policy, `CAKE_SANDBOX`, any `--add-dir` arguments,
configured `directories`, `[sandbox].read_only` and `[sandbox].writable`,
`--worktree`/skill selections, whether project authority was trusted, the
failing command, the complete stderr, and the exit status.

Check whether an environment value changed enforcement:

```bash
printf 'CAKE_SANDBOX=%s\n' "${CAKE_SANDBOX-<unset>}"
```

An explicit `--sandbox` value wins. Without one, `CAKE_SANDBOX=off`, `0`,
`false`, or `no` selects `danger-full-access`; every other value leaves
sandboxing enabled. `CAKE_SANDBOX` cannot select a policy name, so only an
explicit `--sandbox` selects `read-only`, `workspace-write-interactive`, or
`workspace-write`.

Policy effects to establish first:

- `read-only`: writable non-temp grants are demoted to read-only, and the tool
  registry removes `Bash`, `BashSession`, `Edit`, `Write`, toolbox tools, and
  MCP servers. `[tools].enabled` and `--tools` cannot re-add a policy-filtered
  tool. There is no Bash command to trace under this policy; inspect
  `cake debug tools --sandbox read-only` and `cake debug grants` instead.
- `workspace-write`: the default. The workspace, validated linked-worktree Git
  directories, configured writable directories, managed temp paths, user
  skill root, and built-in toolchain caches may be writable.
- `workspace-write-interactive`: identical path grants, tool set, and gate
  behavior to `workspace-write`, plus the macOS `lsopen` and
  `appleevent-send` capabilities. Launched applications run outside Cake's
  sandbox. On Linux it behaves as `workspace-write`.
- `danger-full-access`: Cake applies no Bash OS profile, but in-process file
  tools keep the same grants and credential denylist, and the gate remains
  active. It is not a repair or a diagnostic default.

Re-run the same command from the same directory with the same policy and
grants. Set `RUST_LOG=cake=debug` on the cake process when logs are needed;
Cake writes logs in its data/log root (`~/.cache/cake/` by default, or under
`$CAKE_DATA_DIR`). Treat debug logs as sensitive.

Classify the result:

- A command that also fails outside cake is **not** a cake sandbox denial.
- A cake message naming `BLOCKED`, gate unavailability, or a removed Bash
  tool is the **external policy gate**, not the OS sandbox. Diagnose the gate
  separately; a command-policy rejection happens before spawn.
- A message saying the sandbox is unavailable or could not be initialized is
  an **initialization** failure, not a missing path grant.
- On Linux, `[Possible sandbox restriction]` is suspected, because Landlock
  and ordinary filesystem permissions both surface as EACCES. On macOS, a
  confirmed Seatbelt denial is marked `[Sandbox restriction]`.

Do not run the failing command through an unsandboxed shell, a fresh
unsandboxed agent session, or `danger-full-access` to classify it unless the
user explicitly authorizes that comparison. Such a comparison removes the OS
boundary and is not the repair; never use it to access or transfer
credentials.

## 2. Branch by platform

### macOS: Seatbelt

Cake passes the generated Seatbelt profile inline:
`/usr/bin/sandbox-exec -p <profile> bash -c <command>`. Its startup
availability probe also uses `sandbox-exec -p` with an inline profile. Cake
creates **no temporary `.sb` file**. Do not look for one, and do not use
`sandbox-exec -f` with a staged profile.

Grant paths and their read/write kind are frozen when the grant table is
constructed at startup; the Seatbelt profile is generated lazily on the first
Bash call and cached for the run. It is one process argument: a profile
exceeding the OS argument limit fails before Bash runs rather than falling back
to a file. A path that changes kind after grant construction keeps its startup
grant class.

`/usr/bin/sandbox-exec` missing, spawn failure, or `sandbox-exec:
sandbox_apply` on stderr means the command never ran and Cake failed closed.

The **nested-Seatbelt fallback** is different: when Cake's startup probe
reports `sandbox_apply: Operation not permitted` (Cake is already inside
another Seatbelt sandbox), Cake warns, applies no child profile, and relies
on the inherited parent sandbox. The parent policy may be more or less
restrictive. A nested `cake` process hits this fallback too; §6 covers its
separate startup failures.

To trace a confirmed Seatbelt denial:

1. Reproduce with `RUST_LOG=cake=debug` and locate the log record beginning
   `Generated sandbox profile:`. Copy the complete profile text that follows
   into a shell variable. No temporary profile path exists; the profile is
   logged only because it was passed inline to `sandbox-exec`.
2. Create a private, owner-only diagnostic directory (for example
   `umask 077; trace_dir=$(mktemp -d)`) and add a trace destination such as
   `(trace "<trace_dir>/seatbelt.log")` to the copied profile while retaining
   `(version 1)` followed by `(deny default)` as the first policy lines. Never
   turn the profile into `allow default`.
3. Replay only the same authorized, credential-free failing operation from
   the same working directory and environment under the same policy:
   `/usr/bin/sandbox-exec -p "$profile" bash -c '<same-command>'`. Keep the
   profile inline with `-p`; do not stage it in a shared writable directory,
   do not use `-f`, and do not run the command unsandboxed.
4. Inspect the private trace for the denied operation and canonical path.
   Watch symlink spellings such as `/tmp` versus `/private/tmp`. The trace
   records paths and file operations, not file contents, but those paths are
   still sensitive metadata: redact them, delete the trace, and do not attach
   it or the profile verbatim to a report.

If no generated profile appears, check whether the nested fallback skipped
profile generation instead of treating the parent policy as Cake's profile.

### Linux: Landlock

Cake writes no profile file on Linux. When the grant value is constructed,
the parent opens every existing grant path once with `O_PATH` and retains
those descriptors in the sandbox configuration. Immediately before `exec`,
the parent builds the Landlock ABI V5 ruleset and adds read/write rules for
writable grants plus standard device rules, and read/execute rules for
read-only grants, all against the retained descriptors. After `fork()` the
child `pre_exec` closure only moves the inherited ruleset and calls
`restrict_self`; it performs no filesystem discovery or path reopening. Cake
requires `FullyEnforced` and fails closed on `PartiallyEnforced` or
`NotEnforced`.

Retained descriptors prevent retargeting a configured alias after startup
from moving an effective grant. A grant path that was missing when grants
were resolved had no descriptor and receives no Landlock rule. The lexical
and canonical path lists remain for diagnostics and path predicates, not as
enforcement aliases.

Messages beginning `Linux sandbox unavailable` or `Failed to configure`,
`create`, `add`, or `restrict` identify setup/enforcement failures. Confirm
kernel and Landlock support rather than widening paths.

A command that starts and then gets `Permission denied` needs pathname
diagnosis:

1. Reduce the failing command to the smallest read, write, create, rename,
   remove, or execute operation that still fails under the same policy.
2. Inspect the command's own verbose output first; package managers usually
   name the cache, lock, registry, or config path they could not access.
3. If still unclear, run a **credential-free** failing command through
   `strace -f -e trace=%file` as the Cake Bash command under the same policy.
   A trace of an outside-cake reproduction has no Cake rules and cannot
   reveal their denial. Do not look for an `.sb` file or a Landlock profile
   trace; neither exists.
4. Landlock does not grant a separate file-lock class. An `flock`/`fcntl`
   error is not evidence for a Seatbelt-style `file-lock` rule on Linux; find
   the path and the underlying filesystem operation first.
5. Landlock does not restrict `access(2)`, so `test -r` and `test -w` can
   succeed while the actual read or write is denied. Verify with a real
   operation on a **non-secret** test file (read redirected to `/dev/null`,
   or an actual write). Do not read a private key just to test access.

A failed sandboxed Linux command that reports `Permission denied` without an
explicit sandbox phrase is marked `[Possible sandbox restriction]`, not
`[Sandbox restriction]`, because ordinary filesystem permissions and
Landlock denials both surface as EACCES. Confirm with `cake debug grants` and
`ls -l`; the marker alone is not proof. Under `--sandbox read-only`, Bash is
not offered, so a shell denial is not reproducible there.

## 3. Find the denied path, then grant it

Start with the effective grant report and use the same options as the failing
invocation:

```bash
cake debug grants --sandbox <policy> --add-dir <path> --skills <names>
cake debug grants --json | jq '.data.projections.bash_read_execute'
```

Pass the same `--sandbox`, `--add-dir`, `--skills`/`--no-skills`, and profile
values. Read the policy and its source, `sandbox_enforced`, each `data.sources`
entry (`granted`, `missing`, `would-create`, `not-a-directory`, `excluded`, or
`denied`), and the effective `read_write`, `read_only`,
`sandbox_writable`, `sandbox_only_read`, `denied`, and `user_grants` sets.
Then read `data.projections.bash_writable` and
`data.projections.bash_read_execute` for the OS sandbox projection.
`data.project_trust` reports trust without applying untrusted project
authority. `debug grants` uses the run's grant builder but never provisions a
missing directory, creates the user skill root, or starts a run.

The table below is the conceptual model; `debug grants` is authoritative for
actual paths and statuses. `workspace-write*` includes
`workspace-write-interactive`.

| Path class | Under `workspace-write*` | Under `read-only` |
| --- | --- | --- |
| Working directory | read+write | read-only |
| `directories`, `[sandbox].writable` | read+write; missing target auto-created by a writable run | existing demoted; missing ignored, never created |
| `--add-dir` | read-only for one run; existing directories only | read-only |
| `[sandbox].read_only` | read-only; files or directories; existing only | read-only |
| Skill directories | read-only | read-only |
| User skill root `~/.agents/skills` | read+write, even with `--no-skills`; created if missing on a writable run | existing demoted; missing not created |
| Global config (`<config>/cake`) | read-only; file tools reject writes | read-only |
| Cake state roots (data/cache, sessions) | read-only | read-only |
| Cake-managed temp dirs | read+write | read+write |
| Built-in toolchain/runtime caches | Bash read+write; file tools read-only unless explicitly granted write | read-only |
| Validated linked-worktree Git dirs | read+write | demoted to read-only |
| Built-in system paths; macOS Safari and LaunchServices paths | read+execute | read+execute |
| SCM metadata | Bash-only read-only; see §5 | Bash unavailable |

`danger-full-access` removes the Bash OS profile but leaves the in-process
grant/denylist behavior and the command gate in place.

How to grant the narrowest authority that unblocks the command:

- **`[sandbox]` in `settings.toml`** — use `read_only` for read or execute
  access: `read_only = ["~/some/dir"]` grants read + execute and accepts files
  or directories. Use `writable` for write access: `writable =
  ["~/.cache/thing"]` grants read + write + execute and accepts directories
  only. Entries accept absolute, relative, and `~` paths and merge across
  global, project, and the selected profile. Under `--sandbox read-only`,
  existing `writable` entries are demoted to read-only.
- **`directories` in `settings.toml`** — persistent read-write directories
  under `workspace-write`, shared with the file tools; demoted under
  `read-only`.
- **`--add-dir <PATH>`** — read-only for one invocation; repeatable;
  directories only, and it cannot grant one file or create a missing path.
- **`--sandbox read-only | workspace-write | workspace-write-interactive |
  danger-full-access`** — a policy change, not a path grant.

Important provisioning and path rules:

- **Writable targets are auto-created by writable runs, not by diagnostics.**
  During writable agent-run initialization (including `danger-full-access`),
  trusted configured `directories` and `[sandbox].writable` targets and their
  missing parents are created before tools start; creation is logged, and a
  failure stops startup. Only the configured target receives a writable
  grant, not its parents or siblings. A typo can therefore create a stray
  directory. Missing `read_only` entries, missing `--add-dir` paths, and
  configured writable targets under `read-only` are never created. A missing
  user skill root is created only on a writable run; under `read-only` it is
  not created. A user-skill-root creation or inspection failure logs a
  warning and continues without that grant, because it is a built-in default.
- `cake debug grants`, `cake debug config`, and `cake doctor` never create any
  configured directory or the skill root. A configured writable path that is
  missing at inspection time appears as `would-create` and is excluded from
  the effective sets. A read-only run reports an existing writable target as
  demoted and a missing one as ignored. An existing non-directory writable
  target is ignored with a warning (`not-a-directory`).
- A grant covers its root, not an arbitrary **symlink target** outside it.
  The OS projections include the grant's lexical and canonical spellings, and
  the in-process tools canonicalize before checking. Writing through
  `~/.agents/skills/foo` to `~/src/foo` needs `~/src/foo` granted or a real
  copy, not a symlink.
- `[sandbox]` and `directories` changes take effect on the **next** cake
  invocation. Project `directories`, `[sandbox].read_only`, and
  `[sandbox].writable` entries require project trust; untrusted project
  authority is not applied. Route settings edits to `configuring-cake`.

### Linked worktrees

In a linked worktree, the workspace `.git` entry is a regular file rather
than a directory. Cake validates that untrusted metadata before adding any
Git grants: on Unix it opens `.git` without following symlinks, reads it
with an 8 KiB bound, resolves the per-worktree `gitdir` and its `commondir`
through component-wise no-follow real-directory walks, and requires the
per-worktree directory to be a direct `worktrees/<id>` child of the common
Git directory. `commondir` must resolve to that common directory, the
per-worktree `gitdir` backlink must name this workspace's `.git` file, both
directories must have regular `HEAD` files, and the common directory must
have a real `objects` directory. Neither grant may equal, contain, or sit
under a credential-denied home path.

When valid, both Git directories become writable under `workspace-write` and
appear as the `linked_worktree_git_directories` source in
`cake debug grants`. Check that source when Git commands fail in a worktree.
A symlinked, non-regular, oversized, malformed, or mislaid-out metadata file,
missing marker, or denied overlap logs a warning and grants neither
directory. These checks validate layout and backlinks, not repository
contents or hooks. Do not hand-grant an arbitrary Git directory or a path
overlapping the credential denylist; fix the worktree metadata or report the
validation failure.

## 4. Bash `cwd`, gates, and script evidence

The sandbox policy filters the tool registry before `[tools].enabled` or
`--tools` selection: for example, `--sandbox read-only` still removes
`Bash`, `BashSession`, `Edit`, `Write`, toolbox tools, and MCP servers even
if `--tools` names them. `[tools].enabled` and `--tools` are usability
filters, not authority grants. `cake debug tools` and its `--json` output
report the resolved tool inventory; under `read-only`, `Bash` and
`BashSession` are reported as filtered by `read-only policy`.

### Per-call working directory

The Bash tool's optional per-call `cwd` selects an existing directory that
the sandbox already permits: the invocation working directory, a read-write
grant, a Cake-managed temp path, an existing toolchain cache, the user skill
root, or a read-only grant such as `--add-dir`, `[sandbox].read_only`, a skill
directory, the global config directory, or Cake state. Relative paths resolve
from the invocation working directory. Canonicalization precedes admission,
so a symlink whose target lies outside every grant is rejected. Built-in
system read-and-execute paths such as `/etc` and `/usr` are not selectable.
With `danger-full-access`, any existing directory is admitted.

Selecting a directory **adds no grant and persists nothing**. The sandbox
still governs every access from that directory, so a read-only directory
stays read-only, and a `read-only` run would still lack Bash. The gate
receives the resolved effective `cwd`; scoped `AGENTS.md` discovery follows a
successful Bash call's effective `cwd`, not command text.

### External command-policy gates

Every non-empty Bash command is evaluated by the configured external gate
pipeline before spawn. The gate is a trusted executable outside the Bash
sandbox and can have its own model-backed policy. The request contains the
command, resolved `cwd`, repository digest, optional model-supplied `reason`,
collected script evidence, resolved model descriptors, and credential
environment-variable names, never credential values. It sends no
conversation history, earlier command results, tool outputs, environment
values, or credentials. A `reason` is untrusted and never establishes prior
authorization.

A `block` or fail-closed gate failure prevents the command from running; a
`warn` decision runs it with guidance prepended. An approval, warning, or
exact-command allowlist override never bypasses the OS sandbox, and a gate
cannot change the command, working directory, or arguments. `CAKE_GATE=off`,
`--no-gate`, and legacy `CAKE_JUDGE=off` are recorded bypasses of the gate
only; the OS sandbox remains. An explicit gate selection that leaves no
usable enforce gate removes Bash and `BashSession`; an enforce gate that
fails `describe` or `init` does too. A shadow gate startup failure records a
finding and drops only the shadow gate. The implicit auto-selected safety
gate is skipped with one warning only when its command is absent from
`PATH`.

The preflight approves a command once before spawn. A command that outlives
its timeout yield window continues in an in-memory session under the same OS
sandbox; `BashSession` only reads, lists, or terminates that approved process
and does not run the gate again. Old session IDs are invalid after resume.

### Script evidence

Bash preflight observes one directly referenced script for a literal
invocation of `bash`, `sh`, `zsh`, `dash`, `ksh`, `ksh93`, `ash`, `mksh`, or
`pdksh`, including `/bin/` and `/usr/bin/` spellings, quoted paths, and an
optional `--`. It resolves the path relative to the effective Bash `cwd`
using the in-process Read grants, then reads at most 32 KiB from a regular
UTF-8 file (no NUL bytes). Missing, denied, oversized, binary, unreadable, or
non-UTF-8 script or canonical path inputs fail closed before a gate request is
sent. An exact-command allowlist cannot override these collection errors;
an emergency gate bypass skips collection.

The collected contents are untrusted evidence passed to the gate, never user
authorization. The model-visible result names the collected path and says it
was collected; it does not claim the gate inspected or used it. Collection is
deliberately incomplete: interpreter flags and `+` options, expansions,
compound commands, other interpreters, wrappers, recursive dependencies, and
later file changes are not inspected. `cake bash check` does not collect host
files and reports no script evidence.

To inspect gates without running a command, use `cake gates list`. `cake
gates doctor` runs each gate's `describe` and `init`; `doctor -- <command>`
can run a check through the pipeline, and a model-backed gate may call its
provider and spend tokens. Use those only when authorized. `cake bash check
--diagnostic` is removed because it exposed raw prompts and provider
responses; use a standalone gate's own diagnostic only when authorized and
treat its output like a session transcript. A gate diagnostic is not needed
to diagnose an OS filesystem denial.

## 5. SCM metadata, SSH, Safari, and the credential denylist

### Git, SCM, and SSH metadata

Under the sandboxed policies, both Seatbelt and Landlock grant Bash read-only
access to individual SCM metadata files. These are file grants, not directory
grants: a recursive `~/.ssh` grant would expose every private key.

| Path | Grant | Notes |
| --- | --- | --- |
| `~/.gitconfig` | read-only on both platforms, Bash-only | Can name credential helpers, `url.*.insteadOf` rewrites, and include paths. Treat as sensitive; redact URL credentials and helper names. |
| `~/.gitignore` | read-only on both platforms, Bash-only | Global ignore rules. |
| `~/.config/git` | built-in read-only in both projections | XDG Git configuration directory, granted when it exists. |
| `~/.gitattributes` | built-in read-only in both projections | Global attributes, granted when it exists. |
| `~/.ssh/config` | read-only on both platforms, Bash-only | Host aliases, proxy commands, and identity-file names. Redact before reporting. |
| `~/.ssh/known_hosts` | read-only on both platforms, Bash-only | Host-key records. `ssh` can verify a known host but cannot append a new key. |
| private keys under `~/.ssh` | not granted by default | Grant one key file explicitly; never the directory. |

The four individual files (`~/.gitconfig`, `~/.gitignore`, `~/.ssh/config`,
`~/.ssh/known_hosts`) are added only to the Bash projection.
`Read` and `ReadImage` do not inherit them, and `~/.ssh` remains on the
in-process credential denylist. `~/.config/git` and `~/.gitattributes` are
ordinary built-in read-only system paths, so the file tools can read those
two when they exist.

macOS also grants a literal read of `~/.ssh` for listing, so `ls ~/.ssh`
works there, though private-key files are not readable by default. Landlock
cannot grant only a directory's entries, and a recursive `~/.ssh` grant would
expose private keys, so Linux grants no directory listing. Directory listing
and file reads are separate: `~/.ssh/config` and `~/.ssh/known_hosts` are
built-in read grants, while any other file, including a private key, needs an
explicit grant.

macOS's profile grants prefix reads for `~/.gitconfig*` and
`~/.gitignore*`, so Git can load conventional siblings such as
`~/.gitconfig.local` (via `include.path`) and `~/.gitignore_global` (via
`core.excludesFile`), including siblings created later in that run. Landlock
has no prefix matcher: the shared grant set enumerates existing sibling files
when grants are resolved, so Linux grants the same files that exist when the
session starts. A sibling created after Linux grants resolve needs an
explicit `[sandbox].read_only` entry. An include or excludes target outside
those prefixes needs an explicit grant on both platforms. A metadata path
that is a symlink is followed, so do not point `~/.ssh/config` or
`~/.ssh/known_hosts` at a private key. SCM paths that are missing when grants
resolve are reported as `missing` and are not in the effective sets.

Inspect the SCM projection with:

```bash
cake debug grants --json | jq '.data.sandbox_only_read'
cake debug grants --json | jq '.data.sources[] | select(.id == "builtin_scm_read_paths")'
```

`data.sandbox_only_read` is the Bash-only read set (including existing SCM
siblings); `data.projections.bash_read_execute` is the final Bash read +
execute projection. A `missing` SCM entry is not in the effective set.

### Grant a private key file

File-key authentication needs an explicit grant for the key file in the
**global** `settings.toml` (`<config>/cake/settings.toml`). A project
`.cake/settings.toml` grant is authority-bearing and requires project trust;
put a key grant in global settings where a repository cannot add it:

```toml
[sandbox]
read_only = ["~/.ssh/id_ed25519"]
```

`read_only` accepts a file and grants read + execute for that file. Grant the
individual key file and nothing broader. Never use `read_only =
["~/.ssh"]`, `writable = ["~/.ssh"]`, or `directories = ["~/.ssh"]`: each
exposes every key to Bash. `--add-dir` accepts directories only, and
`[sandbox].writable` accepts directories only, so neither can grant one key
file. The in-process `Read` and `ReadImage` tools still reject the key because
`~/.ssh` is on their credential denylist, even when Bash's explicit file
grant allows the key to be used. There is no `[sandbox.ssh]` table in current
cake; do not add one expecting an effect.

### SSH agent and `SSH_AUTH_SOCK`

Start the agent outside cake and inherit `SSH_AUTH_SOCK` from the shell that
starts cake. On macOS, Seatbelt grants read and write to the socket file when
`SSH_AUTH_SOCK` is absolute and names an existing Unix-domain socket, grants
read-only access to the socket's parent directory for traversal, and also
allows the conventional `/tmp/ssh-*/agent.<pid>` and
`/private/tmp/ssh-*/agent.<pid>` layouts. These are literal socket grants,
not directory grants: an agent socket inside `~/.ssh` leaves `config`,
`known_hosts`, and private keys unwritable. A relative, missing, or
non-socket value emits no literal socket grant; a socket that does not exist
when the profile is generated receives no literal grant.

On Linux, the Landlock ABI V5 ruleset does not mediate Unix-domain socket
connects and emits no socket rule. An inherited agent socket works when the
agent process outside cake holds the key; that is not a filesystem grant and
gives no key-file, `~/.ssh`, or directory-listing access.

If a command reports `Could not open a connection to your authentication
agent`, inspect the variable and agent rather than adding a filesystem grant:

```bash
printf 'SSH_AUTH_SOCK=%s\n' "${SSH_AUTH_SOCK-<unset>}"
ssh-add -l
cake doctor --json
```

`cake doctor --json` reports `data.ssh_auth_sock.status` as `unset`, `relative`,
`missing`, `not-a-socket`, `unreadable`, or `socket`, with `path` when a value
is set. Doctor inspects the path but does not connect to the socket, so
`socket` means only that the entry is a socket, not that an agent answers or
holds a key. `unset` is informational when you authenticate with a key file.
A relative, missing, unreadable, or non-socket value also appears as a
`grants.ssh_agent` finding and still exits `0`. If `data.ssh_auth_sock` is
absent, the build predates this diagnostic; inspect the variable and
`test -S "$SSH_AUTH_SOCK"` directly.

### Application launch, Safari, and LaunchServices

`workspace-write-interactive` is selected only by an explicit `--sandbox`
flag. On macOS it adds exactly the `lsopen` and `appleevent-send` primitives
so `open` and `osascript` can launch and automate other applications. They
are platform capabilities, not filesystem path grants; path grants, the tool
set, and gate behavior are identical to `workspace-write`. A launched
application runs outside cake's sandbox, so use this policy only when the
user deliberately wants that wider boundary. On Linux there is no equivalent
primitive and the policy behaves as `workspace-write`.

macOS's built-in read-only grants also include the resolved
`/Applications/Safari.app` bundle when it exists, the
`~/Library/Preferences/com.apple.LaunchServices` path, and a
`user-preference-read` rule for the `com.apple.LaunchServices` preference
domain. LaunchServices uses that preference data to resolve the user's
configured default handler. These are read-only and have no Linux equivalent;
do not add a Safari path grant manually to make `open` work. Without
`workspace-write-interactive`, `open` commonly fails with `-54`/`permErr`;
select that policy explicitly rather than using `danger-full-access`, and do
not treat the launched application's authority as sandboxed.

### Credential denylist versus Bash

The in-process validator rejects these fixed credential-bearing paths for
`Read`, `ReadImage`, `Edit`, and `Write`: `~/.ssh`, `~/.aws`, `~/.azure`,
`~/.config/gcloud`, `~/.kube`, `~/.docker/config.json`, `~/.config/gh`,
`~/.config/glab-cli`, `~/.npmrc`, `~/.yarnrc`, `~/.yarnrc.yml`,
`~/.cargo/credentials`, `~/.cargo/credentials.toml`, `~/.netrc`,
`~/.git-credentials`, and `~/Library/Keychains`. A directory entry denies its
subtree; a file entry denies exactly that file. The check uses the lexical
path and its canonical form, so a symlink from a granted directory to a
denied target fails closed, while a sibling such as `~/.npmrc.backup` remains
readable. The list wins over every ordinary grant, including an explicit
ancestor such as `~`, and prospective writes are rejected before creation.
The denial reports the path and policy, never file contents.

**Bash is not subject to this in-process denylist.** Bash remains governed by
its OS sandbox and the external policy gate, and it can read a denied path
when the OS profile allows it. The default Bash grant deliberately includes
toolchain files such as `~/.npmrc` and `~/.config/gh`; never use a diagnostic
command to dump those files or any credential. The list is a fixed initial
inventory, not a complete credential boundary: a user-granted `~` can expose
an unlisted credential to the file tools. `cake debug grants --json` shows
the deny entries in `data.denied` and shows the Bash side independently in
`data.projections.bash_writable` and `data.projections.bash_read_execute`.
Do not use a Bash success as evidence that the denylist was bypassed, and do
not use the denylist to justify an unsafe Bash path grant.

## 6. Running cake inside cake

When a cake run launches another `cake` process through Bash — or any harness
runs cake inside a sandbox that already constrains it — the inner invocation
is governed by the **outer** sandbox, and separate failures can follow. Check
both policy layers before assuming the inner prompt or flags are wrong.

**On macOS, the inner profile is skipped, not stacked.** Seatbelt cannot apply
a second profile to an already-sandboxed process. The inner cake's startup
probe reports `sandbox_apply: Operation not permitted`, so it warns, runs its
Bash commands with no inner profile, and relies on the outer one. An inner
`cake --sandbox read-only` therefore does not narrow the filesystem; the outer
policy is the real filesystem boundary. An inner
`workspace-write-interactive` likewise cannot add `lsopen` or
`appleevent-send` if the outer profile did not grant them.

**The inner policy still filters its own tools.** Under the skipped macOS
profile, an inner `--sandbox read-only` still removes `Bash`, `BashSession`,
`Edit`, `Write`, toolbox tools, and MCP servers from the inner run, and
`--tools` cannot restore them. All policy tool filtering, trust checks, and
gate requirements continue to apply. On Linux, Landlock rulesets do stack,
so the inner ruleset narrows filesystem access in addition to its tool
filtering. On both platforms, an outer more restrictive than the inner cannot
be widened by the inner invocation.

**The inner cake cannot initialize its state under the default outer
state grants.** Cake keeps settings, hooks, and `tools/` under the home
config directory and writes logs, telemetry, cache, session JSONL, and blobs
under its state roots. The outer `workspace-write` profile grants read-only
access to the global config directory and Cake's state roots, which is enough
for inspection but not for the inner run's writes.

| Path | Holds | Inner run needs | Outer `workspace-write` grants |
| --- | --- | --- | --- |
| `<config>/cake` | settings, hooks, `tools/` | read | read + execute |
| `~/.agents/skills` | user skills | read + write | read + write |
| `~/.cache/cake` | cache, logs, telemetry | read + write | read + execute |
| `~/.local/share/cake/sessions` | session JSONL and blobs | read + write | read + execute |

The symptom is a startup failure before any model call. On macOS it can
surface as a misleading `Error: File exists (os error 17)` when the real
cause is a denied write; do not chase an EEXIST bug. `cake --version` still
works because it touches none of these paths.

Unblock it with inner-specific writable state. `CAKE_DATA_DIR` redirects both
the data/log root and the sessions root; choose an untracked directory inside
the workspace (for example `CAKE_DATA_DIR="$PWD/.cake-data"`) that the outer
workspace grant already makes writable. This redirect is for diagnosis and
must not be left in a repository: it contains sensitive session and log data.
Remove it afterward.

Alternatively, with the user's approval, add narrow state writes to the outer
settings so the inner run can use its defaults:

```toml
[sandbox]
writable = ["~/.cache/cake", "~/.local/share/cake"]
```

These are `writable` directories, not a grant of the whole home directory,
and they widen the outer boundary. A new worktree starts with a different
canonical root and its own project-trust decision. Trusted hooks, toolbox
tools, MCP servers, and gates run outside the Bash sandbox but inherit any
outer Seatbelt profile, so they cannot signal processes outside that
inherited sandbox.

## 7. Resume, project trust, and session diagnostics

### Resume and project trust

A session records run choices such as the selected profile, effective sandbox
policy, resolved `--add-dir`/`--toolbox`/`--mcp-config` paths, `--tools` and
`--skills` selections, an explicit `--system-prompt` path, and
`--no-runtime-context`. Resume reapplies a stored choice only when the
invocation does not pass the corresponding flag; any explicit flag wins, and
an explicit empty value is still an override. `--fork` starts a new session
and does not inherit the parent's `run_config`. A stored sandbox policy,
directory grant, toolbox directory, MCP config, or system-prompt path is
equivalent to re-running the flags recorded in that owner-only session file.
Treat a copied session file like the commands that created it.

Before applying stored choices, Cake opens the session header without
following a final symlink, requires a regular file, and verifies the
`session_meta` record type and filename UUID. A malformed or non-regular
header exits `3`. A resume is bound to the `working_directory` in its header;
a different current directory exits `3` before project resources load unless
`--allow-session-cwd-change` accepts it for that run (the stored directory is
not rewritten). `--resume --worktree` also requires that flag. A normal resume
compares the rebuilt context with the stored snapshot; changed request-shaping
configuration such as sandbox policy or profile settings can exit `3` with a
field diff, and `--strict-context-drift` promotes preflight warnings to
errors.

**Project trust is never inherited from a session.** Authority-bearing
project configuration still needs the current invocation's trust decision:
`directories`, `[sandbox].read_only` and `[sandbox].writable`, gates,
`.cake/hooks*.json`, `.cake/tools/`, `.cake/mcp.json`, `system_prompt`, and
`skills.path` (plus project prompt-content files) all require a matching
record. `--trust-project` accepts the snapshot for one invocation in the
invocation directory and never writes a record; `--no-project-config` ignores
project authority for one run. A stored `--toolbox` or `--mcp-config` path
inside a project `.cake/` tree is checked against the project that owns it,
including the checkout behind a worktree: it applies only if that origin's
current manifest matches its persistent trust record. Otherwise it is skipped
with a warning. A different checkout needs its own record or a resume run
from that origin with `--trust-project`.

The trust record is an owner-only SHA-256 manifest of the canonical project
`.cake/` tree at `<config>/cake/trust/<project-key>.json`; changed, added,
removed, or executable-bit-changed files invalidate it. A new worktree has a
different canonical root and starts untrusted; generated
`.cake/worktrees/` directories are excluded from the manifest. Untrusted
authority fails closed before credential resolution, running hooks, toolbox
discovery, gate startup, tool registration, writable-grant creation, or
opening a session. Read-only inspection commands, including `cake debug
grants` and `cake debug session`, can report untrusted authority without
applying it, while `cake gates doctor` and `cake bash check` enforce trust.
Trusting a project is code execution authority, not a sandbox. Do not use
debug output as proof that untrusted authority was applied.

### Session state sensitivity and redaction

Session transcripts and payload blobs can contain prompts, model responses,
tool calls and output, hook records, paths, and other sensitive project
information. Telemetry sidecars, daily logs, and request captures are also
sensitive: sidecars retain operational metadata, logs may contain paths and
commands, and request captures hold a raw request body. On Unix Cake uses
owner-only storage (`0700` directories and `0600` session and blob files),
but that protects against other users, not against accidentally sharing or
committing the files. `CAKE_DATA_DIR` changes the data and session roots;
protect or remove redirected directories. Treat any exported or copied
artifact according to the sensitivity of the session that produced it.

Use read-only, redacted diagnostics for reports:

- `cake debug session <UUID>` reads one transcript, sidecar, and related daily
  logs without resuming, taking a writer lock, repairing, truncating, or
  uploading. Its JSON/text report omits prompts, assistant text, tool
  arguments and outputs, hook commands and outputs, provider error text and
  URLs, credentials, and log bodies; it refuses symlinked or non-regular
  artifacts and reports unreadable input instead. `--export` writes the same
  redacted document to a new owner-only `0600` file and refuses an existing
  target, symlink, missing parent, or source artifact. The document still
  contains paths, timings, task and invocation identities, and operational
  counts; redact those before external sharing.
- `cake debug blobs` is metadata-only and never returns payload bytes.
  `cake debug compaction --session <UUID>` reports configuration, counts,
  timing, and bounded failure metadata without prompt or summary text.
  `cake debug config` omits prompt bodies, hook command text, and credential
  values; `cake debug tools` does not call toolbox `describe`, connect MCP
  servers, or print MCP environment values; `cake doctor` reports credential
  presence, never the value.
- Avoid raw material in a report: `cake sessions list --json` includes
  `first_prompt`, `cake replay` and stream-json re-emit transcript content, and
  `--resume --reuse-last-request` involves the raw request capture. Do not
  paste session JSONL, `.blobs/` payloads, request captures, telemetry
  sidecars, or raw `cake --output-format stream-json` output.
- `cake bash check --diagnostic` is not supported. A standalone gate's own
  diagnostic command may expose raw prompts and provider responses; use it
  only when authorized and treat its output as a session transcript.
- `RUST_LOG=cake=debug` logs, generated profiles, and Seatbelt trace files
  contain operational metadata and paths. Keep them private, redact secrets,
  credentials, cookies, URL userinfo/query values, and unrelated absolute
  paths, then delete temporary files. Never print private-key contents,
  `~/.gitconfig` contents, `~/.ssh/config`, `~/.ssh/known_hosts`, environment
  values, or authorization headers to diagnose a problem.

## 8. Common failures

| Symptom | Interpretation |
| --- | --- |
| Write beneath `target/` denied | Confirm working directory and policy; the workspace is writable only under `workspace-write` or `danger-full-access`. |
| Cargo cache or registry access fails | Find the effective `CARGO_HOME`; the shared grant resolves Cargo/Rustup homes under `workspace-write`, and Linux rules use retained descriptors. |
| `/tmp` denied on macOS | Compare `/tmp` with canonical `/private/tmp`; both forms must be represented. |
| `flock`/`fcntl` fails on macOS | Trace for a denied `file-lock` or path operation; Seatbelt grants `file-lock` separately. |
| `flock`/`fcntl` fails on Linux | Trace the accessed file and ordinary filesystem operation; Landlock has no lock permission class. |
| Landlock partially or not enforced | Treat as sandbox unavailability; verify kernel support rather than widening paths. |
| `test -r` says readable but actual read is denied on Linux | Landlock does not restrict `access(2)`; test with a non-secret file and an actual redirect (§2). |
| `ls ~/.ssh` denied on Linux | Expected: only macOS grants directory listing. Grant one key or metadata file, never `~/.ssh` (§5). |
| SSH key authentication fails or the key is denied | Grant the individual key file in global `[sandbox].read_only`; never grant the `~/.ssh` directory (§5). |
| `ssh` cannot append to `~/.ssh/known_hosts` | The file is read-only to the sandbox. Update it outside cake or point `UserKnownHostsFile` at a file in a writable directory; `writable = ["~/.ssh"]` is never the fix. |
| `Could not open a connection to your authentication agent` | `SSH_AUTH_SOCK` is unset, missing, non-socket, or the agent is unreachable. Start the agent outside cake, inherit the socket, and inspect `cake doctor --json` (§5). |
| Git authentication fails though `~/.gitconfig` is readable | The helper's credential store or socket may not be reachable. Identify the helper without printing the config, then grant only the narrow path it needs. |
| `~/.gitconfig.local` or `~/.gitignore_global` denied | macOS grants the prefixes; Linux grants siblings present at resolution. On Linux create the sibling before the run or add that file to `[sandbox].read_only`. |
| Linux `Permission denied` marked `[Possible sandbox restriction]` | EACCES is ambiguous; confirm with `cake debug grants`, `ls -l`, and an actual non-secret operation, not the marker alone. |
| Nested `cake` aborts with `Error: File exists (os error 17)` before output | The outer sandbox denies inner state writes. Use `CAKE_DATA_DIR` in a private workspace directory or add the narrow outer state grants (§6). |
| Inner `cake --sandbox read-only` appears to have no effect | On macOS the inner Seatbelt profile is skipped, so filesystem narrowing does not occur; the outer policy governs. Inner tool filtering still applies, and Linux Landlock stacks. |
| `open` fails with `-54`/`permErr` or an app cannot be automated | Use explicit `workspace-write-interactive` on macOS, with user approval; capabilities are not path grants, and Linux behaves as `workspace-write` (§5). |
| `Bash` is absent under `--sandbox read-only` | Expected policy filtering, not a denial. `Bash`, `BashSession`, `Edit`, and `Write` are removed; inspect `cake debug tools` and `cake debug grants` instead. |
| `BLOCKED`, gate unavailable, or Bash removed before spawn | The external command-policy gate, not the OS sandbox. Inspect `cake gates list`/`cake gates doctor` and config trust; no-gate rule removes Bash when no enforce gate exists. |
| Configured writable path appears `missing`/`would-create` | `debug grants` did not create it. A writable run auto-creates the target and missing parents; a read-only run does not. Verify the path and grant status. |
| Linked-worktree Git commands are denied | Check the warning and `linked_worktree_git_directories` source; malformed, symlinked, oversized, or credential-overlapping metadata gets no grant (§3). |
| A command works outside cake but fails in Bash with an initialization error | The command never ran under Cake's sandbox. Inspect the platform setup error; do not treat it as a missing path grant. |

For a standard toolchain, cache, or system path that is unexpectedly denied
under the default policy, that is a cake gap, not a user error. Do not weaken
the sandbox or patch cake's source: add the narrowest path above to continue,
then report the platform, denied operation and canonical path, selected
policy, configured `directories`/`--add-dir`/`[sandbox]` values, failing
command, and redacted stderr at
<https://github.com/travisennis/cake/issues>. Keep the narrow grant until a
release fixes the gap, then remove it.

## 9. Verify and report

After changing grants, repeat the original command from the original working
directory with the original policy and grants on the **next** invocation, and
show that an **unrelated** path is still blocked. For `--sandbox read-only`,
verify tool filtering and grants rather than expecting a Bash command to run.
Record the platform, denied operation and path, policy and source, grant or
rule changed, gate state, and any check that could not run.

If an outer sandbox would mask behavior under test, ask the user to run a
credential-free diagnostic in a fresh Cake process started outside that outer
sandbox, with the same policy and grants. Do not launch an unsandboxed
application or agent session from inside Cake, copy credentials into a
temporary file, or use `danger-full-access` without explicit authorization.
Remove temporary trace/log files and do not attach credentials, raw
transcripts, blobs, or unredacted trace/profile output.
