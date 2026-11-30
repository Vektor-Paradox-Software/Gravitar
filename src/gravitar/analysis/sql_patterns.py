"""Signature-based raw-SQL classification.

Recovers structured schema-operation intent from the string argument of an
`op.execute("<raw sql>")` call, entirely statically: a lightweight, non-validating
tokenizer (whitespace/keyword split, not a grammar parser — see Non-goals) followed
by matching against a fixed library of common schema-mutating SQL shapes. A string
that doesn't match any shape is not an error: it stays unresolved and the caller
(migrations.py) keeps scoring it at the "raw_sql_unresolved" base confidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Matches, in order of preference: a single-quoted string literal (with SQL's ''
# escape for an embedded quote), a double-quoted identifier, a parenthesis or comma
# as its own token, a bare identifier/keyword, or — the non-validating fallback —
# any other single non-space character. Every character in the input is consumed by
# some alternative, so this never raises and never loops without making progress;
# SQL it can't make sense of just degrades into tokens that fail every pattern
# below.
_TOKEN_RE = re.compile(r"""'(?:[^']|'')*'|"[^"]*"|[(),;]|[A-Za-z_][A-Za-z0-9_.]*|\S""", re.VERBOSE)


def tokenize(sql: str) -> list[str]:
    return _TOKEN_RE.findall(sql)


@dataclass(frozen=True)
class SqlMatch:
    pattern_id: str
    table: str
    column: str | None = None
    new_table: str | None = None  # sql:rename_table target


@dataclass(frozen=True)
class EnumAddValue:
    """``ALTER TYPE <type_name> ADD VALUE [IF NOT EXISTS] '<label>'``."""

    type_name: str
    label: str


@dataclass(frozen=True)
class UncertainScope:
    """What a raw-SQL statement Gravitar could not apply might have changed.

    ``renamed_tables`` are tables a table rename names (old and new name):
    the statement could explain table-level and column-level missing and
    orphaned findings on them. ``column_tables`` are tables whose columns a
    column rename could have changed. ``enum_types`` are PostgreSQL enum
    types an ``ALTER TYPE`` could have changed.
    """

    renamed_tables: frozenset[str] = frozenset()
    column_tables: frozenset[str] = frozenset()
    enum_types: frozenset[str] = frozenset()

    def __bool__(self) -> bool:
        return bool(self.renamed_tables or self.column_tables or self.enum_types)


def _keyword(token: str, expected: str) -> bool:
    return token.upper() == expected


def _identifier(token: str) -> str:
    return token.strip("\"'")


def _strip_trailing_semicolon(tokens: list[str]) -> list[str]:
    return tokens[:-1] if tokens and tokens[-1] == ";" else tokens


def _match_add_column(tokens: list[str]) -> SqlMatch | None:
    # ALTER TABLE <t> ADD COLUMN <c> <type...>
    if len(tokens) < 6:
        return None
    if not (
        _keyword(tokens[0], "ALTER")
        and _keyword(tokens[1], "TABLE")
        and _keyword(tokens[3], "ADD")
        and _keyword(tokens[4], "COLUMN")
    ):
        return None
    return SqlMatch("sql:add_column", table=_identifier(tokens[2]), column=_identifier(tokens[5]))


def _match_drop_column(tokens: list[str]) -> SqlMatch | None:
    # ALTER TABLE <t> DROP COLUMN <c>
    if len(tokens) != 6:
        return None
    if not (
        _keyword(tokens[0], "ALTER")
        and _keyword(tokens[1], "TABLE")
        and _keyword(tokens[3], "DROP")
        and _keyword(tokens[4], "COLUMN")
    ):
        return None
    return SqlMatch("sql:drop_column", table=_identifier(tokens[2]), column=_identifier(tokens[5]))


def _match_alter_column_type(tokens: list[str]) -> SqlMatch | None:
    # ALTER TABLE <t> ALTER COLUMN <c> TYPE <type...>
    if len(tokens) < 8:
        return None
    if not (
        _keyword(tokens[0], "ALTER")
        and _keyword(tokens[1], "TABLE")
        and _keyword(tokens[3], "ALTER")
        and _keyword(tokens[4], "COLUMN")
        and _keyword(tokens[6], "TYPE")
    ):
        return None
    return SqlMatch(
        "sql:alter_column_type", table=_identifier(tokens[2]), column=_identifier(tokens[5])
    )


def _plain_identifier(token: str) -> str | None:
    """An unqualified table or type name, or None for anything else (a
    keyword-like symbol, a schema-qualified name, a string literal)."""
    if token.startswith("'") or "." in token:
        return None
    name = _identifier(token)
    return name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) else None


def _skip_table_modifiers(tokens: list[str], index: int) -> int:
    """Skip ``IF EXISTS`` and ``ONLY`` after ``ALTER TABLE``."""
    if (
        len(tokens) > index + 1
        and _keyword(tokens[index], "IF")
        and _keyword(tokens[index + 1], "EXISTS")
    ):
        index += 2
    if len(tokens) > index and _keyword(tokens[index], "ONLY"):
        index += 1
    return index


def _match_rename_table(tokens: list[str]) -> SqlMatch | None:
    # ALTER TABLE [IF EXISTS] [ONLY] <t> RENAME TO <new>
    if len(tokens) < 6 or not (_keyword(tokens[0], "ALTER") and _keyword(tokens[1], "TABLE")):
        return None
    i = _skip_table_modifiers(tokens, 2)
    if len(tokens) != i + 4:
        return None
    if not (_keyword(tokens[i + 1], "RENAME") and _keyword(tokens[i + 2], "TO")):
        return None
    table, new_table = _plain_identifier(tokens[i]), _plain_identifier(tokens[i + 3])
    if table is None or new_table is None:
        return None
    return SqlMatch("sql:rename_table", table=table, new_table=new_table)


