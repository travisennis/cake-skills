# Vanished Work: Hook-Runner Worktree Patches

Read-only procedure for one symptom: a session reports that uncommitted work disappeared, or shows a clean worktree it cannot explain, while `HEAD`, the reflog, and `git stash list` contain nothing that accounts for it.

This branch exists because the obvious Git reasoning has a hole. A hook runner that manages unstaged changes can move files out of the working tree without leaving a commit, a stash entry, a reflog entry, or a branch move. When the runner is interrupted before it restores them, the checkout stays clean and the only surviving record may be a patch file in the runner's own cache.

Load this from Phase 4 of the [runbook](../SKILL.md). The session-side queries it relies on are in [jq-recipes.md](jq-recipes.md).

## Why a clean reflog and an empty stash list prove less than they appear

A hook runner such as `prek` or `pre-commit` installs itself as a Git hook shim (normally under the path returned by `git rev-parse --git-path hooks`). Git, not Cake, invokes it. Some runners snapshot changes they must not disturb --- most often the unstaged diff, so hooks see a clean tree --- with this sequence:

1. Write the current diff of the affected tracked files to a patch file in the runner's cache.
2. Revert those paths in the working tree.
3. Run the hooks against the now-clean checkout.
4. Re-apply the patch to put the changes back.

If step 3 is interrupted, step 4 never runs. The files are gone, and every Git-level signal says nothing happened:

- `HEAD` does not move, so the reflog has no entry.
- The snapshot is a file in the runner's cache, not a `git stash`, so `git stash list` is empty.
- A reverted working tree is not a commit or a branch, so no other ref changes.
- The patch file is outside the repository, so `git status` cannot see it.

Two nearby records do **not** cover this case, and treating them as evidence is the original misdiagnosis:

- `hook_event` session records describe Cake's own hook protocol (the scripts configured in `.cake/hooks.json` and the global Cake config). A runner that Git invoked never appears there, so missing `hook_event` entries say nothing.
- Cake sees the interrupted command as a `Bash` or `BashSession` result. A normal `Bash` foreground `timeout` is **only a yield window**, not a kill: it defaults to 60 seconds and is clamped to 1--60, and when it expires the output ends with `[still running | session: bash_... | ...s]` and explicitly says the command was NOT killed. The command keeps running under the same sandbox. `BashSession` `read` returns only new output and waits up to `wait` seconds (default 10, capped at 120; `0` polls immediately); `kill` requests termination of the process group; `list` lists live and recently exited sessions.

Actual termination leaves different evidence. A completed `Bash` or `BashSession` result can contain an exit footer (for example, `[exit:-1 | total ...s]` in `BashSession`) followed by `[Session killed.]` (an explicit kill) or `[Session hard wall clock reached.]` (the configured `[limits].bash_session_max_seconds` hard wall; the documented default is 3600 seconds). The hard-wall marker proves the configured wall-clock limit fired; elapsed time alone does not prove its numeric value, and the session transcript does not normally record that setting. A turn cancellation, Cake process exit/crash, or a hosting harness can also interrupt the process without either marker. An ordinary foreground yield, generic `timeout` text, or a 60-second duration is not evidence that the hook was killed.

## Evidence discipline: direct versus inference

Keep the two apart in the report. This failure mode is easy to assert and hard to prove, and it was previously blamed on the wrong actor.

