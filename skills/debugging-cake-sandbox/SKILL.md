---
name: debugging-cake-sandbox
description: 'Diagnose sandbox denials in cake: `Operation not permitted (os error 1)`, `Permission denied`, or sandbox-init errors when a command works outside cake but fails in the Bash tool; Git/SCM/SSH metadata, keys, and agents; cargo/flock/fcntl behaving differently under cake; a nested `cake` process failing at startup; or mentions of Seatbelt, sandbox-exec, Landlock, `--sandbox`, or `CAKE_SANDBOX`.'
---

# Debugging Cake Sandbox Denials

Use this when a command works outside cake but fails inside the Bash tool with
`Operation not permitted`, `Permission denied`, `os error 1`, or an explicit
sandbox-initialization error. Cake uses macOS Seatbelt and Linux Landlock
differently, so identify the platform before tracing or changing anything.

This procedure diagnoses **filesystem enforcement**. Cake's sandbox does not
restrict network access, and command-policy rejections happen before the
operating-system sandbox. Sandboxing is default-on and fails closed.

## 1. Establish the failure

Record: the OS, the cake invocation, the working directory, the selected
`--sandbox` policy, any `--add-dir` arguments, configured `directories`, the
failing command, the complete stderr, and the exit status.

Check whether an explicit CLI policy or `CAKE_SANDBOX` changed enforcement:

```bash
printf 'CAKE_SANDBOX=%s\n' "${CAKE_SANDBOX-<unset>}"
```

An explicit `--sandbox` value wins. Without one, `CAKE_SANDBOX=off`, `0`,
`false`, or `no` selects `danger-full-access`; any other value leaves sandboxing
enabled.

Re-run the same command from the same working directory with the same policy and
grants. Set `RUST_LOG=cake=debug` on the cake process when logs are needed; cake
writes them under `~/.cache/cake/` (or `$CAKE_DATA_DIR`).

Classify the result:

- A command that also fails outside cake is **not** a cake sandbox denial.
- A cake message saying the sandbox is unavailable is an **initialization**
  failure, not a missing path grant.
- A command that succeeds with `--sandbox danger-full-access` but fails with the
  original policy is consistent with sandbox enforcement. Use this only as a
  diagnostic comparison, and only with the user's approval when the command
  would gain material authority. It is **not** the repair.

## 2. Branch by platform

### macOS: Seatbelt

Cake generates a deny-default Seatbelt profile, writes it to a temporary `.sb`
file, and runs `/usr/bin/sandbox-exec -f <profile>`. If stderr contains
`sandbox-exec: sandbox_apply`, the command never ran; missing `sandbox-exec`,
malformed profiles, and spawn errors fail closed.

The **nested-Seatbelt fallback** is different: when cake's startup probe reports
`sandbox_apply: Operation not permitted` (cake running inside another Seatbelt
sandbox), cake warns, skips its own child profile, and relies on the inherited
parent sandbox. Diagnose denials against that parent policy; do not weaken
cake's profile to fix them. A **nested `cake` process** hits this fallback too;
§6 covers the separate startup failures it then causes.

To trace a denied operation:

1. Reproduce with `RUST_LOG=cake=debug` and find the log entry beginning
   `Generated sandbox profile:`. Extract the complete profile text that follows
   and write it to `/tmp/cake-debug.sb`. The separately logged temporary path
   usually disappears when the command finishes, so copy it only while the
   command is still running.
2. Add a trace destination while keeping the deny-default first line:

   ```scheme
   (deny default)
   (trace "/tmp/cake-sandbox-trace.log")
   ```

3. Replay the exact failing command:

   ```bash
   /usr/bin/sandbox-exec -f /tmp/cake-debug.sb /bin/bash -c 'your-command-here'
   ```

4. Inspect `/tmp/cake-sandbox-trace.log` for the denied operation and canonical
   path. Watch symlink pairs such as `/tmp` and `/private/tmp`.

Do not turn the debug profile into allow-default or treat a temporary edit as the
fix.

### Linux: Landlock

Cake generates no profile file on Linux. In the child process immediately before
`exec`, it builds a Landlock ABI v5 ruleset, adds path-beneath rules, calls
`restrict_self`, and requires `FullyEnforced`. There is no cake-managed Landlock
denial log comparable to a Seatbelt trace.

Messages beginning `Linux sandbox unavailable` or `Failed to configure`, `create`,
`add`, or `restrict` identify setup/enforcement failures. Cake fails closed when
the kernel does not fully enforce the requested ruleset; confirm kernel and
Landlock support rather than widening paths.

