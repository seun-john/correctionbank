"""Tests for the December 2026 review of CorrectionBank."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from correctionbank.cli import main
from correctionbank.core import InputError
from correctionbank.ledgers import corrections, decisions, failures


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    return tmp_path / "bank.sqlite3"


def statuses(result: dict[str, Any]) -> list[str]:
    return [f["status"] for f in result["findings"]]


def add(db: Path, rule: str, scope: str = "lcu-thesis", **extra: Any) -> dict[str, Any]:
    return corrections(
        {"scope": scope, "action": "add", "rule": rule, "provenance": "John", **extra}, db
    )


def export(db: Path, scope: str = "lcu-thesis", **extra: Any) -> dict[str, Any]:
    return corrections({"scope": scope, "action": "export", **extra}, db)


OLD = "Limitations belong in Chapter 5, not Chapter 4"
NEW = "Limitations belong in Chapter One"


# Bug 1: rules could not be retired or superseded.
def test_superseded_rule_is_left_out_of_export(db: Path) -> None:
    old_id = add(db, OLD)["rules"][0]["id"]
    result = add(db, NEW, supersedes=old_id)
    assert statuses(result) == ["ADDED"]
    assert export(db)["instructions"] == f"- {NEW}"
    listed = {r["rule"]: r for r in corrections({"scope": "lcu-thesis"}, db)["rules"]}
    assert listed[OLD]["retired"] is True and listed[OLD]["superseded_by"] == listed[NEW]["id"]
    assert listed[NEW]["retired"] is False


def test_supersede_by_short_id_prefix(db: Path) -> None:
    old_id = add(db, OLD)["rules"][0]["id"]
    add(db, NEW, supersedes=old_id[:8])
    assert export(db)["instructions"] == f"- {NEW}"


def test_retire_keeps_the_record_but_drops_it_from_export(db: Path) -> None:
    old_id = add(db, OLD)["rules"][0]["id"]
    add(db, "Use British spelling")
    result = corrections(
        {"scope": "lcu-thesis", "action": "retire", "id": old_id, "reason": "changed my mind"}, db
    )
    assert statuses(result) == ["RETIRED"]
    assert export(db)["instructions"] == "- Use British spelling"
    assert len(corrections({"scope": "lcu-thesis"}, db)["rules"]) == 2


@pytest.mark.parametrize("bad", ["nope", ""])
def test_retire_or_supersede_an_unknown_rule_is_an_error(db: Path, bad: str) -> None:
    add(db, OLD)
    with pytest.raises(InputError):
        corrections({"scope": "lcu-thesis", "action": "retire", "id": bad}, db)
    with pytest.raises(InputError):
        add(db, NEW, supersedes=bad)
    assert len(corrections({"scope": "lcu-thesis"}, db)["rules"]) == 1  # nothing stored


def test_cannot_retire_a_rule_from_another_scope(db: Path) -> None:
    other = add(db, OLD, scope="jabu")["rules"][0]["id"]
    with pytest.raises(InputError):
        corrections({"scope": "lcu-thesis", "action": "retire", "id": other}, db)


def test_retiring_twice_is_an_error(db: Path) -> None:
    old_id = add(db, OLD)["rules"][0]["id"]
    corrections({"scope": "lcu-thesis", "action": "retire", "id": old_id}, db)
    with pytest.raises(InputError, match="already retired"):
        corrections({"scope": "lcu-thesis", "action": "retire", "id": old_id}, db)


# Bug 2: export order was hash order for rules added in the same second.
def test_export_keeps_insertion_order_within_one_second(db: Path) -> None:
    rules = [f"Rule number {i}" for i in range(12)]
    for rule in rules:
        add(db, rule)
    assert export(db)["instructions"] == "\n".join(f"- {r}" for r in rules)


# Bug 3: duplicate detection was exact text only.
@pytest.mark.parametrize(
    "variant", ["use British spelling", "Use  British spelling.", "USE BRITISH SPELLING!"]
)
def test_duplicates_differing_in_case_spacing_or_full_stop_are_ignored(
    db: Path, variant: str
) -> None:
    add(db, "Use British spelling.")
    assert statuses(add(db, variant)) == ["DUPLICATE_IGNORED"]
    assert export(db)["instructions"] == "- Use British spelling."


def test_import_several_rules_at_once(db: Path) -> None:
    result = corrections(
        {
            "scope": "lcu-thesis",
            "action": "add",
            "rules": ["No colons in prose", "Use % not per cent", "no colons in prose."],
            "provenance": "preferences file",
        },
        db,
    )
    assert statuses(result) == ["ADDED", "ADDED", "DUPLICATE_IGNORED"]
    assert export(db)["instructions"] == "- No colons in prose\n- Use % not per cent"


def test_export_with_parent_scopes_as_markdown(db: Path) -> None:
    add(db, "Use British spelling", scope="academic-general")
    add(db, "Endnotes before the full stop")
    result = export(db, extends=["academic-general"], format="markdown")
    assert result["instructions"] == (
        "## academic-general\n\n- Use British spelling\n\n"
        "## lcu-thesis\n\n- Endnotes before the full stop"
    )


# Bug 4: regression checks were case-sensitive.
META = "THIS CHAPTER PRESENTS the results. The Literature Search identified 40 studies."


def add_case(db: Path, expected: dict[str, Any], ident: str = "no-meta-v1") -> None:
    failures(
        {
            "scope": "lcu-thesis",
            "action": "add",
            "id": ident,
            "description": "no meta writing",
            "expected": expected,
            "provenance": "John",
        },
        db,
    )


def evaluate(db: Path, actual: Any, ident: str = "no-meta-v1") -> dict[str, Any]:
    return failures({"scope": "lcu-thesis", "action": "evaluate", "actuals": {ident: actual}}, db)


def test_not_contains_i_catches_other_capitals(db: Path) -> None:
    add_case(db, {"not_contains_i": ["This chapter presents", "the literature search"]})
    assert statuses(evaluate(db, META)) == ["REGRESSION"]
    assert statuses(evaluate(db, "Findings from Table 4.1 showed that...")) == ["PASS"]


def test_contains_i_normalises_quotes_and_spaces(db: Path) -> None:
    add_case(db, {"contains_i": ["the 'final'  version"]})
    assert statuses(evaluate(db, "The ‘final’\nversion was used.")) == ["PASS"]


def test_contains_stays_exact_for_old_cases(db: Path) -> None:
    add_case(db, {"not_contains": ["This chapter presents"]})
    assert statuses(evaluate(db, META)) == ["PASS"]


def test_matches_and_not_matches_use_case_insensitive_regex(db: Path) -> None:
    add_case(db, {"not_matches": [r"this (chapter|section) (presents|describes)"]})
    assert statuses(evaluate(db, "This Section Describes the sample.")) == ["REGRESSION"]
    add_case(db, {"matches": [r"\bp\s*=\s*0\.0\d{3}"]}, ident="p-format-v1")
    result = failures(
        {
            "scope": "lcu-thesis",
            "action": "evaluate",
            "actuals": {"no-meta-v1": "Findings showed", "p-format-v1": "(p = 0.0012)"},
        },
        db,
    )
    assert statuses(result) == ["PASS", "PASS"]


@pytest.mark.parametrize("pattern", ["(", "(a+)+$", "(\\w*)*x", "x" * 501])
def test_unsafe_or_invalid_regex_is_rejected_before_storing(db: Path, pattern: str) -> None:
    with pytest.raises(InputError):
        add_case(db, {"matches": [pattern]})
    assert failures({"scope": "lcu-thesis"}, db)["cases"] == []


# Real use: failures listed an `export` action that did nothing beyond `list`.
def test_failures_export_is_no_longer_an_action(db: Path) -> None:
    with pytest.raises(InputError, match="add, list, evaluate"):
        failures({"scope": "lcu-thesis", "action": "export"}, db)


# Bugs 5 and 6: Word documents.
def write_docx(path: Path, paragraphs: list[str], creator: str = "John") -> None:
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", f"<w:document {ns}><w:body>{body}</w:body></w:document>")
        z.writestr("docProps/core.xml", f"<cp><creator>{creator}</creator></cp>")


def decide(db: Path, root: Path, files: list[Any], ident: str = "D2") -> dict[str, Any]:
    return decisions(
        {
            "scope": "proj",
            "action": "add",
            "id": ident,
            "title": "Sample size",
            "rationale": "Cochran",
            "approved_by": "John",
            "files": files,
        },
        db,
        root,
    )


def check(db: Path, root: Path) -> dict[str, Any]:
    return decisions({"scope": "proj", "action": "check"}, db, root)


CH3 = ["3.5 Sample Size", "The sample size was 384 respondents, from Cochran's formula."]


def test_anchor_is_found_in_a_docx(db: Path, tmp_path: Path) -> None:
    write_docx(tmp_path / "Chapter3.docx", CH3)
    decide(db, tmp_path, [{"path": "Chapter3.docx", "anchor": "384 respondents"}])
    write_docx(tmp_path / "Chapter3.docx", [*CH3, "3.6 Sampling Technique"])
    assert statuses(check(db, tmp_path)) == ["FILE_CHANGED_DECISION_INTACT"]
    write_docx(tmp_path / "Chapter3.docx", ["The sample size was 400 respondents."])
    assert statuses(check(db, tmp_path)) == ["DECISION_DRIFT"]


def test_resaving_a_docx_without_text_change_is_not_drift(db: Path, tmp_path: Path) -> None:
    write_docx(tmp_path / "Chapter3.docx", CH3)
    decide(db, tmp_path, ["Chapter3.docx"])
    write_docx(tmp_path / "Chapter3.docx", CH3, creator="Someone else")
    result = check(db, tmp_path)
    assert statuses(result) == ["TEXT_UNCHANGED"]
    write_docx(tmp_path / "Chapter3.docx", [*CH3, "A new paragraph"])
    assert statuses(check(db, tmp_path)) == ["DECISION_DRIFT"]


def test_resaved_docx_passes_strict(db: Path, tmp_path: Path) -> None:
    write_docx(tmp_path / "Chapter3.docx", CH3)
    decide(db, tmp_path, ["Chapter3.docx"])
    write_docx(tmp_path / "Chapter3.docx", CH3, creator="Someone else")
    src = tmp_path / "check.json"
    src.write_text(json.dumps({"scope": "proj", "action": "check"}), encoding="utf-8")
    args = ["decisions", str(src), "-d", str(db), "--root", str(tmp_path), "--strict"]
    assert main([*args, "-o", str(tmp_path / "r.json")]) == 0


def test_broken_docx_is_an_input_error(db: Path, tmp_path: Path) -> None:
    (tmp_path / "bad.docx").write_bytes(b"not a zip")
    with pytest.raises(InputError):
        decide(db, tmp_path, [{"path": "bad.docx", "anchor": "x"}])


def test_docx_with_a_dtd_is_refused(db: Path, tmp_path: Path) -> None:
    with zipfile.ZipFile(tmp_path / "evil.docx", "w") as z:
        z.writestr("word/document.xml", '<!DOCTYPE d [<!ENTITY a "aaaa">]><d>&a;</d>')
    with pytest.raises(InputError, match="DTD"):
        decide(db, tmp_path, [{"path": "evil.docx", "anchor": "aaaa"}])


# Real use: Windows line endings defeated anchors.
def test_anchor_matches_across_windows_line_endings(db: Path, tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_bytes(b"Sample size\r\n384 respondents\r\n")
    decide(db, tmp_path, [{"path": "notes.txt", "anchor": "Sample size\n384 respondents"}])
    (tmp_path / "notes.txt").write_bytes(b"Sample size\r\n384 respondents\r\nmore\r\n")
    assert statuses(check(db, tmp_path)) == ["FILE_CHANGED_DECISION_INTACT"]


# Real use: running check from the wrong folder reported every file as drift with no hint.
def test_wrong_root_is_named(db: Path, tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "a.txt").write_text("1", encoding="utf-8")
    (project / "b.txt").write_text("2", encoding="utf-8")
    decide(db, project, ["a.txt", "b.txt"])
    result = check(db, tmp_path)
    assert statuses(result) == ["DECISION_DRIFT", "DECISION_DRIFT"]
    assert any("--root" in w for w in result["warnings"])
    assert "warnings" not in check(db, project)


# Security: a deeply nested input file crashed with a Python RecursionError.
def test_deeply_nested_input_is_an_input_error(tmp_path: Path, db: Path) -> None:
    src = tmp_path / "deep.json"
    src.write_text("[" * 100000 + "]" * 100000, encoding="utf-8")
    assert main(["corrections", str(src), "-d", str(db)]) == 2


# Security: the database holds client names and thesis details in plain text; a new one is
# created readable by its owner only (on systems with POSIX permissions).
@pytest.mark.skipif(not hasattr(__import__("os"), "getuid"), reason="POSIX permissions only")
def test_new_database_is_private_to_its_owner(db: Path) -> None:
    add(db, "Use British spelling")
    assert db.stat().st_mode & 0o077 == 0
