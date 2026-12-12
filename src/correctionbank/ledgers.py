"""Three small local ledgers in one SQLite file: corrections, failure cases and decisions.

All three are scoped (a scope is a project or topic name), append-only through this API, and
store plain text. The hashes stored with decisions make accidental edits visible; they do
not stop someone who can rewrite the database from rewriting both a record and its hash.
"""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from .core import (
    InputError,
    canonical,
    coverage,
    database,
    digest,
    file_digest,
    finding,
    inside,
    now,
    report,
    require,
)


def _scope(data: dict[str, Any]) -> str:
    scope = require(data, "scope", str)
    if not scope.strip():
        raise InputError("Scope must not be empty")
    return scope


def _action(data: dict[str, Any], allowed: tuple[str, ...]) -> str:
    action = data.get("action", "list")
    if action not in allowed:
        raise InputError(f"action must be one of: {', '.join(allowed)}")
    return str(action)


# -- corrections ---------------------------------------------------------------------------

QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'})


def normalise_rule(rule: str) -> str:
    """The form two rules are compared in: case-folded, straight quotes, single spaces, and
    no full stop or other punctuation at the end. The wording as typed is what is stored."""
    text = " ".join(rule.translate(QUOTES).casefold().split())
    return text.rstrip(" .!;:,")


def _rule_tables(db: Any) -> None:
    db.execute(
        "CREATE TABLE IF NOT EXISTS rules (id TEXT PRIMARY KEY, scope TEXT NOT NULL, "
        "rule TEXT NOT NULL, provenance TEXT NOT NULL, created TEXT NOT NULL)"
    )
    # Retirements are appended, never edited, so the rule itself stays on record.
    db.execute(
        "CREATE TABLE IF NOT EXISTS retirements (rule_id TEXT PRIMARY KEY, scope TEXT NOT NULL, "
        "reason TEXT, superseded_by TEXT, created TEXT NOT NULL)"
    )


def _find_rule(db: Any, scope: str, ref: Any, field: str) -> str:
    """The full id of the rule in `scope` that `ref` names (a full id or a prefix of 6+)."""
    if not isinstance(ref, str) or len(ref.strip()) < 6:
        raise InputError(f"'{field}' must be a rule id (at least its first 6 characters)")
    ref = ref.strip().lower()
    hits = [
        r[0]
        for r in db.execute("SELECT id FROM rules WHERE scope = ?", (scope,))
        if r[0].startswith(ref)
    ]
    if len(hits) != 1:
        raise InputError(
            f"'{field}': no rule with id {ref!r} in scope '{scope}'"
            if not hits
            else f"'{field}': {ref!r} matches several rules; give more of the id"
        )
    return hits[0]


def _retire(db: Any, scope: str, ident: str, reason: Any, by: str | None) -> None:
    if db.execute("SELECT 1 FROM retirements WHERE rule_id = ?", (ident,)).fetchone():
        raise InputError(f"Rule {ident[:12]} is already retired or superseded")
    db.execute(
        "INSERT INTO retirements VALUES (?, ?, ?, ?, ?)",
        (ident, scope, reason if isinstance(reason, str) else None, by, now()),
    )


def _scope_rules(db: Any, scope: str) -> list[dict[str, Any]]:
    rows = db.execute(
        "SELECT r.id, r.scope, r.rule, r.provenance, r.created, t.rule_id, t.reason, "
        "t.superseded_by FROM rules r LEFT JOIN retirements t ON t.rule_id = r.id "
        "WHERE r.scope = ? ORDER BY r.rowid",
        (scope,),
    ).fetchall()
    return [
        {
            "id": r[0],
            "scope": r[1],
            "rule": r[2],
            "provenance": r[3],
            "created": r[4],
            "retired": r[5] is not None,
            "retired_reason": r[6],
            "superseded_by": r[7],
        }
        for r in rows
    ]


def _instructions(sections: list[tuple[str, list[dict[str, Any]]]], fmt: str) -> str:
    if fmt == "markdown":
        return "\n\n".join(
            f"## {name}\n\n" + "\n".join(f"- {r['rule']}" for r in rules)
            for name, rules in sections
            if rules
        )
    return "\n".join(f"- {r['rule']}" for _, rules in sections for r in rules)


