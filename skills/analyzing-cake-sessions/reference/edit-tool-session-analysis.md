# Edit Tool Session Analysis

This document describes a repeatable strategy for finding, extracting, and assessing `Edit` tool use in persisted cake session files. The goal is to analyze many real sessions and build an evidence-backed list of ways the Edit tool fails or underperforms.

## Scope

Use this method for persisted session JSONL files, usually:

```bash
~/.local/share/cake/sessions/{session_id}.jsonl
```

or:

```bash
$CAKE_DATA_DIR/sessions/{session_id}.jsonl
```

Current sessions use format version 4. The first record should be `session_meta`, each invocation starts with `task_start`, and tool calls are represented by paired `function_call` and `function_call_output` records correlated by `call_id`.

A session that has externalized a payload also has an adjacent `{session_id}.blobs/` directory. A `function_call_output` whose retained text is at least 16 KiB may store `"output": ""` plus a lowercase SHA-256 `content_id` instead of the text. Read the matching blob before judging the Edit; an empty `output` does not mean an empty result. A `compaction` record's `retained` tail can also contain copies of calls and outputs; prefer the original top-level records for line-level evidence.

## How Edit Executes

Use the current behavior below when classifying a call. It is the source of the success, failure, and diagnostic signals later in this document.

### Arguments, repair, and limits

- `Edit` requires a `path` and a non-empty `edits` array, with at most 20 edits per call. Each edit has exactly `old_text` and `new_text`; unknown fields and wrong types fail strict deserialization.
- Argument parsing applies a conservative JSON repair pass first. Repair only escapes raw control characters inside JSON strings when the complete repaired payload is valid JSON; it never removes trailing data such as extra objects, braces, or provider markup.
- The raw model string remains on `function_call.arguments`. A raw argument string can therefore fail `jq ... fromjson` even though Cake repaired and executed it. A `fromjson` failure alone is not evidence of an Edit failure; inspect the matching output.
- Edit validates the path for writing, opens the target as a regular file, and reads it fresh. The tool description asks for a prior `Read`, but execution does not enforce one.
- Edit refuses an input file larger than `[limits].edit_max_file_bytes` (documented default 16 MiB) before reading it. This limit is independent of `Read`'s output and per-line limits. The diagnostic names the file size in bytes, the configured limit, and the `edit_max_file_bytes` setting.
- Any null byte causes a binary-file rejection. Invalid UTF-8 is rejected. A UTF-8 BOM is stripped for matching and restored on write.

### Exact matching, no-ops, and atomic preflight

- An edit whose `old_text` and `new_text` are identical is a no-op and is skipped before matching, even if that text does not occur. It is not applied, written, or included in the applied-edit count.
- Matching is exact after CRLF line-ending normalization. A file containing CRLF has CRLF normalized to LF for lookup, and bare LF in `new_text` is converted back to CRLF on replacement; bare CR characters are preserved. `old_text` is compared against the LF-normalized content.
- Every non-no-op edit is preflighted against the original file before anything is written. Its `old_text` must match exactly once. All matches are located, sorted by position, and checked for overlap; adjacent edits are allowed, but overlapping regions are rejected.
- Preflight is atomic. Any parse, file, match, ambiguity, or overlap failure leaves the file byte-for-byte unchanged. Single-edit failures say `No edits were applied; the file is unchanged.` Multi-edit failures add `Edit is atomic: all edits in a single call succeed together, or none are applied.` and include a compact `Preflight summary:` block, capped at six status lines:
  - earlier edits that matched exactly once during preflight (not yet applied),
  - skipped no-op edits,
  - the edit that failed,
  - later edits marked not evaluated after the failure.
- Only after every non-no-op edit passes preflight are the replacements applied in reverse position order to one new content string, followed by a single replacement write. "Matched exactly once" in a failed preflight summary must never be read as "partially applied."

### Replacement safeguards

- Replacement uses a hidden staged sibling and an atomic rename. The target's identity, permissions, and content digest from Edit's read snapshot are revalidated before staging and again immediately before publication.
- A concurrent change, replacement by a symlink or non-regular file, or other publication failure returns `Failed to write file '<path>': ...` and does not publish a partial file.
- A successful write updates per-run Read tracking (`record_edit`) and then generates the unified diff shown in the output. A no-op call performs no replacement, records no edit, and produces no diff.

