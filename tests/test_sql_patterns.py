"""Signature-based raw-SQL classification tests."""

from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from gravitar.analysis.sql_patterns import SqlMatch, match, tokenize

FIXTURES = Path(__file__).parent / "fixtures" / "sql_patterns"


def _sql(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# --- One fixture per pattern in the library ---


def test_add_column_pattern() -> None:
    assert match(_sql("add_column.sql")) == SqlMatch(
        "sql:add_column", table="accounts", column="nickname"
    )


def test_drop_column_pattern() -> None:
    assert match(_sql("drop_column.sql")) == SqlMatch(
        "sql:drop_column", table="accounts", column="nickname"
    )


def test_alter_column_type_pattern() -> None:
    assert match(_sql("alter_column_type.sql")) == SqlMatch(
        "sql:alter_column_type", table="accounts", column="name"
    )


def test_create_index_pattern() -> None:
    assert match(_sql("create_index.sql")) == SqlMatch("sql:create_index", table="accounts")


def test_create_unique_index_pattern() -> None:
    assert match(_sql("create_unique_index.sql")) == SqlMatch(
        "sql:create_unique_index", table="accounts"
    )


# --- At least 3 no-match cases ---


@pytest.mark.parametrize(
    "fixture_name", ["no_match_update.sql", "no_match_delete.sql", "no_match_malformed.sql"]
)
def test_no_match_cases(fixture_name: str) -> None:
    assert match(_sql(fixture_name)) is None


# --- Case-insensitivity and formatting variations ---


def test_keywords_are_case_insensitive() -> None:
    assert match("alter table accounts add column nickname varchar(50)") == SqlMatch(
        "sql:add_column", table="accounts", column="nickname"
    )


def test_identifier_casing_is_preserved() -> None:
    result = match("ALTER TABLE Accounts ADD COLUMN Nickname VARCHAR(50)")
    assert result is not None
    assert result.table == "Accounts"
    assert result.column == "Nickname"


def test_create_unique_index_matched_before_create_index() -> None:
    # A fixed-position CREATE INDEX check would misread "UNIQUE" as the index name
    # if tried first; confirm the more specific pattern wins.
    result = match("CREATE UNIQUE INDEX idx ON accounts (name)")
    assert result is not None
    assert result.pattern_id == "sql:create_unique_index"


# --- the tokenizer never crashes, no-match is the fallback ---


def test_empty_string_does_not_match() -> None:
    assert match("") is None


@given(st.text(max_size=200))
def test_tokenizer_never_raises_on_arbitrary_text(sql: str) -> None:
    tokenize(sql)  # must not raise


@given(st.text(max_size=200))
def test_match_never_raises_on_arbitrary_text(sql: str) -> None:
    match(sql)  # must not raise


# --- Table rename, enum label addition, and what unapplied SQL can explain ---


def test_rename_table_pattern() -> None:
    from gravitar.analysis.sql_patterns import SqlMatch, match

    assert match("ALTER TABLE block_data\n RENAME TO block;") == SqlMatch(
        "sql:rename_table", table="block_data", new_table="block"
    )
    assert match('ALTER TABLE IF EXISTS ONLY "a" RENAME TO "b"') == SqlMatch(
        "sql:rename_table", table="a", new_table="b"
    )


@pytest.mark.parametrize(
    "sql",
    [
        "ALTER TABLE public.a RENAME TO b",  # schema-qualified
        "ALTER TABLE a RENAME COLUMN x TO y",
        "ALTER INDEX a RENAME TO b",
        "ALTER TABLE a RENAME TO b; ALTER TABLE b RENAME TO c",  # several statements
    ],
)
def test_rename_table_pattern_rejects_other_shapes(sql: str) -> None:
    from gravitar.analysis.sql_patterns import match

    result = match(sql)
    assert result is None or result.pattern_id != "sql:rename_table"


def test_enum_add_value_pattern() -> None:
    from gravitar.analysis.sql_patterns import EnumAddValue, match_enum_add_value

    assert match_enum_add_value("ALTER TYPE state_type ADD VALUE IF NOT EXISTS 'CRASHED';") == (
        EnumAddValue("state_type", "CRASHED")
    )
    assert match_enum_add_value("ALTER TYPE s ADD VALUE 'it''s' BEFORE 'A'") == EnumAddValue(
        "s", "it's"
    )


@pytest.mark.parametrize(
    "sql",
    [
        "ALTER TYPE s RENAME VALUE 'A' TO 'B'",
        "ALTER TYPE s ADD VALUE label",  # not a string literal
        "ALTER TYPE public.s ADD VALUE 'A'",
        "ALTER TYPE s ADD VALUE 'A' AFTER",
        "ALTER TYPE s ADD VALUE 'A'; ALTER TYPE s ADD VALUE 'B'",
    ],
)
def test_enum_add_value_rejects_other_shapes(sql: str) -> None:
    from gravitar.analysis.sql_patterns import match_enum_add_value

    assert match_enum_add_value(sql) is None


def test_uncertain_scope() -> None:
    from gravitar.analysis.sql_patterns import uncertain_scope

    scope = uncertain_scope(
        "ALTER TABLE public.a RENAME TO b; ALTER TYPE s RENAME VALUE 'x' TO 'y'"
    )
    assert scope.renamed_tables == {"a", "b"}
    assert scope.enum_types == {"s"}
    assert uncertain_scope("ALTER TABLE t RENAME COLUMN a TO b").column_tables == {"t"}
    assert not uncertain_scope("ALTER INDEX a RENAME TO b")
    assert not uncertain_scope("ALTER TABLE t RENAME CONSTRAINT a TO b")
    assert not uncertain_scope("CREATE INDEX ix ON t (a)")
