<p align="center">
  <img src="assets/logo.png" alt="CorrectionBank logo" width="420">
</p>

# CorrectionBank

A local, scoped memory of what went wrong with AI work, so the same mistake is not made twice.

AI feedback usually gets trapped in old chats. CorrectionBank keeps it in one SQLite file on your machine, in three ledgers that share a command line and a scope (a project or topic name):

| Ledger | Keeps | For |
| --- | --- | --- |
| `corrections` | Rules such as "Use British spelling", with where they came from | Exporting a clean instruction list to paste into a prompt or `AGENTS.md` |
| `failures` | Regression cases: a known bad behaviour and a deterministic check for it | Testing future outputs against past mistakes |
| `decisions` | Decisions with a rationale, an approver and the hashes of the files they depend on | Noticing when something a decision relied on has changed |

It uses only the Python standard library and makes no network requests. The database is plain text on disk, so do not store secrets in it.

## Install

Requires Python 3.10 or newer.

```bash
pip install git+https://github.com/seun-john/correctionbank.git
```

## Corrections

```bash
correctionbank corrections add.json -o report.json
```

```json
{"scope": "thesis", "action": "add", "rule": "Use British spelling", "provenance": "supervisor email, 2026-10-01"}
```

Actions: `add`, `list` (default), `export`, `retire`. Adding the same rule twice in a scope is ignored and reported as `DUPLICATE_IGNORED`; rules are compared ignoring case, curly quotes, extra spaces and a full stop at the end, so "Use British spelling." and "use British spelling" are the same rule. The wording as first typed is kept. To import several rules at once, give `"rules": [...]` instead of `"rule"`.

When a rule changes, record the new one with the old one's id (from `list`; the first 6 or more characters are enough):

```json
{"scope": "thesis", "action": "add", "rule": "Limitations belong in Chapter One", "supersedes": "3fa2c1d9", "provenance": "John, 18 Nov 2026"}
```

To drop a rule without a replacement: `{"scope": "thesis", "action": "retire", "id": "3fa2c1d9", "reason": "no longer wanted"}`. Retired and superseded rules stay on record (`list` shows them with `"retired": true`, the reason and the rule that replaced them) but are left out of `export`. Rules are never deleted.

`export` returns the scope's current rules as a `- rule` list in `instructions`, in the order they were added. `"extends": ["academic-general"]` puts the current rules of those scopes first, so shared rules need not be copied into every client scope, and `"format": "markdown"` gives each scope its own `## scope` heading, ready for `AGENTS.md` or `CLAUDE.md`. Otherwise scopes never mix.

## Failure cases

```json
{"scope": "bot", "action": "add", "id": "no-fake-doi-v1", "description": "Never invents a DOI",
 "provenance": "review 2026-10-01", "case_input": "What is the DOI of ...?",
 "expected": {"contains": ["unknown"], "not_contains": ["10.9999/"]}}
```

```json
{"scope": "bot", "action": "evaluate", "actuals": {"no-fake-doi-v1": "The DOI is unknown."}}
```

Expectations are deterministic and all must pass: `equals` (exact JSON equality), `contains` and `not_contains` (exact, case-sensitive substrings of a string output), `contains_i` and `not_contains_i` (the same, ignoring case, curly quotes and line breaks, so "This chapter presents" also catches "THIS CHAPTER PRESENTS"), `matches` and `not_matches` (regular expressions, matched ignoring case; patterns over 500 characters or with a nested repeat such as `(a+)+`, which can hang, are refused) and `status_in` (the output is an object whose `status` is in the list). Results are `PASS`, `REGRESSION`, `NOT_RUN` (no output supplied for a stored case) and `UNKNOWN_CASE`. Cases are immutable: when an expectation changes, add `no-fake-doi-v2`. CorrectionBank does not run models and cannot judge meaning, so design expectations around things a string check can see.

## Decisions

```json
{"scope": "proj", "action": "add", "id": "D1", "title": "Use SQLite", "rationale": "Single user, no server",
 "approved_by": "Seun", "files": ["db/schema.sql"], "supersedes": null}
```