### Read tracking and diagnostics

Edit does not enforce Read-before-edit. It reads the file itself, and Read history is consulted only to enrich a no-match diagnostic. The diagnostics are best-effort strings appended to the normal no-match error, not independent failure categories:

- If the last tracked `Read` predates an earlier successful `Edit` in the same run, the message says the Read is stale because an earlier Edit may have changed the file, and recommends re-reading the affected range.
- If the last Read recorded at least one truncated line and `old_text` contains the literal marker `... (line truncated to`, the diagnostic explains that the marker is not in the file and recommends inspecting the full line with `Bash` (for example `sed -n '<line>p' <path>`).
- If the last Read was partial and `old_text` contains both `[... ` and `continue with start_line=`, the diagnostic says not to include the footer in `old_text`.
- If the Read was partial and the nearest or uniquely matching line lies outside the Read's range, the diagnostic names the range covered, points at the apparent line, and suggests a `start_line`/`end_line` window (ten lines of context). If the Read stopped at the output byte limit, the diagnostic says so.
- If the apparent line is among the lines the Read truncated at its per-line byte limit, the diagnostic says `old_text` cannot match text beyond that limit and recommends inspecting the full line with `Bash`.

These hints depend on the most recent tracked Read, a partial or truncated observation, and a best-effort line match from the file. Absence of a hint does not prove the Read was adequate, and an absent Read is not itself a tool failure. The relevant Read limits are `read_default_end_line`, `read_max_output_bytes`, and `read_max_line_bytes`; they are distinct from Edit's `edit_max_file_bytes`.

### Actual output and failure diagnostics

Successful non-empty application starts with `Applied N edit(s) to: <path>`, where `N` counts applied non-no-op edits, followed by a unified diff. If some edits were skipped as no-ops, the output also contains `Skipped M no-op edit(s): Edit... of ...: old_text and new_text were identical.` An all-no-op call instead returns a non-error result containing the skipped summary and `No changes made to: <path>`, with no diff.

Direct failures include:

- Argument JSON or strict-shape failure after the conservative repair pass (invalid JSON, trailing data, unknown fields, missing or wrong-typed fields).
- `No edits provided. At least one edit is required.` or `Too many edits (N). Maximum 20 edits per call...`.
- Path validation failure, path not found/not a file (`Path is not a file: <path>`), read failure, binary rejection (`Cannot edit binary file: <path> (detected null bytes)`), invalid UTF-8 rejection (`File contains invalid UTF-8: <path>`), or the oversized-file diagnostic: `Cannot edit file '<path>': file is <size> bytes, exceeding the configured Edit input limit of <max> bytes. Increase [limits].edit_max_file_bytes or edit a smaller file.`
- No match: `Edit I of N failed in <path>: could not find the exact text to replace. The old_text must match exactly, including all whitespace and newlines.` This may be followed by `Nearest matching context in file:` (a best-effort line hint), any applicable Read diagnostic above, the preflight summary, an atomic no-change notice, and `Retry by re-reading the target range and providing a narrower old_text, or split the request into smaller edits.`
- Ambiguous match: `Edit I of N failed in <path>: old_text matches C locations but must match exactly 1.` It lists up to five `Candidate match contexts` (one line of context either side, lines truncated to 160 characters, with `Showing first 5 of C matches` when there are more) and asks for more surrounding context.
- Overlap: `Edits A and B (of N) overlap in <path>; each edit must target a distinct region.` followed by the preflight summary, the atomic notice, and advice to combine the edits.
- Write failure, including the snapshot-revalidation message `Failed to write file '<path>': ...`.

A missing, unreadable, non-regular, digest-mismatched, or non-UTF-8 blob makes the Edit output unavailable; it does not turn the call into a tool failure or an empty success. A result stored only as a not-retained preview is also incomplete evidence.

## Finding Edit Calls

Start with session validation and task boundaries (the header is the first non-empty record):

```bash
SESSION="${CAKE_DATA_DIR:-$HOME/.local/share/cake}/sessions/{session_id}.jsonl"
awk 'NF { print; exit }' "$SESSION" | jq '.'
jq -r '.type' "$SESSION" | sort | uniq -c
jq 'select(.type == "task_start" or .type == "task_complete")' "$SESSION"
```

Count Edit calls:

```bash
jq -r 'select(.type == "function_call") | .name' "$SESSION" | sort | uniq -c
```