- **Direct evidence.** A patch file in an identified runner's cache whose diff contains the missing content (a distinctive line, a path, or text the session itself printed), whose timestamp is consistent with the disappearance window, and whose affected content is actually missing now. It must also be tied to the runner installed as the Git hook that gated the command. Only this supports naming the hook runner as the cause of the snapshot and surviving copy. A patch name, file path, or matching file path alone is insufficient: runner caches can be shared across repositories and runs, and a patch can contain unrelated dirty files or files that are still present.
- **Attribution of the interruption.** Proving the runner *snapshotted* the work is separate from proving *how* restoration was interrupted. An explicit `BashSession` kill call/output, `[Session killed.]`, `[Session hard wall clock reached.]`, a cancelled/interrupted task, or a known process crash can support the interruption claim. Without one, say the populating command was interrupted by an unidentified mechanism and list the alternatives.
- **Inference.** A hook runner is installed and a command it gates ran in the window, but no patch matches; or a patch exists at the right time with unrelated content; or multiple patches are plausible; or the cache is unreadable, missing, pruned, or on another host/environment. Report this as a candidate, not a finding.

A missing patch weakens the hook hypothesis without disproving it. Snapshots can be pruned or cleaned, the cache can be inaccessible, the command may have run under a different user, `HOME`, `XDG_CACHE_HOME`, `PREK_HOME`, or `PRE_COMMIT_HOME`, or on another machine/container. A runner version can use a different layout, and a snapshot may never have been written or may have failed. A patch that still exists is also not by itself proof that a restore failed: check that the missing work is actually absent and that no later copy or successful restoration accounts for it.

When the evidence is only circumstantial, name the alternatives the evidence does not exclude --- an agent-initiated `git checkout`, `git restore`, or `git stash` in the session; another worktree, repository, or Cake session; a turn-boundary restore performed by a hosting harness; an editor or other process holding or replacing the files; a different runner/cache environment --- and say what would discriminate between them.

## Step 1: Pin the loss to a moment and a command

Establish when the files were present and when they were gone, then find the command in between. The call that invoked the runner is usually a `git push`, `git commit`, or `git commit --amend`; read its end time and output. An interrupted hook often leaves a yielded Bash session or a termination marker, but does not always, so treat the query below as a first filter rather than the only trace:

```bash
jq -s -r '
  (map(select(
      .type == "function_call" and .call_id != null
      and (((.name // "") | ascii_downcase) == "bash"
           or ((.name // "") | ascii_downcase) == "bashsession")
    )) | INDEX(.call_id)) as $calls
  | .[]
  | select(.type == "function_call_output" and .call_id != null)
  | ($calls[.call_id] // null) as $call
  | select($call != null)
  | (.output // "") as $out
  | select($out | test("\\[still running \\| session: bash_|\\[Session (killed|hard wall clock reached)\\]|\\[running \\| session: bash_|\\[exit:-1 \\|"))
  | [
      .timestamp,
      .call_id,
      $call.name,
      ($call.arguments
       | if type == "string" then
           (try (fromjson | (.action? // .command?)) catch "<unparsed>")
         else null end),
      ($out | split("\n")
            | map(select(test("session: bash_|\\[Session |still running|^\\[exit:-1 \\|")))
            | join(" | "))
    ]
  | @tsv
' "$SESSION"
```

Explicit kill calls are also direct evidence, even when the final output is short or was later externalized:

```bash
jq -r '
  select(.type == "function_call"
         and ((.name // "") | ascii_downcase) == "bashsession")
  | (if (.arguments | type) == "string"
     then (try (.arguments | fromjson) catch null)
     else .arguments end) as $args
  | select($args.action? == "kill")
  | [.timestamp, .call_id, ($args.session // "")]
  | @tsv
' "$SESSION"
```

A `function_call_output` of at least 16 KiB may be externalized as `"output": ""` plus a lowercase SHA-256 `content_id`. Hydrate the blob at `{session_id}.blobs/<content_id>` as UTF-8 before relying on a missing marker; a missing, corrupt, non-regular, or non-UTF-8 blob is unavailable evidence, not evidence that the command was not killed. Prefer the original top-level output over copies in `compaction.retained`.

A kill request is asynchronous: `BashSession` `kill` waits briefly for exit and may return `Kill requested for Bash session ..., but it has not exited; use BashSession read to check it`. Follow up with `BashSession` `read`; a later footer with `[exit:-1 | total ...s]` and `[Session killed.]` or `[Session hard wall clock reached.]` is the observable termination. Completed sessions remain readable only for a bounded retention period (`[limits].bash_session_exited_ttl_seconds`, documented default 600 seconds), and sessions do not survive Cake restarts.