def corrections(data: dict[str, Any], db_path: str | Path) -> dict[str, Any]:
    """Add, list, export or retire scoped correction rules.

    `add` takes `rule` (or `rules`, a list, to import several) and may name the rule it
    replaces in `supersedes`. `retire` takes the rule's `id` and an optional `reason`.
    `export` leaves out retired and superseded rules, in the order they were added; with
    `extends` (a list of scopes) the parents' current rules come first, and
    `"format": "markdown"` puts each scope under its own heading.
    """
    scope = _scope(data)
    action = _action(data, ("add", "list", "export", "retire"))
    fmt = data.get("format", "list")
    if fmt not in ("list", "markdown"):
        raise InputError("format must be one of: list, markdown")
    parents = data.get("extends", [])
    if not isinstance(parents, list) or not all(isinstance(x, str) and x.strip() for x in parents):
        raise InputError("'extends' must be an array of scope names")
    findings = []
    with database(db_path) as db:
        _rule_tables(db)
        if action == "add":
            provenance = require(data, "provenance", str)
            if "rules" in data and "rule" in data:
                raise InputError("Use either 'rule' or 'rules', not both")
            if "rules" in data:
                texts = require(data, "rules", list)
                if not texts or not all(isinstance(t, str) for t in texts):
                    raise InputError("'rules' must be a non-empty array of strings")
                if "supersedes" in data:
                    raise InputError("'supersedes' needs a single 'rule'")
            else:
                texts = [require(data, "rule", str)]
            if any(not t.strip() for t in texts) or not provenance.strip():
                raise InputError("Rule and provenance must not be empty")
            old = (
                _find_rule(db, scope, data["supersedes"], "supersedes")
                if "supersedes" in data
                else None
            )
            seen = {normalise_rule(r["rule"]): r for r in _scope_rules(db, scope)}
            for text in texts:
                key = normalise_rule(text)
                if key in seen:
                    match = seen[key]
                    findings.append(
                        finding(
                            "DUPLICATE_IGNORED",
                            "The same rule already exists in this scope"
                            + (" (it is retired)." if match.get("retired") else "."),
                            rule=match["id"],
                        )
                    )
                    continue
                ident = digest({"scope": scope, "rule": key})
                db.execute(
                    "INSERT INTO rules VALUES (?, ?, ?, ?, ?)",
                    (ident, scope, text.strip(), provenance, now()),
                )
                seen[key] = {"id": ident, "rule": text.strip()}
                if old:
                    _retire(db, scope, old, data.get("reason"), ident)
                findings.append(
                    finding("ADDED", "Correction stored.", rule=ident, supersedes=old)
                    if old
                    else finding("ADDED", "Correction stored.", rule=ident)
                )
        if action == "retire":
            ident = _find_rule(db, scope, data.get("id"), "id")
            reason = data.get("reason")
            if reason is not None and not isinstance(reason, str):
                raise InputError("'reason' must be a string")
            _retire(db, scope, ident, reason, None)
            findings.append(
                finding(
                    "RETIRED", "Rule retired; it stays on record but is not exported.", rule=ident
                )
            )
        rules = _scope_rules(db, scope)
        sections = [
            (name, [r for r in _scope_rules(db, name) if not r["retired"]])
            for name in parents
            if name != scope
        ]
    sections.append((scope, [r for r in rules if not r["retired"]]))
    return report(
        "CorrectionBank",
        findings,
        rules=rules,
        instructions=_instructions(sections, fmt) if action == "export" else None,
        scope=f"scope '{scope}' only; rules are exported, never applied automatically",
    )


# -- failure cases -------------------------------------------------------------------------

SUPPORTED = {
    "equals",
    "contains",
    "not_contains",
    "contains_i",
    "not_contains_i",
    "matches",
    "not_matches",
    "status_in",
}
MAX_PATTERN = 500
# A group that is repeated and itself contains a repeat, e.g. (a+)+ or (\w*)*: the shape
# behind catastrophic backtracking. Python's re has no timeout, so such patterns are refused.
NESTED_REPEAT = re.compile(r"\((?:[^()\\]|\\.)*[+*}](?:[^()\\]|\\.)*\)\s*(?:[+*]|\{\d*,)")


def loose(text: str) -> str:
    """Case-folded, straight quotes, and every run of whitespace as one space."""
    return " ".join(text.translate(QUOTES).casefold().split())


def _pattern(term: str) -> re.Pattern[str]:
    if len(term) > MAX_PATTERN:
        raise InputError(f"Regular expression longer than {MAX_PATTERN} characters")
    if NESTED_REPEAT.search(term):
        raise InputError(f"Regular expression has a nested repeat and could hang: {term!r}")
    try:
        return re.compile(term, re.IGNORECASE)
    except re.error as exc:
        raise InputError(f"Invalid regular expression {term!r}: {exc}") from None