List Edit call sites with line numbers, call ids, target paths, and edit counts. The parse is guarded so one malformed argument string does not abort the whole report; a null path or count means strict parsing failed and needs output inspection:

```bash
jq -r '
  def edit_args:
    (if type == "string" then (try fromjson catch null) else . end)
    | if type == "object" then . else null end;
  select(.type == "function_call" and ((.name // "") | ascii_downcase) == "edit")
  | (.arguments | edit_args) as $args
  | [
      input_line_number,
      .call_id,
      ($args.path // "<unparsed or non-strict JSON>"),
      ($args.edits | if type == "array" then length else null end)
    ]
  | @tsv
' "$SESSION"
```

For deeper inspection, print Edit calls with their raw arguments and a guarded parse. Always keep the raw string: a repaired call may execute successfully even when `fromjson` fails.

```bash
jq '
  select(.type == "function_call" and ((.name // "") | ascii_downcase) == "edit")
  | {
      line: input_line_number,
      call_id,
      raw_arguments: .arguments,
      parsed_arguments: (
        .arguments
        | if type == "string" then (try fromjson catch null) else . end
      )
    }
' "$SESSION"
```

## Hydrating Externalized Edit Outputs

An Edit `function_call_output` is authoritative only after hydration. Use the original top-level output record, not a copy inside `compaction.retained`. Hydration is read-only:

1. If top-level `output` is non-empty, use it directly. If `content_id` is also present, Cake verifies that the inline bytes match the digest; keep the inline text.
2. If `output` is empty and `content_id` is present, Cake validates the lowercase 64-character SHA-256 `content_id`, reads `{session_id}.blobs/<content_id>` as a non-symlink regular file, verifies its SHA-256 equals `content_id`, and requires valid UTF-8. Use `cake replay` below instead of manual `cat`/`shasum`: shell checks race with replacement, skip the UTF-8 check, and can dump an entire payload.
3. A missing, unreadable, non-regular, mismatched, or invalid-UTF-8 blob is an unavailable payload, not empty output; replay reports it as `replay_error`.
4. Empty `output` with no `content_id` is the valid empty-output case. A not-retained preview is incomplete evidence.

Hydrate with read-only `cake replay`, scoped to one call and a bounded preview. Replay resolves the UUID under the sessions root (`${CAKE_DATA_DIR:-$HOME/.local/share/cake}/sessions`), so use it only when `SESSION` is that canonical file and the header UUID matches its filename; otherwise replay reads a different session or fails. For a copied transcript, place it at `<root>/sessions/<uuid>.jsonl` with its `<uuid>.blobs/` sibling and set `CAKE_DATA_DIR=<root>`:

```bash
SESSION_ID="$(awk 'NF { print; exit }' "$SESSION" | jq -r '.session_id')"
SESSIONS_DIR="${CAKE_DATA_DIR:-$HOME/.local/share/cake}/sessions"
CALL_ID=call_...

if [ "$SESSION_ID" = "$(basename "$SESSION" .jsonl)" ] &&
   [ "$SESSION" -ef "$SESSIONS_DIR/$SESSION_ID.jsonl" ]; then
  (
    set -o pipefail
    cake --output-format stream-json replay "$SESSION_ID" 2>/dev/null |
      jq -c --arg id "$CALL_ID" '
        if .type == "replay_error" then {replay_error: .}
        elif .type == "function_call_output" and .call_id == $id then
          {
            call_id,
            hydration: (if (.output // "") == "" then "empty" else "inline" end),
            output_bytes: ((.output // "") | utf8bytelength),
            output: ((.output // "")[0:500])
          }
        else empty end
      ' ||
      printf 'replay failed; payload unavailable\n' >&2
  )
else
  printf 'replay unavailable: %s is not %s/%s.jsonl\n' \
    "$SESSION" "$SESSIONS_DIR" "$SESSION_ID" >&2
fi
```

Replay hydrates `content_id` to inline `output` and omits `content_id`; it is read-only, validates record order, and emits `replay_error` on a corrupt transcript or any missing, non-regular, digest-mismatched, or non-UTF-8 blob (replay hydrates the whole session, so an unrelated bad blob also fails it). Treat `replay_error` or a nonzero pipeline status as unavailable, not as empty output. Replay emits stream records without raw transcript line numbers, so keep the raw JSONL for evidence pointers. Duplicate `call_id` pairs are a session-integrity finding: the filter emits every matching output instead of choosing one, so report each match and its raw transcript lines and never silently pick one.