A command that starts and then gets `Permission denied` needs pathname
diagnosis:

1. Reduce the failing command to the smallest read, write, create, rename,
   remove, or execute operation that still fails under the same policy.
2. Inspect the command's own verbose output first; package managers usually name
   the cache, lock, registry, or config path they could not access.
3. If still unclear, run the failing command through `strace -f -e trace=%file`
   **as the cake Bash command** under the same policy. A trace of an
   outside-cake reproduction has no cake rules and cannot reveal their denial.
   Do not look for an `.sb` file or a Landlock profile trace; neither exists.
4. Landlock does not grant a separate file-lock class. An `flock`/`fcntl` error
   is not evidence for a Seatbelt-style `file-lock` rule on Linux; find the path
   and the underlying filesystem operation first.
5. Landlock does not restrict `access(2)`, so `test -r` and `test -w` can
   succeed while the actual read or write is denied. Verify with a real
   operation: `cat <path> >/dev/null` for a read, and an actual write for a
   write. Redirect a private key so its bytes do not enter the transcript.

A failed sandboxed Linux command that reports `Permission denied` without an
explicit sandbox phrase is marked `[Possible sandbox restriction]`, not
`[Sandbox restriction]`, because ordinary filesystem permissions and Landlock
denials both surface as EACCES. Confirm with `cake debug grants` and `ls -l`;
the marker alone is not proof.

## 3. Find the denied path, then grant it

Start with the effective grant report rather than reconstructing it by hand:

```bash
cake debug grants --sandbox <policy> --add-dir <path> --skills <names>
```

Pass the same `--sandbox`, `--add-dir`, and `--skills`/`--no-skills` values as
the failing invocation. Read the policy and its source, each source list and
path status (`granted`, `missing`, `would-create`, `not-a-directory`,
`excluded`, or `denied`), the effective `read_write`, `read_only`,
`sandbox_writable`, `sandbox_only_read`, `denied`, and `user_grants` sets, and
the file-tool and Bash projections. A `would-create` or `missing` path is not
in the effective set and the diagnostic did not create it; grant an existing
ancestor instead of expecting cake to create the leaf. `--json` emits the same
report for scripts.

If the build predates `debug grants`, fall back to the table below. If it also
has `cake doctor`, use its configured-grant section for the merged
`directories`, `[sandbox].writable`, and `[sandbox].read_only` settings. That
section is not the complete OS-level policy; route edits to
`configuring-cake`.

The table below is the conceptual model. `debug grants` is authoritative for the
actual paths and source statuses.

| Path class | Under `workspace-write` | Under `read-only` |
| --- | --- | --- |
| Working directory | read+write | read |
| `directories` entries | read+write | read |
| `--add-dir` paths | read+execute | read+execute |
| Skill directories | read+execute | read+execute |
| User skill root (`~/.agents/skills`) | read+write | read |
| Global config (`<config>/cake`) | read+execute | read+execute |
| Cake state dirs (data/cache, sessions) | read+execute | read+execute |
| Toolchain caches (Cargo home, Rustup home) | read+write | read |
| Cake temp dirs | read+write | read+write |
| Platform system/config paths | read+execute | read+execute |

Then grant the narrowest authority that unblocks the command:

- **`[sandbox]` in `settings.toml`** — use `read_only` for a read or execute
  denial: `read_only = ["~/some/dir"]` grants read + execute. Use `writable` for
  a write denial: `writable = ["~/.cache/thing"]` grants read + write +
  execute. `read_only` accepts files or directories; `writable` accepts
  directories only. Both accept absolute, relative, and `~` paths and merge
  across global, project, and the selected profile. Under `--sandbox read-only`,
  `writable` entries are demoted to read-only.
- **`directories` in `settings.toml`** — persistent read-write access under
  `workspace-write`, shared with the filesystem tools. Demoted under
  `read-only`.
- **`--add-dir <PATH>`** — read-only for one invocation; repeatable; accepts
  directories only, so it cannot grant one file.
- **`--sandbox read-only | workspace-write | danger-full-access`** — a policy
  change, not a grant. `danger-full-access` applies no profile at all; it is not
  the repair for a denied standard path.

Three caveats that cause most repeat failures:

- Entries that **do not exist** when the sandbox builds its rules are skipped
  with a warning. On Linux, a rule for a missing path is never applied, so grant
  an existing ancestor rather than a not-yet-created leaf.