def _match_create_index(tokens: list[str]) -> SqlMatch | None:
    # CREATE INDEX <idx> ON <t> ( <cols> )
    if len(tokens) < 7:
        return None
    if not (
        _keyword(tokens[0], "CREATE") and _keyword(tokens[1], "INDEX") and _keyword(tokens[3], "ON")
    ):
        return None
    return SqlMatch("sql:create_index", table=_identifier(tokens[4]))


def _match_create_unique_index(tokens: list[str]) -> SqlMatch | None:
    # CREATE UNIQUE INDEX <idx> ON <t> ( <cols> )
    if len(tokens) < 8:
        return None
    if not (
        _keyword(tokens[0], "CREATE")
        and _keyword(tokens[1], "UNIQUE")
        and _keyword(tokens[2], "INDEX")
        and _keyword(tokens[4], "ON")
    ):
        return None
    return SqlMatch("sql:create_unique_index", table=_identifier(tokens[5]))


# Order matters: CREATE UNIQUE INDEX must be tried before CREATE INDEX, since the
# latter's fixed-position checks would otherwise misread "UNIQUE" as the index name.
_MATCHERS = [
    _match_rename_table,
    _match_add_column,
    _match_drop_column,
    _match_alter_column_type,
    _match_create_unique_index,
    _match_create_index,
]


def match(sql: str) -> SqlMatch | None:
    """Match a raw SQL string against the pattern library.

    Returns None on no match — including for SQL the tokenizer can't make sense
    of — never raises.
    """
    tokens = _strip_trailing_semicolon(tokenize(sql))
    for matcher in _MATCHERS:
        result = matcher(tokens)
        if result is not None:
            return result
    return None


def match_enum_add_value(sql: str) -> EnumAddValue | None:
    """Match ``ALTER TYPE <name> ADD VALUE [IF NOT EXISTS] '<label>'``, with an
    optional ``BEFORE '<x>'`` or ``AFTER '<x>'`` (position does not change
    the set of labels). Returns None for any other shape."""
    tokens = _strip_trailing_semicolon(tokenize(sql))
    if len(tokens) < 6:
        return None
    if not (
        _keyword(tokens[0], "ALTER")
        and _keyword(tokens[1], "TYPE")
        and _keyword(tokens[3], "ADD")
        and _keyword(tokens[4], "VALUE")
    ):
        return None
    type_name = _plain_identifier(tokens[2])
    rest = tokens[5:]
    if len(rest) >= 3 and [t.upper() for t in rest[:3]] == ["IF", "NOT", "EXISTS"]:
        rest = rest[3:]
    if not rest or not _is_string_literal(rest[0]):
        return None
    tail = rest[1:]
    if tail and not (
        len(tail) == 2 and tail[0].upper() in ("BEFORE", "AFTER") and _is_string_literal(tail[1])
    ):
        return None
    if type_name is None:
        return None
    return EnumAddValue(type_name=type_name, label=rest[0][1:-1].replace("''", "'"))


def _is_string_literal(token: str) -> bool:
    return len(token) >= 2 and token.startswith("'") and token.endswith("'")


def uncertain_scope(sql: str) -> UncertainScope:
    """What a raw-SQL string Gravitar did not apply could have changed, for
    the two kinds of statement that can explain specific findings: ``ALTER
    TABLE ... RENAME`` and ``ALTER TYPE``. Every statement in the string is
    checked (it may hold several, separated by semicolons). Anything else
    returns an empty scope, and the caller keeps its plain warning."""
    renamed: set[str] = set()
    column_tables: set[str] = set()
    enum_types: set[str] = set()
    for statement in _statements(tokenize(sql)):
        if len(statement) < 3 or not _keyword(statement[0], "ALTER"):
            continue
        if _keyword(statement[1], "TYPE"):
            enum_types.add(_last_segment(statement[2]))
            continue
        if not _keyword(statement[1], "TABLE"):
            continue
        i = _skip_table_modifiers(statement, 2)
        if i >= len(statement):
            continue
        table = _last_segment(statement[i])
        upper = [t.upper() for t in statement[i + 1 :]]
        if "RENAME" not in upper:
            continue
        after = upper[upper.index("RENAME") + 1 :]
        if after[:1] == ["TO"]:
            renamed.add(table)
            if len(after) > 1:
                renamed.add(_last_segment(statement[i + 1 + upper.index("RENAME") + 2]))
        elif after[:1] != ["CONSTRAINT"]:
            # RENAME [COLUMN] <a> TO <b>
            column_tables.add(table)
    return UncertainScope(
        renamed_tables=frozenset(renamed),
        column_tables=frozenset(column_tables),
        enum_types=frozenset(enum_types),
    )


def _statements(tokens: list[str]) -> list[list[str]]:
    out: list[list[str]] = [[]]
    for token in tokens:
        if token == ";":
            out.append([])
        else:
            out[-1].append(token)
    return [statement for statement in out if statement]


def _last_segment(token: str) -> str:
    """``"public"."flow"`` or ``public.flow`` → ``flow``."""
    return _identifier(token.split(".")[-1]) if "." in token else _identifier(token)