def evaluate_expectation(expected: dict[str, Any], actual: Any) -> list[tuple[str, bool]]:
    """Deterministic checks of `actual` against `expected`. Every check must pass.

    `contains`/`not_contains` are exact substrings. The `_i` forms ignore case, curly quotes
    and line breaks. `matches`/`not_matches` are regular expressions, matched ignoring case.
    """
    if not isinstance(expected, dict) or not expected or set(expected) - SUPPORTED:
        raise InputError("expected needs one or more of: " + ", ".join(sorted(SUPPORTED)))
    checks: list[tuple[str, bool]] = []
    if "equals" in expected:
        checks.append(("equals", canonical(actual) == canonical(expected["equals"])))
    for key in (
        "contains",
        "not_contains",
        "contains_i",
        "not_contains_i",
        "matches",
        "not_matches",
    ):
        if key in expected:
            terms = expected[key]
            if not isinstance(terms, list) or not all(isinstance(t, str) for t in terms):
                raise InputError(f"{key} must be an array of strings")
            wanted = not key.startswith("not_")
            patterns = [_pattern(t) for t in terms] if key.endswith("matches") else []
            if not isinstance(actual, str):
                checks.append((key, False))
                continue
            for i, term in enumerate(terms):
                if patterns:
                    present = patterns[i].search(actual) is not None
                elif key.endswith("_i"):
                    present = loose(term) in loose(actual)
                else:
                    present = term in actual
                checks.append((f"{key}: {term}", present if wanted else not present))
    if "status_in" in expected:
        statuses = expected["status_in"]
        if not isinstance(statuses, list) or not all(isinstance(s, str) for s in statuses):
            raise InputError("status_in must be an array of strings")
        checks.append(("status_in", isinstance(actual, dict) and actual.get("status") in statuses))
    return checks


def failures(data: dict[str, Any], db_path: str | Path) -> dict[str, Any]:
    scope = _scope(data)
    action = _action(data, ("add", "list", "evaluate"))
    actuals = data.get("actuals", {})
    if not isinstance(actuals, dict):
        raise InputError("'actuals' must be an object keyed by case id")
    case = None
    if action == "add":
        ident = require(data, "id", str)
        if not ident.strip():
            raise InputError("Case id must not be empty")
        expected = require(data, "expected", dict)
        evaluate_expectation(expected, None)  # validates the contract before anything is stored
        case = {
            "id": ident,
            "scope": scope,
            "description": require(data, "description", str),
            "input": data.get("case_input"),
            "expected": expected,
            "observed_failure": data.get("observed_failure"),
            "provenance": require(data, "provenance", str),
            "created_at": now(),
        }
    with database(db_path) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS failure_cases (scope TEXT, id TEXT, body TEXT NOT NULL, "
            "PRIMARY KEY (scope, id))"
        )
        if case:
            exists = db.execute(
                "SELECT 1 FROM failure_cases WHERE scope=? AND id=?", (scope, case["id"])
            ).fetchone()
            if exists:
                raise InputError("Case id already exists; create a new versioned id instead")
            db.execute(
                "INSERT INTO failure_cases VALUES (?,?,?)", (scope, case["id"], canonical(case))
            )
        cases = [
            json.loads(r[0])
            for r in db.execute(
                "SELECT body FROM failure_cases WHERE scope=? ORDER BY rowid", (scope,)
            )
        ]
    out: list[dict[str, Any]] = []
    if action == "add":
        out.append(finding("ADDED", "Regression case stored.", case=case["id"] if case else None))
    if action == "evaluate":
        known = {c["id"] for c in cases}
        for ident in sorted(set(actuals) - known):
            out.append(
                finding("UNKNOWN_CASE", "No stored case with this id in this scope.", case=ident)
            )
        for stored in cases:
            if stored["id"] not in actuals:
                out.append(
                    finding("NOT_RUN", "No output supplied for this case.", case=stored["id"])
                )
                continue
            checks = evaluate_expectation(stored["expected"], actuals[stored["id"]])
            ok = all(passed for _, passed in checks)
            out.append(
                finding(
                    "PASS" if ok else "REGRESSION",
                    "Compared the supplied output with the stored expectations.",
                    case=stored["id"],
                    checks=[{"check": label, "passed": passed} for label, passed in checks],
                )
            )
        if not cases:
            out.append(finding("NO_CASES", "No regression cases are stored for this scope."))
    block: dict[str, Any] = {}
    if action == "evaluate":
        not_run = sum(1 for f in out if f["status"] == "NOT_RUN")
        unknown = sum(1 for f in out if f["status"] == "UNKNOWN_CASE")
        block = {
            "coverage": coverage(
                "cases",
                len(cases),
                len(cases) - not_run,
                {"no_output_supplied": not_run},
                notes=(
                    [f"{unknown} supplied output(s) matched no stored case and were not compared"]
                    if unknown
                    else []
                ),
            )
        }
    return report(
        "CorrectionBank Failures",
        out,
        **block,
        cases=cases,
        scope="stores cases and compares outputs you supply; models are never run and meaning is not graded",
    )