- A grant covers its root, not a **symlink target** outside it. The in-process
  tools canonicalize before checking, so writing through `~/.agents/skills/foo`
  -> `~/src/foo` needs `~/src/foo` granted or a real copy.
- `[sandbox]` and `directories` changes take effect on the **next** cake
  invocation, not the current one.

## 4. Git, SSH, and SCM metadata

Under the sandboxed policies, macOS Seatbelt and Linux Landlock both grant the
Bash tool read-only access to the individual SCM metadata files. These are not
directory grants: a recursive `~/.ssh` grant would expose every private key.

| Path | Grant | Notes |
| --- | --- | --- |
| `~/.gitconfig` | read-only, both platforms | Can define credential helpers, `url.*.insteadOf` rewrites, and include paths. Read it when diagnosing Git authentication, but treat it as sensitive: a helper names the store that holds the credential, and a rewritten URL can embed one. Do not paste it into a report; redact URL credentials. |
| `~/.gitignore` | read-only, both platforms | Global ignore rules. |
| `~/.config/git` | built-in read-only Git metadata | XDG Git configuration directory, granted when it exists. |
| `~/.gitattributes` | built-in read-only Git metadata | Global attributes, granted when it exists. |
| `~/.ssh/config` | read-only, both platforms | Host aliases, proxy commands, and identity-file names. |
| `~/.ssh/known_hosts` | read-only, both platforms | Host-key records. `ssh` can verify a known host but cannot append a new key. |
| private keys under `~/.ssh` | denied by default | Grant one key file explicitly; never the directory. |

The four individual files (`~/.gitconfig`, `~/.gitignore`, `~/.ssh/config`, and
`~/.ssh/known_hosts`) are added only to the Bash projection. `Read` and
`ReadImage` do not inherit them, and `~/.ssh` remains on the in-process
credential denylist. `~/.config/git` and `~/.gitattributes` are ordinary
built-in read-only system paths, so the file tools can read those two when they
exist.

macOS also grants a literal read of the `~/.ssh` directory for listing, so
`ls ~/.ssh` works there, but that grant does not make private-key files
readable. Linux cannot grant only a directory's entries, and a recursive
`~/.ssh` grant would expose private keys, so Linux grants no directory listing.
Directory listing and file reads are separate: `~/.ssh/config` and
`~/.ssh/known_hosts` are built-in read grants, while any other file, including a
private key, needs an explicit `[sandbox].read_only` entry for Bash on both
platforms. A tool that only lists `~/.ssh` works on macOS and fails on Linux;
give it an explicit path instead of relying on directory access.

### Grant a private key file

File-key authentication needs an explicit grant for the key file in the
**global** `settings.toml` (`<config>/cake/settings.toml`). A project
`.cake/settings.toml` grant is authority-bearing and requires project trust, so
put a key grant in global settings where a repository cannot add it:

```toml
[sandbox]
read_only = ["~/.ssh/id_ed25519"]
```

`read_only` accepts a file or a directory and grants read + execute. For a key
under `~/.ssh`, only Bash can use the grant because the in-process credential
denylist wins. Grant the individual key file and nothing broader. All of these
expose every private key and are never the fix: `read_only = ["~/.ssh"]`,
`writable = ["~/.ssh"]`, and `directories = ["~/.ssh"]`. Bash can then use the
key, for example:

```bash
GIT_SSH_COMMAND='ssh -i ~/.ssh/id_ed25519' git fetch
```

The in-process `Read` and `ReadImage` tools still reject the key because `~/.ssh`
is on their credential denylist, even though the key file is explicitly granted.
That split is intentional: a command can use the key; the model cannot read its
bytes as file content.

`--add-dir` accepts directories only, so it cannot grant one key file for a
single invocation. `[sandbox].writable` also accepts directories only; do not
use it for a key or `known_hosts`, because the only directory covering a key
under `~/.ssh` is `~/.ssh` itself. There is no `[sandbox.ssh]` table in current
cake; do not add one expecting an effect. SSH-specific key and agent settings
are future work. Use `[sandbox].read_only` for a key file and the inherited
`SSH_AUTH_SOCK` for an agent.

### SSH agent and `SSH_AUTH_SOCK`

An agent started **outside** cake works through the inherited `SSH_AUTH_SOCK`
environment variable:

- On macOS, the Seatbelt profile grants read and write to the socket file that
  `SSH_AUTH_SOCK` names, read-only access to its parent directory for traversal,
  and the standard `/tmp/ssh-*/agent.<pid>` and `/private/tmp/ssh-*/agent.<pid>`
  layouts. This is a literal socket grant.
- On Linux, the Landlock ruleset is ABI V5, which does not mediate Unix-domain
  socket connects. Cake emits no socket rule; an inherited socket works when the
  agent process outside cake holds the key. That is not a filesystem grant: it
  gives no access to the key file, to `~/.ssh`, or to directory listing.

Start the agent before launching cake, or inherit `SSH_AUTH_SOCK` from the shell
that starts cake. If a command reports "Could not open a connection to your
authentication agent", inspect the variable and the agent rather than adding a
filesystem grant:

```bash
printf 'SSH_AUTH_SOCK=%s\n' "${SSH_AUTH_SOCK-<unset>}"
ssh-add -l
cake doctor --json
```

`cake doctor --json` reports `data.ssh_auth_sock.status` as `unset`, `relative`,
`missing`, `not-a-socket`, `unreadable`, or `socket`, with `path` when a value
is set. Doctor inspects the path but does not connect to the socket, so `socket`
means only that the entry is a socket, not that an agent answers or holds a key.
`unset` is informational when you authenticate with a key file. A relative,
missing, unreadable, or non-socket value also appears as a `grants.ssh_agent`
finding and still exits `0`. If `data.ssh_auth_sock` is absent, the cake build
predates this diagnostic; inspect `${SSH_AUTH_SOCK-}` and
`test -S "$SSH_AUTH_SOCK"` directly.

### Inspect the SCM grants

`cake debug grants --json` is authoritative for the paths actually in effect.
With `jq` installed:

```bash
cake debug grants --json | jq '.data.sandbox_only_read'
cake debug grants --json | jq '.data.projections.bash_read_execute'
cake debug grants --json | jq '.data.sources[] | select(.id == "builtin_scm_read_paths")'
```

- `data.sandbox_only_read` is the Bash-only read set; the four SCM metadata
  files appear here when they exist.
- `data.projections.bash_read_execute` is the final Bash read + execute
  projection. The SCM reads and an explicit key-file grant appear here.
- The `builtin_scm_read_paths` source in `data.sources` lists each metadata path
  with `status` (`granted`, `missing`, and so on). A `missing` path is not in
  the effective set.
- `data.denied` lists `~/.ssh` as a `directory` denial for the file tools. An
  explicit key-file grant appears in `data.read_only` and in the Bash
  projection, while the denial still applies to `Read` and `ReadImage`.

If `builtin_scm_read_paths` is absent, the cake build predates these grants.
Add the specific metadata file to global `[sandbox].read_only`; do not fall back
to a `~/.ssh` directory grant.

### Verify on Linux

Landlock does not restrict `access(2)`, so `test -r` and `test -w` can succeed
while the real operation is denied. Verify with an actual read and check the
exit status:

```bash
cat ~/.ssh/id_ed25519 >/dev/null && echo readable || echo denied
```

Redirect a private key's output so its bytes do not enter the transcript. The
same test works for `~/.ssh/config`, `~/.ssh/known_hosts`, and `~/.gitconfig`;
print those only when needed, and redact any URL credentials.

A Linux command that fails with `Permission denied` and no explicit sandbox
phrase is reported as `[Possible sandbox restriction]`, not
`[Sandbox restriction]`, because Landlock denials and ordinary filesystem
permissions both surface as EACCES. Confirm with the grant report and `ls -l`;
the marker alone is not proof of a sandbox denial. On macOS, a confirmed
Seatbelt denial is marked `[Sandbox restriction]`.

## 5. If a standard path should already be allowed

If a standard toolchain, cache, or system path is denied under the default
policy, that is a cake gap, not a user error. Do not weaken your sandbox or
patch cake's source to work around it: add the narrowest path from §3 so you can
continue, then report the gap.

Report: the platform, the denied operation and canonical path, the selected
`--sandbox` policy, the configured `directories` and `--add-dir` values, and the
failing command with its full stderr. File it at
<https://github.com/travisennis/cake/issues>. Keep the §3 grant in place until a
cake release fixes the gap, then remove it.

## 6. Running cake inside cake

When a cake run launches another `cake` process through the Bash tool — or any
harness runs cake inside a sandbox that already constrains it — the inner
invocation is governed by the **outer** sandbox, and two independent failures
follow. Check both before assuming the inner prompt or flags are wrong.