Then read the `function_call` and `function_call_output` immediately preceding the disappearance: the command (including `cwd`, `timeout`, and `background` arguments), its wall-clock `timestamp`, and its hydrated output. `git push`, `git commit`, and `git commit --amend` are the commands that most often invoke a runner.

Convert the window to UTC bounds and list every record in it, so the loss is bracketed by session evidence rather than by memory:

```bash
jq -r --arg from "2026-08-10T03:29:00Z" --arg to "2026-08-10T03:31:00Z" '
  select(.timestamp != null)
  | (.timestamp | sub("\\.[0-9]+Z$"; "Z")) as $ts
  | select($ts >= $from and $ts <= $to)
  | [$ts, .type, (.name // .call_id // "")] | @tsv
' "$SESSION"
```

Session timestamps are RFC3339 UTC; normalize fractional seconds before comparing and allow a small tolerance for clock and timestamp-precision differences. Both recipes are also in [jq-recipes.md](jq-recipes.md). `function_call` and `function_call_output` carry `timestamp` values, so a patch timestamp can be compared with the calls around it. Do not treat a foreground Bash return, ordinary command output that mentions a timeout, or a 60-second duration as proof of a kill; a real kill is shown by the session termination markers or an explicit kill/interruption record above.

## Step 2: Identify the runner Git invoked

Read the shims, which name the runner, and the configuration next to them, which names its hooks:

```bash
HOOK_DIR="$(git rev-parse --git-path hooks)"
ls -l "$HOOK_DIR"
sed -n '1,20p' "$HOOK_DIR/pre-commit" "$HOOK_DIR/pre-push" 2>/dev/null
```

Using Git's resolved hook path handles linked worktrees and `core.hooksPath`. Check the repositories' hook configuration for the runner's identity and stages: `prek.toml`, `.pre-commit-config.yaml`, `lefthook.yml`, or a `husky` directory. The `stages` or hook type tells you which Git command triggers it. A `pre-commit` hook does not run on `git push`, and a `pre-push` hook does not run on `git commit`; verify the stage instead of assuming it from the runner name.

Resolve the runner's cache root only after identifying the runner from the shim. Do not run hooks, installers, or anything that can mutate the cache; only inspect paths and ordinary patch files. Set `RUNNER` from the shim:

```bash
RUNNER=prek  # or: pre-commit
case "$RUNNER" in
  prek)
    if ! RUNNER_CACHE="$(prek cache dir)"; then
      if [ -n "${PREK_HOME:-}" ]; then
        printf '%s\n' 'prek cache dir failed; using PREK_HOME as a candidate, not proof of the hook environment' >&2
        RUNNER_CACHE="$PREK_HOME"
      else
        printf '%s\n' 'prek cache dir failed and PREK_HOME is unset; cache root unknown, do not guess' >&2
        RUNNER_CACHE=""
      fi
    fi
    ;;
  pre-commit)
    RUNNER_CACHE="${PRE_COMMIT_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}/pre-commit}"
    ;;
  *)
    printf 'Resolve the cache layout for %s from its documentation; do not guess.\n' "$RUNNER" >&2
    exit 1
    ;;
esac
printf '%s\n' "$RUNNER_CACHE"

if [ -z "$RUNNER_CACHE" ]; then
  printf '%s\n' 'cache root could not be resolved from this environment; patch hypothesis untested' >&2
elif [ ! -e "$RUNNER_CACHE" ]; then
  printf 'cache root missing or not visible from this environment: %s\n' "$RUNNER_CACHE" >&2
elif [ ! -d "$RUNNER_CACHE" ]; then
  printf 'cache root is not a directory: %s\n' "$RUNNER_CACHE" >&2
elif [ ! -r "$RUNNER_CACHE" ] || [ ! -x "$RUNNER_CACHE" ]; then
  printf 'cache root is not readable/searchable: %s\n' "$RUNNER_CACHE" >&2
else
  printf 'cache root readable: %s\n' "$RUNNER_CACHE"
fi
```