# -- decisions -----------------------------------------------------------------------------


def _tracked_entry(entry: Any) -> tuple[str, list[str]]:
    """A tracked file is a path, or {"path": ..., "anchor": "text"} / {"anchors": [...]}.

    An anchor is a snippet that states the decision (an address, a limit, a version). If the
    file changes but every anchor is still in it, the change is reported as
    FILE_CHANGED_DECISION_INTACT instead of DECISION_DRIFT.
    """
    if isinstance(entry, str):
        return entry, []
    if not isinstance(entry, dict):
        raise InputError("Each tracked file must be a path or an object with a 'path'")
    relative = require(entry, "path", str)
    if "anchor" in entry and "anchors" in entry:
        raise InputError("Use either 'anchor' or 'anchors', not both")
    raw = entry.get("anchors", [entry["anchor"]] if "anchor" in entry else [])
    if not isinstance(raw, list) or not all(isinstance(a, str) and a for a in raw):
        raise InputError("Anchors must be non-empty strings")
    return relative, raw


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
DOCX_LIMIT = 50 * 1024 * 1024  # bytes of document.xml; a thesis is a few MB at most


def _docx_text(path: Path) -> str:
    """The paragraph text of a Word document, one paragraph per line (standard library only)."""
    try:
        with zipfile.ZipFile(path) as archive:
            try:
                info = archive.getinfo("word/document.xml")
            except KeyError:
                raise InputError(f"{path.name}: not a Word document") from None
            if info.file_size > DOCX_LIMIT:
                raise InputError(f"{path.name}: document.xml is too large to read")
            raw = archive.read(info)
    except zipfile.BadZipFile:
        raise InputError(f"{path.name}: not a readable .docx file") from None
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise InputError(f"{path.name}: document.xml declares a DTD; refusing to read it")
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError as exc:
        raise InputError(f"{path.name}: unreadable document.xml ({exc})") from None
    lines = []
    for para in root.iter(f"{W}p"):
        parts = []
        for node in para.iter():
            if node.tag == f"{W}t":
                parts.append(node.text or "")
            elif node.tag in (f"{W}tab", f"{W}br"):
                parts.append(" ")
        lines.append("".join(parts))
    return "\n".join(lines)


def _read_text(path: Path) -> str:
    """The text of a tracked file: paragraph text for .docx, the file itself otherwise."""
    if path.suffix.lower() == ".docx":
        return _docx_text(path)
    return path.read_text(encoding="utf-8", errors="replace")


def _flat(text: str) -> str:
    """Whitespace runs (spaces, line breaks of any kind, paragraph ends) as one space."""
    return " ".join(text.split())


def _text_digest(path: Path) -> str:
    return hashlib.sha256(_flat(_read_text(path)).encode("utf-8")).hexdigest()


def _anchors_hold(path: Path, anchors: list[str]) -> bool:
    try:
        text = _flat(_read_text(path))
    except InputError:
        return False
    return all(_flat(a) in text for a in anchors)


