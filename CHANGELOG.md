# Changelog

## Unreleased

- `corrections`: a rule can be retired (`"action": "retire"`) or replaced (`"supersedes": "<rule id>"` on `add`). Retired and superseded rules stay on record but are left out of `export`, so old and new versions of a rule are no longer exported together.
- `corrections export` keeps the order rules were added (it was hash order for rules added in the same second), can include parent scopes (`"extends"`) and can produce Markdown with a heading per scope (`"format": "markdown"`). `add` takes `"rules": [...]` to import several at once.
- Duplicate rules are detected ignoring case, curly quotes, extra spaces and a trailing full stop.
- `failures`: new `contains_i`/`not_contains_i` (ignore case, quotes and line breaks) and `matches`/`not_matches` (regular expressions, ignoring case; unsafe patterns are refused). The `export` action, which only repeated `list`, is gone.
- `decisions`: anchors are found in Word (`.docx`) files, a Word file saved again with unchanged text is `TEXT_UNCHANGED` rather than `DECISION_DRIFT`, anchors match across Windows line endings, and a check where no tracked file exists under `--root` says so in `warnings`.
- Security: a new database file is created readable by its owner only; a Word file that declares a DTD or has an oversized document part is refused; deeply nested JSON is an input error, not a crash.
- `failures` evaluate and `decisions` check reports have a `coverage` block (cases run or not run; decisions that can or cannot be watched), a one-line summary on stderr and in the HTML report.
- `--min-coverage PCT`: exit 3 when fewer than PCT percent of items were decided and nothing else failed.
- `decisions`: a tracked file can carry anchor text, `{"path": "README.md", "anchor": "support@help.example"}` (or `"anchors": [...]`). When the file changes but every anchor is still present, `check` reports `FILE_CHANGED_DECISION_INTACT` instead of `DECISION_DRIFT`. If an anchor is gone, or the file is missing, it is still `DECISION_DRIFT`. The anchor must exist in the file when the decision is recorded. `--strict` does not fail on `FILE_CHANGED_DECISION_INTACT`.
- Tracked files given as plain paths behave exactly as before, and their stored records are unchanged.

## 0.1.0

First release.

- `corrections`: scoped, deduplicated rules with provenance, exportable as instructions.
- `failures`: immutable regression cases with deterministic expectations; evaluate supplied outputs against them.
- `decisions`: append-only decision records that capture file hashes, with drift checks and supersession.