The runner ran in Cake's Bash environment, which may have had a different `HOME`, `XDG_CACHE_HOME`, `PREK_HOME`, or `PRE_COMMIT_HOME` from the analyzing shell, or may have been on another host/container. Confirm those before treating the current path as authoritative. A missing path, a permission denial, or a traversal failure means the cache could not be inspected; it is not a negative patch result.

Do not guess a layout for a runner you have not identified or for an unknown version. The two runners here have different names and timestamp units: `prek` commonly writes `<cache>/patches/<epoch-ms>-<pid>.patch`, while `pre-commit` commonly writes `patch<epoch-seconds>-<pid>` at the root of its store directory. Both are ordinary diff files, so find them by content (Step 3) rather than by name alone.

## Step 3: Locate candidate patches by time and by content

Only inspect a cache root that exists and is readable. List files with explicit byte sizes and epoch-second modification times; do not hide `find` errors and do not let a size cap silently omit candidates:

```bash
# macOS: epoch seconds, bytes, path
find "$RUNNER_CACHE" -type f -exec stat -f '%m %z %N' {} + 2>&1

# Linux: epoch seconds, bytes, path
find "$RUNNER_CACHE" -type f -exec stat -c '%Y %s %n' {} + 2>&1
```

Here `%m`/`%Y` are modification times in seconds since the epoch (not a portable creation time), and `%z`/`%s` are sizes in bytes. File mtimes can be changed by copying, touching, or extracting, and coarse filesystem timestamps can differ from the runner's filename time; treat mtime as corroborating evidence, not as authoritative creation time. A convenience recent-file query is `find "$RUNNER_CACHE" -type f -mmin -240 -print 2>&1`, where `-mmin` is minutes relative to the analysis clock (240 minutes is four hours). It is only a convenience filter and is not anchored to the session window; a loss discovered later can lie outside it.

Content discovery is the robust path. The command below searches regular files smaller than 10 MiB (10,485,760 bytes; `c` means byte units), and the second lists files at or above that cap so they are not silently treated as absent:

```bash
# Anything shaped like a Git or unified diff (errors stay visible).
find "$RUNNER_CACHE" -type f -size -10485760c \
  -exec grep -Ilm1 -E '^(diff --git |Index: |--- a/)' {} + 2>&1

# Files at or above 10 MiB, listed separately; inspect them explicitly if relevant.
find "$RUNNER_CACHE" -type f -size +10485759c -print 2>&1
```