**The inner profile is skipped, not stacked (macOS).** Seatbelt cannot apply a
second profile to an already-sandboxed process. The inner cake's startup probe
reports `sandbox_apply: Operation not permitted`, so it warns, runs its own Bash
commands with no inner profile, and relies on the outer one. An inner
`cake --sandbox read-only` therefore narrows nothing; the outer policy is the
real boundary. Do not rely on the inner `--sandbox` value for isolation. On
Linux, Landlock rulesets stack, so the inner ruleset still applies.

**The inner cake cannot initialize its state.** Cake keeps its settings, data,
and sessions under the home directory. The outer `workspace-write` profile
grants read-only access to the global config directory and Cake's data/cache and
sessions roots. That still leaves the inner cake unable to start: it must write
its logs, telemetry, and session file.

| Path | Holds | Inner cake needs | Outer grants |
| --- | --- | --- | --- |
| `<config>/cake` | settings, hooks, `tools/` | read | read + execute |
| `~/.agents/skills` | user skills | read + write | read + write |
| `~/.cache/cake` | data dir: cache, logs, telemetry | read + write | read + execute |
| `~/.local/share/cake/sessions` | session JSONL | read + write | read + execute |

The symptom is a startup failure before any model call. On macOS it surfaces as
a misleading `Error: File exists (os error 17)` where the real cause is a denied
write; do not chase an EEXIST bug. `cake --version` still works because it
touches none of these paths.

Unblock it by giving the inner invocation its own writable state. One
environment variable redirects both the data/log root and the sessions root:

```bash
CAKE_DATA_DIR="$PWD/.cake-data" \
  cake --sandbox workspace-write --output-format json '<prompt>'
```

Or grant the missing writes to the outer sandbox in `settings.toml` so the inner
run can use its defaults:

```toml
[sandbox]
writable = ["~/.cache/cake", "~/.local/share/cake"]
```

These use the `writable` key from §3. The default profile already grants read
access to the config directory, the user skill root, and the data and session
roots; this snippet adds the writes the inner run needs. The outer run needs
them because the inner process inherits the outer profile; neither fix changes
the outer policy. On a cake release that predates these defaults, also add
`read_only = ["~/.config/cake"]`.

### Test a fresh cake outside the outer sandbox

When the current terminal is a Rex session (`REX_BIN_DIR` is set), a new Rex
session runs outside this Cake process. A fresh Cake started there applies its
own `--sandbox` policy, unlike the nested invocation above, and does not need
the `CAKE_DATA_DIR` redirect or outer state grants. Use it when the current
outer sandbox would mask the behavior under test — for example, after changing
`[sandbox]` grants, checking `cake debug grants` for a fresh run, or verifying
`workspace-write-interactive` application launch.

Invoke Rex from the Bash tool as `"$REX_BIN_DIR/Rex"` (capital R). Plain `rex`
may not be on Cake's `PATH`, and listing `$REX_BIN_DIR` may be denied even
though executing the binary works. The Rex session may not have this Cake
session's provider credentials, so write a needed credential to a mode-600
temporary file, source it in the launcher, and delete it before the fresh Cake
starts. Never pass a token on the command line or print it.

```bash
set -u
umask 077
envfile=$(mktemp /tmp/cake-verify.XXXXXX) || exit 1
trap 'rm -f "$envfile"' EXIT
token_var=OPENCODE_ZEN_API_TOKEN
printf 'export %s=%q\n' "$token_var" "${!token_var}" > "$envfile"
chmod 600 "$envfile"

prompt='Use the Bash tool to run exactly one command: open https://example.com. Do not run any other command. Then reply with the exit code and any stdout/stderr.'
cake_bin="$HOME/bin/cake"
created=$("$REX_BIN_DIR/Rex" new CakeVerify -c "$PWD" --window Cake --keep-open --json -- /bin/bash -c 'if [ ! -r "$1" ]; then exit 10; fi; . "$1" || { rm -f "$1"; exit 11; }; rm -f "$1"; exec "$2" --sandbox workspace-write-interactive --tools Bash --output-format json "$3"' _ "$envfile" "$cake_bin" "$prompt") || exit 1
session=$(printf '%s' "$created" | jq -er '.session_id') || exit 1
block=$(printf '%s' "$created" | jq -er '.initial_windows[0].block_ids[0]') || exit 1
```