## Correlating Calls And Outputs

Every Edit assessment should correlate only an Edit call with its matching Edit output:

- Build the set of `call_id` values from `function_call` records whose `name` is `Edit` (case-insensitive), and select only `function_call_output` records in that set. Do not list or attribute outputs from other tools.
- Prefer the original top-level `function_call_output` over any `compaction.retained` copy. Correlate within the owning task when task ids are available.
- Hydrate externalized output with the procedure above before reading the status or diff.
- Check for missing, duplicate, or orphan `call_id` pairs. Do not silently choose one duplicate; flag the session-integrity issue and report both lines.
- Read the nearby reasoning and messages before the call, and any follow-up reads, searches, build/test failures, re-edits, reverts, or git recovery commands after the call.

List only Edit outputs, with line, call id, hydration kind, and a short inline preview:

```bash
EDIT_IDS="$(
  jq -r '
    select(.type == "function_call" and ((.name // "") | ascii_downcase) == "edit")
    | .call_id
  ' "$SESSION"
)"

jq -r --arg ids "$EDIT_IDS" '
  ($ids | split("\n") | map(select(length > 0))) as $edit_ids
  | select(
      .type == "function_call_output"
      and (.call_id as $id | ($edit_ids | index($id)) != null)
    )
  | [
      input_line_number,
      .call_id,
      (if (.output // "") != "" then "inline"
       elif (.content_id // "") != "" then ("blob:" + .content_id)
       else "empty" end),
      ((.output // "") | gsub("\n"; " ") | .[0:500])
    ]
  | @tsv
' "$SESSION"
```

For deeper inspection, this window query shows nearby records. A `function_call_output` with an empty `output` needs the blob hydration above before its status can be assessed:

```bash
jq -r --argjson start 120 --argjson end 160 '
  select(input_line_number >= $start and input_line_number <= $end)
  | "LINE \(input_line_number) \(.type) "
    + (
      if .type == "function_call" then
        "\(.name) \(.call_id) \(.arguments)"
      elif .type == "function_call_output" then
        "\(.call_id) " + (
          if (.output // "") != "" then (.output | tostring | .[0:1200])
          elif (.content_id // "") != "" then ("blob:" + .content_id)
          else "empty" end
        )
      elif .type == "reasoning" then
        (
          [
            (if .content != null then "content:" + (.content | tostring | .[0:1200]) else empty end),
            (if .summary != null then "summary:" + (.summary | tostring | .[0:1200]) else empty end),
            (if .encrypted_content != null then "encrypted" else empty end)
          ]
          | join(" ")
          | if . == "" then "no content or summary" else . end
        )
      else
        ((.content // .result // "") | tostring | .[0:1200])
      end
    )
' "$SESSION"
```

Use a small `--argjson` range around the Edit call and the subsequent recovery work.

## What To Extract Per Edit Call

For each Edit call, capture:

  | Field            | Source                                                       | Why It Matters                                           |
  | ---------------- | ------------------------------------------------------------ | -------------------------------------------------------- |
  | `session_id`     | `session_meta.session_id`                                    | Joins evidence across reports                            |
  | `task_id`        | nearest `task_start` / `task_complete`                       | Groups edits by user request                             |
  | call line        | `input_line_number` of `function_call`                       | Evidence pointer                                         |
  | output line      | `input_line_number` of matching top-level output             | Evidence pointer                                         |
  | `call_id`        | `function_call.call_id`                                      | Correlates call and output                               |
  | path             | parsed `arguments.path`; raw arguments may need repair       | Identifies the target file                               |
  | edit count       | length of `arguments.edits`                                  | Detects large or risky edit batches; maximum is 20       |
  | no-op count      | count of edits with identical `old_text` and `new_text`      | Separates skipped no-ops from actual writes              |
  | old text length  | length of each `old_text`                                    | Proxy for specificity and brittleness                    |
  | new text length  | length of each `new_text`                                    | Proxy for rewrite size                                   |
  | output hydration | inline, blob, empty, or unavailable                          | Prevents treating externalized output as empty           |
  | output status    | hydrated output prefix / error text                          | Applied, no-op, failed, or indeterminate                 |
  | read diagnosis   | stale, truncated, footer, or out-of-range Read hint          | Explains a no-match without guessing                     |
  | follow-up work   | later records                                                | Reveals hidden underperformance                          |