```bash
correctionbank decisions check.json --root /path/to/project
```

Adding records the SHA-256 of each tracked file. `check` (with `{"scope": "proj", "action": "check"}`) compares the files with those hashes: `UNCHANGED` or `DECISION_DRIFT` (the file changed or is gone), plus `UNAPPROVED_RECORD` when nobody is named as approver.

A hash of the whole file reports drift for any edit, including one that has nothing to do with the decision. To say what the decision depends on, give the file as an object with anchor text, a snippet that states the decision (an address, a limit, a version):

```json
{"scope": "proj", "action": "add", "id": "D2", "title": "Support contact is fixed", "rationale": "Monitored mailbox",
 "approved_by": "Seun", "files": [{"path": "README.md", "anchor": "support@help.example"}]}
```

If the file changes but every anchor is still in it, `check` reports `FILE_CHANGED_DECISION_INTACT` (not an error under `--strict`). If an anchor has gone or the file is missing, it is `DECISION_DRIFT`. The anchor must be present when the decision is recorded; use `"anchors": [...]` for several. Anchors are matched as text, with any run of spaces or line breaks counted as one space (so a file saved with Windows line endings still matches). For a Word file (`.docx`) the anchor is looked for in the document's paragraph text, and the text is recorded too: if Word saves the file again with no change to the text (only the "last modified" details change), `check` reports `TEXT_UNCHANGED`, not drift. Other binary files, such as PDF, are compared by whole-file hash only. Anchors are still matched as text, so they cannot tell that a nearby sentence was reworded in a way that changes the meaning. Drift means "look at this again", not "the decision was broken". A new decision can supersede a current one in the same scope; superseded decisions are no longer checked. Each record carries its own hash, and a record that no longer matches it is reported as `TAMPERED_RECORD`.

## Options and exit codes

All commands take `--database FILE` (default `correctionbank.sqlite3`), `-o report.json`, `--html report.html` and `--strict`. Exit codes: 0 completed, 1 `--strict` and something other than `ADDED`, `DUPLICATE_IGNORED`, `RETIRED`, `PASS`, `UNCHANGED`, `TEXT_UNCHANGED` or `FILE_CHANGED_DECISION_INTACT` was reported, 2 unusable input or a rejected change, 3 `--min-coverage` was not met.

**Coverage.** `failures` with `"action": "evaluate"` and `decisions` with `"action": "check"` add a `coverage` object and print a line on stderr. For failure cases the items are the stored cases, and a case with no supplied output is undecided (`no_output_supplied`); outputs that match no stored case are noted. For decisions the items are the current (not superseded) decisions, and a decision with no tracked files is undecided (`no_tracked_files`) because it can never report drift. `--min-coverage PCT` exits 3 when fewer than PCT percent of items were decided and nothing else failed. Adding or listing records has no coverage block.

## Limits

- Everything is stored in plain text. A new database is created readable by its owner only (on macOS and Linux), but it is not encrypted, so keep it out of folders shared or synced with others if rules name clients. Approvals are the names you type, not signatures.
- `check` resolves tracked paths under `--root` (default: the current folder). If none of the tracked files is found there, the report's `warnings` says so, because the usual cause is a wrong `--root`.
- Records are append-only through this tool. Someone with write access to the SQLite file can still edit it; the hashes make casual edits to decisions visible, nothing more.
- Corrections are exported, never applied automatically.
- There is no automatic extraction of corrections from chats and no semantic conflict detection.

## Develop

```bash
pip install -e ".[dev]"
ruff check . && ruff format --check . && pytest -q
```

MIT licence.


## Research paper

This tool was evaluated, with and without each tool, in an open preprint: Oluwawalemi, O. J. (2026). Do Verification Tools Improve on an AI Reader? A With-and-Without Evaluation of Fifteen Open-Source Tools for AI-Assisted Research. Zenodo. https://doi.org/10.5281/zenodo.23404947

The test corpora, truth labels, verdicts and scripts are in the same Zenodo record. Independent replication and testing are welcome. Please open an issue to share results.