If `find` or `grep` reports permission, traversal, or read errors (or returns a nonzero status other than grep's no-match status), the search is incomplete, not empty. Do not pipe these through `head` before checking for errors, and do not suppress `stderr` with `2>/dev/null`. If your platform's `find -size` rounds differently, verify candidate sizes with the `stat` byte column; never equate "outside the search cap" with "no patch exists."

`prek` names patches `<epoch-milliseconds>-<pid>.patch`, so its filename carries the snapshot time in **milliseconds**:

```bash
PATCH="$RUNNER_CACHE/patches/1786332581000-12345.patch"
NAME="$(basename "$PATCH" .patch)"
MS="${NAME%%-*}"
case "$MS" in
  *[!0-9]*|"")
    printf 'not a numeric millisecond timestamp: %s\n' "$MS" >&2
    ;;
  *)
    SECONDS_SINCE_EPOCH=$((MS / 1000))
    # macOS
    date -u -r "$SECONDS_SINCE_EPOCH" '+%Y-%m-%dT%H:%M:%SZ'
    # Linux
    date -u -d "@$SECONDS_SINCE_EPOCH" '+%Y-%m-%dT%H:%M:%SZ'
    ;;
esac
```

`pre-commit` names patches `patch<epoch-seconds>-<pid>`, so its filename carries **seconds**, not milliseconds:

```bash
PATCH="$RUNNER_CACHE/patch1786332581-12345"
NAME="$(basename "$PATCH")"
SECONDS_SINCE_EPOCH="${NAME#patch}"
SECONDS_SINCE_EPOCH="${SECONDS_SINCE_EPOCH%%-*}"
case "$SECONDS_SINCE_EPOCH" in
  *[!0-9]*|"")
    printf 'not a numeric second timestamp: %s\n' "$SECONDS_SINCE_EPOCH" >&2
    ;;
  *)
    # macOS
    date -u -r "$SECONDS_SINCE_EPOCH" '+%Y-%m-%dT%H:%M:%SZ'
    # Linux
    date -u -d "@$SECONDS_SINCE_EPOCH" '+%Y-%m-%dT%H:%M:%SZ'
    ;;
esac
```

For a runner with no timestamp in the name, or when the filename format is unknown or ambiguous, use the file's modification time in UTC. Prefer epoch seconds over formatted local output:

```bash
# macOS: mtime in epoch seconds
MTIME="$(stat -f '%m' "$PATCH")"
# Linux: mtime in epoch seconds
MTIME="$(stat -c '%Y' "$PATCH")"

# macOS
date -u -r "$MTIME" '+%Y-%m-%dT%H:%M:%SZ'
# Linux
date -u -d "@$MTIME" '+%Y-%m-%dT%H:%M:%SZ'
```

Do not infer the runner solely from a glob or an `.patch` suffix. Confirm the runner from the shim and configuration, and verify the expected name shape before doing epoch arithmetic. Conversion examples above print whole seconds; retain the millisecond remainder separately when comparing subsecond timestamps, and state the precision you used.

## Step 4: List and search a candidate patch

Use read-only Git stats when the patch parses; this does not apply or restore anything:

```bash
git apply --numstat -- "$PATCH"
```

For a simple fallback or a raw file list, the `diff --git` header is a heuristic (quoted paths, renames, and paths containing spaces can make the `sed` extraction imprecise):

```bash
grep -E '^diff --git ' "$PATCH" | sed -E 's#^diff --git a/(.*) b/.*#\1#'
```

Search the patch for a distinctive string or a known path. Use fixed-string matching and `--` so a pattern beginning with a dash is not parsed as an option:

```bash
grep -nF -e '<distinctive line from the lost edit>' -e '<lost/path.rs>' -- "$PATCH"
```

Search for something the session itself can supply: a line the model wrote, a path the session edited, or a symbol quoted in a tool output. A patch that contains only the missing path is a weak candidate; a patch whose hunk body contains distinctive missing content and whose timestamp falls in the window is direct evidence of the snapshot. Compare the patch against the current worktree and the session's edit history. Expect the snapshot to be broader than the loss: a runner captures the whole dirty set, so a patch may list files that are still present. Only content that is actually absent and otherwise unaccounted for is relevant to the disappearance.

## Step 5: Decide and report

- **Matching patch, consistent time, and actually missing content.** Direct evidence of the runner snapshot and surviving copy. Describe the mechanism: the runner snapshotted the dirty tree at that timestamp, the gated command was interrupted before restoration, and the patch is the surviving copy of the work. Cite the patch path, its timestamp conversion, the affected path/content, and any specific termination evidence. If termination evidence is absent, say the snapshot is direct evidence but the interruption mechanism is not established. Note where the patch is and what it contains so the user can recover it.
- **Multiple plausible patches.** Do not choose solely by nearest mtime or filename. Report the ambiguity, the matching and non-matching evidence for each candidate, and what would distinguish them (exact missing line, path, hook stage, repository context, timestamp).
- **No matching patch.** Inference only. State which runner is installed, which command ran, and whether the cache was readable; then list the alternatives from the evidence section with the discriminating check for each. Do not name the runner as the cause.
- **Cache missing, unreadable, pruned, or on another host/environment.** Say the hypothesis could not be tested. Do not treat the absence of a visible patch as a negative result. Even a readable but empty cache does not rule out pruning or a different hook environment.

Never treat "a hook could have done this" as the finding, and never claim that every unexplained clean worktree has this cause. A retained patch alone does not prove a failed restore; the missing files and the failure to restore them must be established independently.

## Worked example (generalized)

An agent is asked why two files it edited during a task are no longer in the worktree, and finds a clean `git status`, an unchanged `HEAD`, an empty reflog for the window, and nothing in `git stash list`.

Step 1 finds the last Bash calls before the disappearance:

```text
2026-08-10T03:29:41Z  call_00_abc123  git push --force origin HEAD
```

and its initial output:

```text
[still running | session: bash_... | 60.0s]
The command was NOT killed; it is still running. Use BashSession with session "bash_..." to poll for new output or kill it.
```

That 60-second return is only a yield; the hook has not been shown to be killed. Suppose a later call records:

```json
{"action":"kill","session":"bash_..."}
```

with output:

```text
[exit:-1 | total 62.3s]
[Session killed.]
```

or, if no explicit kill occurred and the process eventually reached the configured hard wall, a later `BashSession` read instead shows:

```text
[exit:-1 | total ...s]
[Session hard wall clock reached.]
```

Either marker is evidence of actual termination; the foreground yield alone is not. If neither appears, report that interruption is not established rather than claiming a kill.

Step 2 finds a runner installed as the repository's `pre-push` hook, configured in `prek.toml`. Step 3 finds one patch written in that window:

```text
.../patches/1786332581000-12345.patch
```

Its `prek` millisecond filename decodes to `2026-08-10T03:29:41Z`, matching the push window. Step 4 lists its contents and finds the two missing paths and the exact line the agent had written:

```bash
git apply --numstat -- "$PATCH"
grep -nF -e '<distinctive line>' -- "$PATCH"
```

Here the matching patch content proves the runner snapshotted the dirty tree, and a `[Session killed.]` or `[Session hard wall clock reached.]` marker proves process termination; a kill request alone does not. Alone, neither the matching patch nor the termination marker proves ordering between snapshot and restoration or the cause of loss. Additional direct evidence—for example, a hook stage log showing execution order—is required before attributing loss to the runner. The report may confirm the snapshot and surviving copy and include the patch path and file list so the changes can be recovered without a re-edit, but it does not apply, restore, or delete the patch, and without linking evidence it records ordering and cause as inference.

## Platform notes

Patch filename timestamps differ by runner: `prek` uses epoch milliseconds, `pre-commit` uses epoch seconds. File modification times from `stat` are epoch seconds here, and session timestamps are RFC3339 UTC (possibly with fractional seconds). Convert everything to UTC before comparing; account for the different precisions and for clock skew, and state that a whole-second conversion loses a millisecond remainder. Sizes are bytes in the `stat` column and in `find -size ...c`; `-mmin` uses minutes, `-size ...M` (not used above) is MiB-based and may round, so prefer exact byte units and inspect large files separately.

The commands above split macOS `date -r` and `stat -f` from GNU `date -d` and `stat -c`, the same platform split used in the [runbook](../SKILL.md). On a different filesystem or host, do not assume matching timestamps, inode metadata, or cache visibility without saying so in the report.

## Safety

Read-only, like the rest of the runbook. Do not apply, restore, delete, move, or copy a runner patch while analyzing; a live runner may still own it, and the patch is the evidence. Do not run hooks, installers, or commands that modify the runner cache. `git apply --numstat` only reports stats. Do not commit a real patch or a machine-specific cache path into the repository; quote only the smallest useful excerpt in the report.