## Success Signals

An Edit call worked well when:

- The hydrated output starts with `Applied N edits to: ...`, where `N` is the number of non-no-op edits that should have applied, and any skipped no-ops are explicitly listed rather than counted as applied.
- An all-no-op call returns `No changes made to: ...` without a diff. Record it as a no-op success, not as an applied edit or a tool failure.
- The diff in the output is small and matches the stated intent.
- There is no immediate corrective Edit for the same location.
- Later validation succeeds without errors caused by that edit.
- The agent does not need to restore the file, stash, reset, or manually repair a broad unintended change.
- The final diff remains focused and no unrelated files were changed because of the Edit.

## Failure Signals

Classify an Edit call as failed when the hydrated output indicates the tool did not apply the requested change. Direct signals include:

- Invalid JSON or strict-shape failure after Cake's conservative repair pass, including unknown fields or trailing data.
- Path validation failure, path not found or not a file, or a read failure.
- Oversized file rejection from `[limits].edit_max_file_bytes`.
- Binary or invalid UTF-8 rejection.
- No edits provided, or more than 20 edits in one call.
- `old_text` did not match exactly once (no match or ambiguous match).
- Overlapping edits.
- File write or snapshot-revalidation failure.

These are direct tool-call failures and should be recorded as `tool_call_error`.

`old_text == new_text` is **not** a failure. It is a skipped no-op; an all-no-op call returns a success result that says no changes were made. If the agent expected a change, record the call as `noop` (or `success` with a no-op flag) and assess the agent's arguments separately; never classify it as `tool_call_error` or as an applied edit. Likewise, a failed multi-edit preflight that says other edits "matched exactly once" did not apply any of them.

## Underperformance Signals

Classify an Edit call as underperforming when it succeeds technically but causes avoidable downstream work. Common signals:

- **Overbroad replacement**: the edit applies but changes more code than intended.
- **Underspecified match**: short `old_text` or low-context snippets force retry after ambiguous or wrong matching.
- **Large batch risk**: many independent edits in one call make failure diagnosis difficult.
- **Partial migration**: the edit updates definitions but misses fixtures, call sites, snapshots, docs, or imports.
- **Bad locality**: the edit targets a broad file region when a smaller replacement would have reduced risk.
- **Formatting fallout**: the edit leaves indentation or formatting broken and requires `cargo fmt` or manual repair.
- **Semantic fallout**: later compiler, clippy, or test failures trace directly to the edited region.
- **Recovery loop**: the next records show repeated reads/searches/re-edits of the same file because the first edit was not well targeted.
- **Reversion needed**: the agent uses `git checkout`, `git restore`, `git stash`, or equivalent recovery after the edit.
- **Wrong tool choice**: Edit is used for a generated/mechanical transformation that would have been safer as a structured script or purpose-built command.

Underperformance is usually `performance_issue`, `repeated_tool_call`, `tool_result_error`, or `missing_tool_or_capability`, depending on the root cause.

## Assessing The Agent Versus The Tool

Separate tool limitations from agent behavior:

- If the Edit tool returned a precise diagnostic and the agent adjusted quickly, the tool likely worked; the agent may have needed better context. The no-match diagnostic may include nearest context, stale-Read, truncation-marker, footer, or Read-coverage guidance.
- An absent prior `Read` is not itself a failed execution: Edit reads the file fresh. A stale-Read diagnostic appears only on a no-match when the tracked Read predates an earlier successful Edit in that run.
- If the Edit tool accepted a risky broad replacement and only downstream validation revealed damage, the tool may need stronger previews, warnings, dry-run behavior, or structured edit support.
- If the same pattern recurs across sessions, prefer a tool improvement over a prompt-only fix.
- If the agent repeatedly supplies tiny, ambiguous `old_text` despite the description's uniqueness guidance, that may indicate the description or surrounding context needs improvement, or an agent behavior issue.
- If agents avoid Edit and use Bash scripts for safe mechanical changes, that may signal Edit is too cumbersome for batch transformations.

## Evidence Patterns To Look For

Direct failure pattern:

1. `function_call` with `name == "Edit"` (case-insensitive) whose output is matched by `call_id`.
2. Hydrated top-level `function_call_output` contains a direct error.
3. Later reasoning mentions retrying, matching, escaping, line endings, whitespace, or uniqueness.

No-op pattern:

1. Edit call has identical `old_text` and `new_text` pairs, or all edits are no-ops.
2. Hydrated output says `No changes made to: ...` or lists skipped no-op edits, with no diff.
3. Later records show the agent intended a change but supplied identical text; treat this as a no-op success plus an agent/argument issue, not a failed edit.

Hidden underperformance pattern:

1. Hydrated `function_call_output` says edits were applied.
2. Later `cargo check --tests`, `cargo test`, `just check`, or another validation fails.
3. The error points to the edited file or removed/changed symbol.
4. The agent performs corrective edits, restores the file, or reruns broad searches.

Recovery-loop pattern:

1. Edit succeeds.
2. The next 5-20 records contain repeated `Read`, `Bash rg`, `Edit`, and validation calls against the same file.
3. The final diff shows the intended result, but the path there was slow or fragile.

Wrong-abstraction pattern:

1. The agent needs many similar literal edits.
2. Edit calls are large, repetitive, or near the maximum edit count.
3. The agent switches to Bash or Write to script the change.
4. The session shows less friction after using a script.

## Review Checklist

For each session:

1. Validate format and task boundaries.
2. Count Edit calls and total tool calls.
3. Extract every Edit call with path, edit count, no-op count, and hydrated matching output. Match only Edit outputs and prefer original top-level records.
4. Mark direct failures from hydrated output text, and identify no-op successes separately from applied edits.
5. Inspect the 10-30 records after each Edit for validation failures or corrective work.
6. Link downstream failures to the edited path only when evidence supports that link.
7. Classify each issue with one primary category and one concrete recommendation.
8. Record the smallest useful excerpt, not the full diff or full command output.

For each aggregated pattern:

1. Count affected sessions and Edit calls.
2. Keep at least three representative examples when available.
3. Identify whether the fix belongs in the Edit implementation, tool schema, tool description, agent prompt, or repo instructions.
4. Prefer implementation improvements when the same failure occurs across different agents or tasks.

## Output Format For Multi-Session Analysis

Use a table or JSONL artifact with one row per Edit finding:

  | Field            | Description                                                   |
  | ---------------- | ------------------------------------------------------------- |
  | `session_id`     | Session UUID                                                  |
  | `task_id`        | Task UUID                                                     |
  | `call_id`        | Edit call id                                                  |
  | `line`           | Function call line number                                     |
  | `path`           | Edited file                                                   |
  | `status`         | `success`, `noop`, `failed`, or `underperformed`              |
  | `category`       | Issue category                                                |
  | `symptom`        | Short failure/underperformance label, or `no-op success`     |
  | `evidence`       | Minimal excerpt, with hydrated output where needed            |
  | `impact`         | What it cost or broke                                         |
  | `recommendation` | Tool or prompt improvement                                    |

Example:

```json
{"session_id":"...","task_id":"...","call_id":"call_...","line":137,"path":"src/example.rs","status":"underperformed","category":"performance_issue","symptom":"large batch caused recovery loop","evidence":"Applied 8 edits, then validation failed in same file","impact":"Added 12 follow-up tool calls","recommendation":"Add Edit dry-run summaries and warnings for large unrelated edit batches"}
```

## Improvement Ideas To Test Against Real Sessions

Current Edit already provides unique-match candidate contexts, nearest-context hints, stale/truncated Read diagnostics, per-edit preflight summaries, atomic all-or-nothing semantics, and snapshot-revalidation diagnostics. Do not recommend those as if they were missing; use real sessions to test whether they are clear and actionable and to identify remaining gaps such as:

- Dry-run mode that reports match counts and diff previews without writing.
- Explicit whitespace, line-ending, or escaping mismatch diffs beyond the current nearest-context and Read hints.
- Optional context-aware edits by line range plus exact text.
- Structured post-edit diff metadata, not only a text diff.
- Warnings or summaries for risky broad edit batches that still pass preflight.
- Safer support for mechanical transformations where many similar struct fields or imports must be removed.
- Hints in tool output when the result likely requires formatting.

The purpose of this analysis is not to prove that Edit is bad. It is to identify the cases where a literal search-and-replace tool is too brittle, too opaque, or too slow for real agent workflows.