Replace `OPENCODE_ZEN_API_TOKEN` with the credential name the fresh run needs,
`cake_bin` with the absolute path to the binary under test, and the policy,
tool set, and prompt with the scenario. Omit model, profile, and
reasoning-effort overrides unless the scenario tests them, so the fresh run
uses the user's settings.

Wait for the child to exit and read its output:

```bash
"$REX_BIN_DIR/Rex" wait -s "$session" "$block" --for 2m --json
"$REX_BIN_DIR/Rex" capture -s "$session" -b "$block" --trim
```

`block call -s "$session" -b "$block" process` reports `last_exit` (null while
running, `exit_code` after exit) rather than a `running` boolean; do not poll it
for `.running`. A zero exit from an `open` command does not prove the intended
application launched; check an observable result such as the frontmost
application, before and after.

For a grant report that reflects a fresh environment, run the inspection in the
same Rex session rather than inside the current Cake's Bash, then capture the
new block. `Rex run` prints the new block's JSON, not the command's output:

```bash
tab=$("$REX_BIN_DIR/Rex" run -s "$session" -c "$PWD" --label Grants --keep-open \
  --focus=false --wait --json -- "$cake_bin" debug grants \
  --sandbox workspace-write-interactive --json)
"$REX_BIN_DIR/Rex" capture -s "$session" \
  -b "$(printf '%s' "$tab" | jq -er '.block_ids[0]')" --trim
```

Kill the verification session when done and confirm it is gone:

```bash
"$REX_BIN_DIR/Rex" kill "$session"
"$REX_BIN_DIR/Rex" ls --json
```

Remove any temporary files; never leave the verification session behind.

## 7. Common failures

| Symptom | Interpretation |
| --- | --- |
| Write beneath `target/` denied | Confirm working directory and policy; the workspace is writable only under `workspace-write`. |
| Cargo cache or registry access fails | Find the effective `CARGO_HOME`; shared config grants the resolved Cargo/Rustup homes under `workspace-write`. |
| `/tmp` denied on macOS | Compare `/tmp` with canonical `/private/tmp`; both forms must be represented. |
| `flock`/`fcntl` fails on macOS | Trace for a denied `file-lock` or path operation; Seatbelt grants `file-lock` separately. |
| `flock`/`fcntl` fails on Linux | Trace the accessed file and ordinary filesystem op; Landlock has no lock permission. |
| Landlock partially/not enforced | Treat as sandbox unavailability; verify kernel support rather than widening paths. |
| `test -r` says readable but `cat` is denied on Linux | Landlock does not restrict `access(2)`; test with an actual read (§2, §4). |
| `ls ~/.ssh` denied on Linux | Expected: only macOS grants directory listing. Grant the individual key or metadata file, never `~/.ssh` (§4). |
| SSH key authentication fails or the key is denied | Grant the individual key file in global `[sandbox].read_only`; never the `~/.ssh` directory (§4). |
| `ssh` cannot append to `~/.ssh/known_hosts` | The file is read-only to the sandbox. Update it outside cake or point `UserKnownHostsFile` at a file in a writable directory; `writable = ["~/.ssh"]` is never the fix. |
| `Could not open a connection to your authentication agent` | `SSH_AUTH_SOCK` is unset or the agent is not reachable. Start the agent outside cake, inherit the socket, and check `cake doctor --json` (§4). |
| Git authentication fails though `~/.gitconfig` is readable | The config is readable; the credential helper's store or socket may not be. Identify the helper and grant only the specific path it needs. |
| Linux `Permission denied` marked `[Possible sandbox restriction]` | EACCES is ambiguous; confirm with grants and `ls -l`, not the marker alone (§2). |
| Nested `cake` aborts with `Error: File exists (os error 17)` before any output | The outer sandbox denies the writes the inner run needs to `~/.cache/cake` / `~/.local/share/cake`; set `CAKE_DATA_DIR` or grant them (§6). |
| Inner `--sandbox read-only` has no effect | macOS Seatbelt cannot nest; the inner profile is skipped and the outer policy governs (§6). |

## 8. Verify and report

After changing grants: repeat the original command from the original working
directory with the original policy and grants, and show that an **unrelated**
path is still blocked. Record the platform, denied operation and path, the rule
or grant changed, and any check that could not run.

To verify behavior the current outer sandbox would mask, such as an interactive
policy launch or a fresh invocation's grants, run the Rex-launched fresh Cake in
§6 and record its policy, command, and observable result.

For a nested invocation, also record the outer policy and whether
`CAKE_DATA_DIR` was overridden.