def decisions(data: dict[str, Any], db_path: str | Path, root: str | Path) -> dict[str, Any]:
    scope = _scope(data)
    action = _action(data, ("add", "list", "check"))
    new: dict[str, Any] | None = None
    if action == "add":
        ident = require(data, "id", str)
        if not ident.strip():
            raise InputError("Decision id must not be empty")
        tracked = []
        for entry in data.get("files", []):
            relative, anchors = _tracked_entry(entry)
            path = inside(root, relative)
            if path == Path(db_path).resolve():
                raise InputError("Do not track the decision database itself")
            if not path.is_file():
                raise InputError(f"Tracked file does not exist: {relative}")
            record: dict[str, Any] = {"path": relative, "sha256": file_digest(path)}
            if path.suffix.lower() == ".docx":
                # Word rewrites metadata on every save; the text tells a re-save from an edit.
                record["text_sha256"] = _text_digest(path)
            if anchors:
                text = _flat(_read_text(path))
                missing = [a for a in anchors if _flat(a) not in text]
                if missing:
                    raise InputError(f"Anchor text not found in {relative}: {missing[0]!r}")
                record["anchors"] = anchors
            tracked.append(record)
        new = {
            "id": ident,
            "scope": scope,
            "title": require(data, "title", str),
            "rationale": require(data, "rationale", str),
            "evidence": data.get("evidence", []),
            "approved_by": data.get("approved_by"),
            "supersedes": data.get("supersedes"),
            "files": tracked,
            "created_at": now(),
        }
    with database(db_path) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS decisions (scope TEXT, id TEXT, body TEXT NOT NULL, "
            "hash TEXT NOT NULL, PRIMARY KEY (scope, id))"
        )
        if new:
            old = new["supersedes"]
            if old:
                if not db.execute(
                    "SELECT 1 FROM decisions WHERE scope=? AND id=?", (scope, old)
                ).fetchone():
                    raise InputError("The decision you supersede does not exist in this scope")
                for (body,) in db.execute("SELECT body FROM decisions WHERE scope=?", (scope,)):
                    if json.loads(body).get("supersedes") == old:
                        raise InputError(
                            "That decision is already superseded; supersede its successor"
                        )
            if db.execute(
                "SELECT 1 FROM decisions WHERE scope=? AND id=?", (scope, new["id"])
            ).fetchone():
                raise InputError("Decision id already exists; append a new decision instead")
            db.execute(
                "INSERT INTO decisions VALUES (?,?,?,?)",
                (scope, new["id"], canonical(new), digest(new)),
            )
        rows = db.execute(
            "SELECT body, hash FROM decisions WHERE scope=? ORDER BY rowid", (scope,)
        ).fetchall()
    records: list[dict[str, Any]] = []
    out: list[dict[str, Any]] = []
    for body, stored_hash in rows:
        record = json.loads(body)
        if digest(record) != stored_hash:
            out.append(
                finding(
                    "TAMPERED_RECORD",
                    "A stored decision does not match its stored hash.",
                    decision=record.get("id"),
                )
            )
        records.append(record)
    superseded = {d["supersedes"] for d in records if d.get("supersedes")}
    if action == "add":
        out.append(finding("ADDED", "Decision recorded.", decision=new["id"] if new else None))
    tracked_total = missing_total = 0
    if action == "check":
        for record in records:
            if record["id"] in superseded:
                continue
            if not record.get("approved_by"):
                out.append(
                    finding("UNAPPROVED_RECORD", "No approver is recorded.", decision=record["id"])
                )
            for entry in record["files"]:
                path = inside(root, entry["path"])
                actual = file_digest(path) if path.is_file() else None
                tracked_total += 1
                missing_total += actual is None
                same = actual == entry["sha256"]
                anchors = entry.get("anchors") or []
                resaved = False
                if not same and actual is not None and entry.get("text_sha256"):
                    try:
                        resaved = _text_digest(path) == entry["text_sha256"]
                    except InputError:
                        resaved = False
                intact = (
                    not same
                    and actual is not None
                    and bool(anchors)
                    and _anchors_hold(path, anchors)
                )
                if same:
                    status, message = "UNCHANGED", "File is as it was when the decision was made."
                elif resaved:
                    status, message = (
                        "TEXT_UNCHANGED",
                        "The Word file was saved again, but its text is unchanged.",
                    )
                elif intact:
                    status, message = (
                        "FILE_CHANGED_DECISION_INTACT",
                        "The file changed, but every anchor text recorded for this decision is "
                        "still present. Look at the file only if the change could matter.",
                    )
                else:
                    status, message = (
                        "DECISION_DRIFT",
                        "File differs from, or is missing since, the decision. Review it."
                        if not anchors
                        else "File differs from, or is missing since, the decision, and an "
                        "anchor text recorded for it is gone. Review it.",
                    )
                evidence: dict[str, Any] = {
                    "decision": record["id"],
                    "path": entry["path"],
                    "expected": entry["sha256"],
                    "actual": actual,
                }
                if anchors:
                    evidence["anchors"] = anchors
                out.append(finding(status, message, **evidence))
    block: dict[str, Any] = {}
    if action == "check":
        current = [r for r in records if r["id"] not in superseded]
        unwatched = sum(1 for r in current if not r["files"])
        block = {
            "coverage": coverage(
                "decisions",
                len(current),
                len(current) - unwatched,
                {"no_tracked_files": unwatched},
                notes=[
                    "a decision is watched through the files recorded with it; one without any "
                    "can never report drift"
                ]
                if unwatched
                else [],
            )
        }
    if tracked_total and missing_total == tracked_total:
        block["warnings"] = [
            f"None of the {tracked_total} tracked files exists under --root {Path(root).resolve()}."
            " If they were not all deleted, run the check with --root set to the project folder."
        ]
    return report(
        "CorrectionBank Decisions",
        out,
        **block,
        decisions=[{**d, "superseded": d["id"] in superseded} for d in records],
        scope="append-only through this tool; approvals are what you typed, not signatures",
    )
