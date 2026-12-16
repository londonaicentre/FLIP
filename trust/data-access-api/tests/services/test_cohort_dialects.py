# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#     http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

"""``validate_query`` must give the SAME guarantees on every backend (FLIP#13).

The rules are identical; the implementation deliberately is not. So the whole attack corpus
is run against BOTH dialects here, parametrised on the backend rather than duplicated, and
the Snowflake-specific surface (``SYSTEM$…``, ``RESULT_SCAN(LAST_QUERY_ID())``, external
functions, stage references) gets its own cases — reusing the Postgres ``pg_catalog``
allowlist would say nothing true about a warehouse.

CI has no Snowflake and should not gain one: everything here is pure sqlglot plus the
backend objects, so it runs with no account and no network.
"""

from unittest.mock import MagicMock, patch

import pandas as pd
import pytest
import sqlglot
from fastapi import HTTPException
from sqlalchemy.exc import DBAPIError
from sqlglot.dialects.postgres import Postgres
from sqlglot.tokens import TokenType

from data_access_api.db.backend import PostgresOmopBackend
from data_access_api.services import cohort as cohort_service
from data_access_api.services.cohort import validate_query
from tests.db.test_backend import make_snowflake

BACKENDS = ["postgres", "snowflake"]


@pytest.fixture(params=BACKENDS)
def backend(request):
    """Run the test body once per OMOP backend."""
    if request.param == "postgres":
        with patch.object(cohort_service, "get_backend", return_value=PostgresOmopBackend()):
            yield request.param
        return
    with (
        patch.object(cohort_service, "get_backend", return_value=make_snowflake()),
    ):
        yield request.param


@pytest.fixture
def snowflake():
    """Run the test body on the Snowflake backend only."""
    with (
        patch.object(cohort_service, "get_backend", return_value=make_snowflake()),
    ):
        yield


# ── The guarantees, asserted identically on both backends ────────────────────────────


@pytest.mark.parametrize(
    "query",
    [
        pytest.param("SELECT person_id FROM omop.person; DROP TABLE omop.person", id="stacked-statements"),
        pytest.param("SELECT 1; ;", id="trailing-semicolon-smuggling"),
        pytest.param("", id="empty"),
        pytest.param("   ", id="whitespace-only"),
    ],
)
def test_only_one_statement_is_allowed(backend, query):
    with pytest.raises(HTTPException) as error:
        validate_query(query)
    assert error.value.status_code == 400


@pytest.mark.parametrize(
    "query",
    [
        pytest.param("DELETE FROM omop.person", id="top-level-delete"),
        pytest.param("UPDATE omop.person SET person_id = 1", id="top-level-update"),
        pytest.param("INSERT INTO omop.person (person_id) VALUES (1)", id="top-level-insert"),
        pytest.param(
            "WITH gone AS (DELETE FROM omop.person RETURNING *) SELECT * FROM gone",
            id="writable-cte",
        ),
        pytest.param("SELECT person_id INTO omop.copy FROM omop.person", id="select-into"),
    ],
)
def test_writes_are_refused_anywhere_in_the_tree(backend, query):
    """A writable CTE parses as a top-level SELECT, so the shape check alone is not enough."""
    with pytest.raises(HTTPException, match="are not allowed|are allowed"):
        validate_query(query)


@pytest.mark.parametrize(
    "query",
    [
        pytest.param("SELECT * FROM public.secrets", id="other-schema"),
        pytest.param("SELECT * FROM pg_catalog.pg_class", id="pg-catalog"),
    ],
)
def test_only_the_omop_schema_is_reachable(backend, query):
    with pytest.raises(HTTPException, match="is not accessible"):
        validate_query(query)


@pytest.mark.parametrize(
    "query",
    [
        pytest.param("SELECT person_id FROM omop.person AT(OFFSET => -86400)", id="at-offset"),
        pytest.param("SELECT person_id FROM omop.person AT(TIMESTAMP => '2026-01-01'::timestamp)", id="at-timestamp"),
        pytest.param("SELECT person_id FROM omop.person BEFORE(STATEMENT => '01a2b3c4')", id="before-statement"),
        pytest.param("SELECT person_id FROM person AT(OFFSET => -86400)", id="unqualified-table"),
        pytest.param(
            "SELECT person_id FROM omop.person CHANGES(INFORMATION => DEFAULT) AT(OFFSET => -60)", id="changes"
        ),
        pytest.param(
            "SELECT 1 FROM omop.person p JOIN omop.death AT(OFFSET => -60) d ON d.person_id = p.person_id",
            id="joined-table",
        ),
    ],
)
def test_time_travel_is_refused(backend, query):
    """A withdrawn patient's rows stay readable through time travel for the retention window."""
    with pytest.raises(HTTPException, match="Table clause"):
        validate_query(query)


@pytest.mark.parametrize(
    "query",
    [
        pytest.param("SELECT * FROM omop.person TABLESAMPLE BERNOULLI (10)", id="tablesample"),
        pytest.param("SELECT p.person_id FROM omop.person AS p", id="alias"),
    ],
)
def test_ordinary_table_clauses_survive(backend, query):
    assert "omop.person" in validate_query(query).lower()


def test_only_survives_on_postgres_and_is_refused_where_it_cannot_be_read_back():
    """``ONLY`` is PostgreSQL syntax; the Snowflake dialect cannot parse its own emit of it."""
    query = "SELECT * FROM ONLY omop.person"
    with patch.object(cohort_service, "get_backend", return_value=PostgresOmopBackend()):
        assert validate_query(query) == query
    with (
        patch.object(cohort_service, "get_backend", return_value=make_snowflake()),
    ):
        with pytest.raises(HTTPException, match="Could not validate query"):
            validate_query(query)


def test_an_unqualified_table_is_pinned_to_omop(backend):
    """Pinned in the TREE, so the emitted query is a pinned query however the session resolves."""
    emitted = validate_query("SELECT person_id FROM person")

    assert "omop.person" in emitted.lower()


@pytest.mark.parametrize(
    "query",
    [
        pytest.param("SELECT 1 LIMIT CASE WHEN 1 = 1 THEN 1 ELSE 2 END", id="limit-oracle"),
        pytest.param("SELECT 1 OFFSET CASE WHEN 1 = 1 THEN 1 ELSE 2 END", id="offset-oracle"),
    ],
)
def test_limit_and_offset_must_be_literal_integers(backend, query):
    """The blind-extraction technique that reads a value back through the cohort-size message."""
    with pytest.raises(HTTPException, match="literal integer"):
        validate_query(query)


def test_an_unrecognised_function_is_refused(backend):
    """Reject-unknown-by-default is what makes a per-backend allowlist tractable."""
    with pytest.raises(HTTPException, match="is not an allowed function"):
        validate_query("SELECT some_function_nobody_models(1) FROM omop.person")


# ── Fail closed: only named nodes, in checked positions, read back as written ────────


@pytest.mark.parametrize(
    "query",
    [
        # Nodes that print a string argument as a function name.
        "SELECT ANONYMOUS_AGG_FUNC('pg_sleep', 1) FROM person",
        "SELECT ANONYMOUS_AGG_FUNC('query_to_xml', 'select rolname from pg_roles', true, true, '') AS v FROM person",
        "SELECT ANONYMOUS_AGG_FUNC('set_config', 'statement_timeout', '0', false) FROM person",
        "SELECT ANONYMOUS_AGG_FUNC('pg_catalog.pg_sleep', 1) FROM person",
        "SELECT ANONYMOUS_AGG_FUNC('1 FROM pg_roles; SELECT pg_sleep', 1) FROM person",
        "SELECT ANONYMOUS_AGG_FUNC('version') FROM person",
        "SELECT Anonymous_Agg_Func('Pg_Sleep', 1)",
        "SELECT COMBINED_AGG_FUNC('lo_from_bytea', 0, 'x') FROM person",
        "SELECT PARAMETERIZED_AGG('pg_sleep', 1, 2) FROM person",
        "SELECT COMBINED_PARAMETERIZED_AGG('pg_sleep', 1, 2) FROM person",
        "SELECT * FROM ANONYMOUS_AGG_FUNC('pg_ls_dir', '.')",
        "SELECT * FROM person, LATERAL ANONYMOUS_AGG_FUNC('pg_ls_dir', '.') x",
        "SELECT * FROM omop.ANONYMOUS_AGG_FUNC('generate_series', 1, 2)",
        # Nodes that print a string argument as a keyword, a unit or part of a name.
        "SELECT DATE_PART('year FROM now()) + (SELECT 1', birth_datetime) FROM person",
        "SELECT SHA2(person_source_value, '256(x), pg_sleep') FROM person",
        "SELECT NEXT_VALUE_FOR(a, 'b) x') FROM person",
        "SELECT DATETIME_TRUNC(birth_datetime, 'day) x') FROM person",
        "SELECT TIMESTAMP_ADD(birth_datetime, '1', 'day) x') FROM person",
        "SELECT DATE_DIFF(a, 'x', 'day) y') FROM person",
        "SELECT LAST_DAY(a, 'month) y') FROM person",
        "SELECT MAKE_INTERVAL('1) y') FROM person",
        # Typed functions that are not on the list.
        "SELECT CURRENT_SCHEMAS(true), VERSION(), CURRENT_USER, SESSION_USER, CURRENT_CATALOG",
        "SELECT person_id, current_user() AS u FROM omop.person",
        "SELECT APPLY(x, y) FROM person",
        "SELECT NET_FUNC(x) FROM person",
        "SELECT SAFE_FUNC(x) FROM person",
        "SELECT SCOPE_RESOLUTION(a, b) FROM person",
        "SELECT COLUMNS('.*') FROM person",
        "SELECT OPENJSON(x) FROM person",
        "SELECT READ_CSV('/etc/passwd') FROM person",
        "SELECT TO_FILE('x') FROM person",
        "SELECT XMLTABLE('/a' PASSING x COLUMNS a int) FROM person",
        "SELECT MEDIAN(year_of_birth) FROM person",
        "SELECT REPEAT(person_source_value, 100000000) FROM person",
    ],
)
def test_a_function_the_validator_does_not_name_is_refused(backend, query):
    """Typed by sqlglot or not: nothing function-shaped is emitted unless it is on the list."""
    with pytest.raises(HTTPException) as error:
        validate_query(query)
    assert error.value.status_code == 400


@pytest.mark.parametrize(
    "query",
    [
        # The sub-query of a set operation's FETCH FIRST / ORDER BY belongs to no scope.
        "SELECT person_id FROM omop.person UNION SELECT 1 FETCH FIRST (SELECT count(*) FROM pg_roles) ROWS ONLY",
        "SELECT person_id FROM omop.person UNION ALL SELECT person_id FROM omop.person "
        "FETCH FIRST (SELECT count(*) FROM pg_catalog.pg_roles) ROWS ONLY",
        "SELECT person_id FROM omop.person UNION ALL SELECT person_id FROM omop.person "
        "ORDER BY 1 FETCH FIRST (SELECT 30 FROM pg_sleep(3)) ROWS ONLY",
        "(SELECT person_id FROM omop.person) UNION ALL (SELECT person_id FROM omop.person) "
        "FETCH FIRST (SELECT count(*) FROM pg_roles) ROWS ONLY",
        "SELECT person_id FROM omop.person UNION ALL SELECT person_id FROM omop.person "
        "ORDER BY person_id OFFSET 1 ROWS FETCH NEXT (SELECT count(*) FROM pg_roles) ROWS ONLY",
        "SELECT person_id FROM omop.person UNION SELECT 1 ORDER BY (SELECT count(*) FROM pg_roles)",
        "SELECT person_id FROM omop.person EXCEPT ALL SELECT 1 ORDER BY (SELECT count(*) FROM pg_roles) LIMIT 5",
        "WITH c AS (SELECT person_id FROM omop.person UNION SELECT 1 ORDER BY (SELECT count(*) FROM pg_roles)) "
        "SELECT person_id FROM c",
        "SELECT person_id FROM omop.person UNION ALL SELECT person_id FROM omop.person "
        "FETCH FIRST (SELECT count(*) FROM other_db.information_schema.tables) ROWS ONLY",
        # So does the first relation of a parenthesised, aliased join.
        "SELECT person_id FROM (pg_roles r CROSS JOIN omop.person p) AS j",
        "SELECT person_id FROM (pg_sleep(1) s CROSS JOIN omop.person p) AS j",
        "SELECT person_id FROM (query_to_xml('select 1', true, false, '') x CROSS JOIN omop.person p) AS j",
        "SELECT person_id FROM (set_config('statement_timeout', '0', false) x CROSS JOIN omop.person p) AS j",
        "SELECT j.person_id FROM (current_setting('statement_timeout') x CROSS JOIN omop.person p) AS j",
        "SELECT j.person_id FROM (pg_read_file('/etc/hostname') x CROSS JOIN omop.person p) AS j",
        "SELECT j.person_id FROM (pg_roles r JOIN omop.person p ON true) j",
        "SELECT j.person_id FROM (pg_roles r LEFT JOIN omop.person p ON true) AS j",
        "SELECT j.person_id FROM omop.person q, (pg_roles r CROSS JOIN omop.person p) AS j",
        "SELECT j.person_id FROM omop.person q JOIN (pg_roles r CROSS JOIN omop.person p) AS j ON true",
        "SELECT person_id FROM (pg_roles r CROSS JOIN omop.person p) AS j(a)",
        "SELECT * FROM (pg_roles) AS j",
        "SELECT * FROM (pg_roles AS r) AS j",
        "SELECT * FROM (SELECT 1) AS j, (pg_roles NATURAL JOIN omop.person) k",
        "SELECT j.person_id FROM (other_db.s.t r CROSS JOIN omop.person p) AS j",
        "SELECT j.person_id FROM (system$allowlist() r CROSS JOIN omop.person p) AS j",
        "SELECT j.person_id FROM (result_scan(last_query_id()) r CROSS JOIN omop.person p) AS j",
    ],
)
def test_a_table_or_function_in_an_unchecked_position_is_refused(backend, query):
    """A reference the scope walk never reached was neither pinned nor allowlisted."""
    with pytest.raises(HTTPException) as error:
        validate_query(query)
    assert error.value.status_code == 400


@pytest.mark.parametrize(
    "query",
    [
        pytest.param("SELECT person_id FROM omop.person FETCH FIRST (SELECT 5) ROWS ONLY", id="fetch-sub-query"),
        pytest.param(
            "SELECT person_id FROM omop.person FETCH FIRST (CASE WHEN (SELECT year_of_birth FROM omop.person "
            "WHERE person_id = 1) > 1970 THEN 20 ELSE 30 END) ROWS ONLY",
            id="fetch-oracle",
        ),
    ],
)
def test_fetch_first_must_be_a_literal_integer(backend, query):
    """FETCH FIRST is LIMIT under another spelling, so it carries the same rule."""
    with pytest.raises(HTTPException, match="literal integer"):
        validate_query(query)


def test_a_literal_fetch_first_survives(backend):
    assert "FETCH FIRST 5 ROWS ONLY" in validate_query("SELECT person_id FROM omop.person FETCH FIRST 5 ROWS ONLY")


@pytest.mark.parametrize(
    "query",
    [
        pytest.param(r"SELECT E'a\\' AS person_id, ' FROM pg_authid --' AS y FROM omop.person", id="escape-string"),
        pytest.param(
            r"SELECT person_id, E'a\\' AS x, ' AS x FROM omop.person; SET statement_timeout = 1; COMMIT; "
            r"SELECT g AS person_id FROM generate_series(1,11) g --' AS y FROM omop.person",
            id="escape-string-stacked",
        ),
        pytest.param(
            r"SELECT E'a\\' AS z, ' AS z, g AS person_id FROM generate_series(1, 37) g --' AS y FROM omop.person",
            id="escape-string-from-swap",
        ),
        pytest.param(r"SELECT person_id, E'a\'b' AS x FROM omop.person", id="escape-string-quote"),
        pytest.param("SELECT person_id, N'a' AS x FROM omop.person", id="national"),
        pytest.param("SELECT person_id, X'1F' AS x FROM omop.person", id="hex"),
        pytest.param("SELECT person_id, B'101' AS x FROM omop.person", id="bit"),
        pytest.param("SELECT person_id, $$a'b$$ AS x FROM omop.person", id="dollar-quoted"),
        pytest.param("SELECT person_id, $t$a$$b'$t$ AS x FROM omop.person", id="tagged-dollar-quoted"),
        pytest.param(r"SELECT person_id, U&'a\0027' AS x FROM omop.person", id="unicode-escape"),
    ],
)
def test_only_plain_string_literals_are_accepted(backend, query):
    """Escape, national, hex, bit and dollar-quoted strings are not re-emitted as they were read."""
    with pytest.raises(HTTPException) as error:
        validate_query(query)
    assert error.value.status_code == 400


@pytest.mark.parametrize(
    "query",
    [
        pytest.param("SELECT person_id FROM omop.person WHERE person_source_value = :x", id="named-placeholder"),
        pytest.param("SELECT person_id FROM omop.person WHERE person_source_value = $1", id="numbered-parameter"),
        pytest.param("SELECT person_id FROM omop.person WHERE person_source_value = ?", id="question-mark"),
        pytest.param("SELECT person_id FROM omop.person FOR UPDATE", id="for-update"),
        pytest.param("SELECT person_id FROM omop.person FOR SHARE NOWAIT", id="for-share"),
        pytest.param("SELECT 1 OPERATOR(pg_catalog.+) 2 AS person_id FROM omop.person", id="operator-by-name"),
        pytest.param("SELECT (p).person_id FROM omop.person p", id="field-selection"),
        pytest.param("SELECT person_id FROM omop.person TABLESAMPLE pg_sleep (10)", id="sampling-method"),
        pytest.param(
            "SELECT person_id FROM omop.person TABLESAMPLE BERNOULLI ((SELECT count(*) FROM omop.person))",
            id="sampling-sub-query",
        ),
        pytest.param("SELECT person_id, a -> 'k' FROM omop.person", id="json-operator"),
    ],
)
def test_syntax_the_validator_does_not_name_is_refused(backend, query):
    """The node list is the whole vocabulary: anything else is refused, whatever it would do."""
    with pytest.raises(HTTPException) as error:
        validate_query(query)
    assert error.value.status_code == 400


@pytest.mark.parametrize(
    "query",
    [
        pytest.param("SELECT INTERVAL 'a'' || (SELECT 1) || ''' FROM omop.person", id="expression"),
        pytest.param("SELECT INTERVAL 'x''; SELECT pg_sleep(5); --' FROM omop.person", id="second-statement"),
        pytest.param("SELECT birth_datetime + INTERVAL '1'' day' FROM omop.person", id="quote"),
    ],
)
def test_an_interval_quantity_is_a_plain_quantity(backend, query):
    """sqlglot prints an interval's quantity between quotes as it stands, so it may hold no quote."""
    with pytest.raises(HTTPException) as error:
        validate_query(query)
    assert error.value.status_code == 400


@pytest.mark.parametrize("quantity", ["5 years", "90 days", "1", "01:30:00", "1 year 2 months", "-3 months"])
def test_an_ordinary_interval_survives(backend, quantity):
    assert "INTERVAL" in validate_query(f"SELECT birth_datetime + INTERVAL '{quantity}' FROM omop.person")


@pytest.mark.parametrize(
    "unit",
    ["year FROM now()) + (SELECT 1", "pg_sleep", "year; SELECT 1", "x) y"],
)
def test_a_keyword_argument_is_one_of_a_fixed_set_of_words(backend, unit):
    """A unit sqlglot would print as bare text must be a date or time field."""
    with pytest.raises(HTTPException) as error:
        validate_query(f"SELECT DATE_PART('{unit}', birth_datetime) FROM omop.person")
    assert error.value.status_code == 400


@pytest.mark.parametrize(
    "query",
    [
        "SELECT EXTRACT(YEAR FROM birth_datetime) FROM omop.person",
        "SELECT DATE_PART('year', birth_datetime), DATE_PART('month', birth_datetime) FROM omop.person",
        "SELECT DATE_TRUNC('month', birth_datetime) FROM omop.person",
        "SELECT EXTRACT(EPOCH FROM (death_datetime - birth_datetime)) / 86400 FROM omop.person",
    ],
)
def test_the_ordinary_date_fields_survive(backend, query):
    assert validate_query(query)


@pytest.mark.parametrize(
    "query",
    [
        pytest.param("SELECT otherdb.sch.seq.nextval FROM omop.person", id="other-database"),
        pytest.param("SELECT pg_catalog.pg_class.relname FROM omop.person", id="other-schema"),
        pytest.param("SELECT person_id FROM omop.person WHERE public.t.x = 1", id="other-schema-in-where"),
    ],
)
def test_a_column_qualified_outside_omop_is_refused(backend, query):
    """A column's schema and database parts carry the same pin as a table's."""
    with pytest.raises(HTTPException, match="column reference"):
        validate_query(query)


def test_a_column_qualified_with_omop_survives(backend):
    assert validate_query("SELECT omop.person.person_id FROM omop.person WHERE omop.person.year_of_birth > 1950")


@pytest.mark.parametrize(
    "in_list",
    [
        pytest.param("ANY ORDER BY k", id="any"),
        pytest.param("ANY", id="bare-any"),
        pytest.param("SELECT DISTINCT person_source_value FROM omop.person", id="sub-query"),
    ],
)
def test_a_pivot_whose_columns_come_from_the_rows_is_refused(backend, in_list):
    """Such a PIVOT names the result's columns after the values the rows hold."""
    query = (
        "SELECT * FROM (SELECT person_id, year_of_birth, person_source_value AS k FROM person) "
        f"PIVOT (MAX(year_of_birth) FOR k IN ({in_list}))"
    )
    with pytest.raises(HTTPException) as error:
        validate_query(query)
    assert error.value.status_code == 400


def test_a_pivot_over_a_literal_list_survives_on_snowflake(snowflake):
    emitted = validate_query(
        "SELECT * FROM (SELECT person_id, gender_source_value, year_of_birth FROM omop.person) "
        "PIVOT (MAX(year_of_birth) FOR gender_source_value IN ('M', 'F'))"
    )

    assert "PIVOT(MAX(year_of_birth) FOR gender_source_value IN ('M', 'F'))" in emitted


def test_comments_are_not_emitted(backend):
    emitted = validate_query(
        "-- licence header\nSELECT person_id /* a /* nested */ , x */ FROM omop.person -- end */ , pg_roles"
    )

    assert "--" not in emitted
    assert "/*" not in emitted
    assert "pg_roles" not in emitted


# The fuzz from the review, kept as a property: no string literal the validator accepts may reach
# the emitted text outside a string. Every function name sqlglot's PostgreSQL parser knows is
# called with the marker in each argument position.
_FUZZ_MARKERS = ["injmark) zz", "inj') ; SELECT pg_sleep(1) --", r"inj\' ; SELECT 1 --"]


def _fuzz_queries(marker: str):
    literal = "'" + marker.replace("'", "''") + "'"
    names = sorted(set(Postgres.Parser.FUNCTIONS) | set(Postgres.Parser.FUNCTION_PARSERS))
    argument_lists = (
        literal,
        f"a, {literal}",
        f"{literal}, a",
        f"a, 'x', {literal}",
        f"{literal}, a, 1",
        f"1, 2, {literal}",
    )
    for name in names:
        for arguments in argument_lists:
            yield f"SELECT {name}({arguments}) AS v FROM omop.person"
    yield f"SELECT INTERVAL {literal} FROM omop.person"
    yield f"SELECT INTERVAL {literal} YEAR FROM omop.person"
    yield f"SELECT EXTRACT({literal} FROM a) FROM omop.person"
    yield f"SELECT a AT TIME ZONE {literal}, a LIKE 'x' ESCAPE {literal}, a ~ {literal} FROM omop.person"
    yield f"SELECT CAST(a AS DATE FORMAT {literal}), TRIM({literal} FROM a), DATE {literal} FROM omop.person"
    yield f"SELECT a FROM omop.person PIVOT (MAX(a) FOR b IN ({literal}))"
    yield f"SELECT a FROM omop.person TABLESAMPLE BERNOULLI ({literal})"
    yield f"SELECT STRING_AGG(a, {literal} ORDER BY a), TO_CHAR(d, {literal}), SPLIT_PART(a, {literal}, 1) FROM omop.x"


@pytest.mark.parametrize("marker", _FUZZ_MARKERS)
def test_no_accepted_string_literal_is_emitted_outside_a_string(backend, marker):
    dialect = cohort_service.get_backend().sqlglot_dialect
    accepted = 0
    for query in _fuzz_queries(marker):
        try:
            emitted = validate_query(query)
        except HTTPException:
            continue
        accepted += 1
        tokens = sqlglot.tokenize(emitted, read=dialect)
        quoted = (TokenType.STRING, TokenType.IDENTIFIER)
        outside = [t.text for t in tokens if t.token_type not in quoted and "inj" in t.text.lower()]
        assert not outside, f"{query!r} emitted {emitted!r}"
        if "inj" in emitted.lower():
            assert any(marker in t.text for t in tokens if t.token_type in quoted), f"{query!r} emitted {emitted!r}"
    # The property is vacuous if nothing was accepted: ordinary functions take the literal.
    assert accepted > 50


def test_a_cte_is_not_mistaken_for_a_physical_table(backend):
    emitted = validate_query("WITH cohort AS (SELECT person_id FROM omop.person) SELECT * FROM cohort")

    assert "omop.cohort" not in emitted.lower()


def test_the_query_is_re_emitted_from_the_checked_tree(backend):
    """Trailing semicolons and whitespace normalise away because the string is generated."""
    emitted = validate_query("  SELECT person_id FROM omop.person ;  ")

    assert emitted.strip() == emitted
    assert ";" not in emitted


def test_an_ordinary_cohort_query_survives_on_both_backends(backend):
    """One SQL string authored once at the hub, running on a Postgres trust and a Snowflake one."""
    query = """
    WITH imaging AS (
        SELECT io.person_id, io.accession_id, MAX(CASE WHEN io.modality_concept_id = 1 THEN 1 ELSE 0 END) AS has_ct
        FROM omop.image_occurrence io
        GROUP BY io.person_id, io.accession_id
    )
    SELECT p.person_id, i.accession_id
    FROM omop.person p
    JOIN imaging i ON i.person_id = p.person_id
    WHERE p.gender_concept_id = 8507
    LIMIT 100
    """

    emitted = validate_query(query)

    assert "accession_id" in emitted.lower()
    assert "LIMIT 100" in emitted


# ── Dialect-specific emission ────────────────────────────────────────────────────────


def test_postgres_emits_postgres():
    with patch.object(cohort_service, "get_backend", return_value=PostgresOmopBackend()):
        emitted = validate_query("SELECT person_id FROM omop.person")

    assert emitted == "SELECT person_id FROM omop.person"


def test_snowflake_emission_pins_the_catalog_too(snowflake):
    """``DB.SCHEMA.TABLE`` is Snowflake's ordinary form, and the database is a session property."""
    emitted = validate_query("SELECT person_id FROM person")

    assert "FLIP_TRUST_GSTT.OMOP.person" in emitted


def test_snowflake_leaves_unquoted_names_unquoted(snowflake):
    """Snowflake upper-folds them itself, so lower-case emission resolves to the OMOP objects."""
    emitted = validate_query("SELECT person_id FROM omop.person")

    assert '"' not in emitted


def test_a_quoted_alias_survives_transpilation(snowflake):
    """A quoted identifier keeps its case on both backends, which is why the folding rule is one rule."""
    emitted = validate_query('SELECT p.person_id AS "Patient ID" FROM omop.person p')

    assert '"Patient ID"' in emitted


# ── The Snowflake dangerous surface ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "query",
    [
        pytest.param("SELECT SYSTEM$GET_PRIVATELINK_CONFIG() FROM omop.person", id="system-function"),
        pytest.param("SELECT * FROM TABLE(RESULT_SCAN(LAST_QUERY_ID()))", id="result-scan"),
        pytest.param("SELECT my_external_function(person_id) FROM omop.person", id="external-function"),
        pytest.param("SELECT * FROM omop.person WHERE SYSTEM$WHITELIST() IS NOT NULL", id="system-in-where"),
    ],
)
def test_the_snowflake_dangerous_surface_is_refused(snowflake, query):
    """None of these is a ``pg_catalog`` name, and all of them parse perfectly cleanly."""
    with pytest.raises(HTTPException) as error:
        validate_query(query)
    assert error.value.status_code == 400


@pytest.mark.parametrize(
    "query",
    [
        pytest.param("SELECT AI_AGG(person_source_value, 'summarise') FROM omop.person", id="ai-agg"),
        pytest.param("SELECT AI_SUMMARIZE_AGG(person_source_value) FROM omop.person", id="ai-summarize-agg"),
        pytest.param("SELECT AI_CLASSIFY(person_source_value, ARRAY['a', 'b']) FROM omop.person", id="ai-classify"),
        pytest.param("SELECT AI_EMBED('model', person_source_value) FROM omop.person", id="ai-embed"),
        pytest.param("SELECT AI_SIMILARITY(person_source_value, 'x') FROM omop.person", id="ai-similarity"),
        pytest.param("SELECT AI_COMPLETE('model', person_source_value) FROM omop.person", id="ai-complete"),
        pytest.param("SELECT AI_SENTIMENT(person_source_value) FROM omop.person", id="ai-sentiment"),
        pytest.param(
            "SELECT SNOWFLAKE.CORTEX.COMPLETE('model', person_source_value) FROM omop.person", id="cortex-complete"
        ),
        pytest.param(
            "SELECT SNOWFLAKE.CORTEX.TRANSLATE(person_source_value, 'en', 'fr') FROM omop.person",
            id="cortex-name-sqlglot-types",
        ),
        pytest.param(
            "SELECT person_id FROM omop.person WHERE AI_SIMILARITY(person_source_value, 'x') > 0.5", id="in-where"
        ),
    ],
)
def test_model_functions_are_refused_on_snowflake(snowflake, query):
    """Patient values must not reach an LLM function, whether sqlglot types the call or not."""
    with pytest.raises(HTTPException, match="is not an allowed function"):
        validate_query(query)


@pytest.mark.parametrize(
    "query",
    [
        pytest.param('SELECT * FROM "flip_trust_gstt".omop.person', id="quoted-lower-case-database"),
        pytest.param('SELECT * FROM "Flip_Trust_Gstt".omop.person', id="quoted-mixed-case-database"),
        pytest.param('SELECT * FROM "omop".person', id="quoted-lower-case-schema"),
        pytest.param('SELECT * FROM FLIP_TRUST_GSTT."omop".person', id="own-database-quoted-lower-case-schema"),
    ],
)
def test_a_quoted_name_snowflake_resolves_elsewhere_is_refused(snowflake, query):
    """Snowflake keeps a quoted name exact, so ``"omop"`` is a different schema from ``OMOP``."""
    with pytest.raises(HTTPException, match="Cross-database|is not accessible"):
        validate_query(query)


@pytest.mark.parametrize(
    ("query", "emitted"),
    [
        pytest.param('SELECT * FROM "OMOP".person', "SELECT * FROM OMOP.person", id="quoted-schema"),
        pytest.param(
            'SELECT * FROM "FLIP_TRUST_GSTT"."OMOP".person',
            'SELECT * FROM "FLIP_TRUST_GSTT".OMOP.person',
            id="quoted-database-and-schema",
        ),
        pytest.param(
            "SELECT * FROM Flip_Trust_Gstt.Omop.person",
            "SELECT * FROM flip_trust_gstt.OMOP.person",
            id="unquoted-any-case",
        ),
    ],
)
def test_the_names_snowflake_resolves_to_the_omop_schema_are_accepted(snowflake, query, emitted):
    """Unquoted folds to upper case; a quoted name must equal the real upper-case one."""
    assert validate_query(query) == emitted


# ── The OMOP schema's real name is the trust's setting ───────────────────────────────


@pytest.mark.parametrize(
    ("query", "emitted"),
    [
        pytest.param("SELECT person_id FROM omop.person", "SELECT person_id FROM CDM.person", id="qualified"),
        pytest.param("SELECT person_id FROM person", "SELECT person_id FROM FLIP_TRUST_GSTT.CDM.person", id="pinned"),
        pytest.param(
            "SELECT omop.person.person_id FROM omop.person",
            "SELECT CDM.person.person_id FROM CDM.person",
            id="column-reference",
        ),
    ],
)
def test_cohort_sql_names_omop_and_reaches_the_configured_snowflake_schema(query, emitted):
    """The hub's one query string calls the schema ``omop``; the trust emits its real name."""
    with patch.object(cohort_service, "get_backend", return_value=make_snowflake(schema_name="CDM")):
        assert validate_query(query) == emitted


def test_the_real_schema_name_is_not_an_alias_for_omop():
    """One logical name, the same on every trust: a query naming the real schema is refused."""
    with (
        patch.object(cohort_service, "get_backend", return_value=make_snowflake(schema_name="CDM")),
        pytest.raises(HTTPException, match="is not accessible"),
    ):
        validate_query("SELECT person_id FROM CDM.person")


def test_postgres_emits_and_rechecks_the_configured_schema():
    """pglast's read-back holds the emitted text to the configured schema, not to ``omop``."""
    backend = PostgresOmopBackend(schema_name="cdm")
    with patch.object(cohort_service, "get_backend", return_value=backend):
        assert validate_query("SELECT person_id FROM omop.person") == "SELECT person_id FROM cdm.person"
    assert backend.reject_statement("SELECT person_id FROM omop.person") is not None


def test_flips_own_sql_reaches_the_configured_schema():
    with patch.object(cohort_service, "get_backend", return_value=make_snowflake(schema_name="CDM")):
        sql = cohort_service._omop_sql("SELECT 1 FROM omop.person p JOIN omop.concept c ON c.concept_id = p.x").text

    assert sql == "SELECT 1 FROM CDM.person p JOIN CDM.concept c ON c.concept_id = p.x"


def test_postgres_keeps_a_quoted_upper_case_schema_distinct():
    with patch.object(cohort_service, "get_backend", return_value=PostgresOmopBackend()):
        with pytest.raises(HTTPException, match="is not accessible"):
            validate_query('SELECT * FROM "OMOP".person')


@pytest.mark.parametrize(
    "query",
    [
        pytest.param("SELECT * FROM @mystage", id="stage"),
        pytest.param("SELECT * FROM omop.@mystage", id="schema-qualified-stage"),
        pytest.param("SELECT $1 FROM @~", id="user-stage"),
        pytest.param("SELECT * FROM @mystage AS t", id="aliased-stage"),
    ],
)
def test_a_stage_reference_is_refused(snowflake, query):
    """``FROM @stage`` reads staged files, not a table."""
    with pytest.raises(HTTPException, match="Stage references are not allowed"):
        validate_query(query)


def test_flatten_is_not_an_allowed_table_function_on_snowflake(snowflake):
    """Parsed as PostgreSQL it would be emitted as ARRAY_FLATTEN, which is not a table function."""
    with pytest.raises(HTTPException, match="is not an allowed table-valued function"):
        validate_query("SELECT * FROM flatten(x)")


def test_unnest_is_emitted_as_snowflakes_flatten(snowflake):
    """The portable spelling: authored as PostgreSQL ``unnest``, emitted as ``TABLE(FLATTEN(...))``."""
    emitted = validate_query("SELECT * FROM unnest(ARRAY[1, 2]) AS t(x)")

    assert "TABLE(FLATTEN(INPUT => [1, 2]))" in emitted


def test_the_postgres_allowlist_is_not_reused_on_snowflake(snowflake):
    """``age()`` does not exist on Snowflake, so admitting it would trade a 400 for a runtime error."""
    with pytest.raises(HTTPException, match="is not an allowed function"):
        validate_query("SELECT AGE(CURRENT_DATE, p.birth_datetime) FROM omop.person p")


def test_postgres_still_allows_age():
    with patch.object(cohort_service, "get_backend", return_value=PostgresOmopBackend()):
        assert "AGE(" in validate_query("SELECT AGE(CURRENT_DATE, p.birth_datetime) FROM omop.person p").upper()


def test_a_snowflake_cross_database_reference_is_refused(snowflake):
    """Pinned, not rejected: this trust's own database is fine, any other database is not."""
    with pytest.raises(HTTPException, match="Cross-database"):
        validate_query("SELECT * FROM OTHER_TRUST.omop.person")


def test_this_trusts_own_database_may_be_named(snowflake):
    emitted = validate_query("SELECT person_id FROM FLIP_TRUST_GSTT.omop.person")

    assert "FLIP_TRUST_GSTT" in emitted.upper()


def test_postgres_rejects_every_three_part_reference():
    with patch.object(cohort_service, "get_backend", return_value=PostgresOmopBackend()):
        with pytest.raises(HTTPException, match="Cross-database"):
            validate_query("SELECT * FROM otherdb.omop.person")


# ── What get_records hands back ──────────────────────────────────────────────────────


def test_get_records_lower_cases_snowflake_columns(snowflake):
    """``routers/cohort.py`` does ``df[\"accession_id\"]`` outside any try block, and the
    tutorial transform chains index in lower case too — so the fold happens before anything
    downstream, including the cache, sees the frame."""
    frame = pd.DataFrame({"PERSON_ID": [1, 2], "ACCESSION_ID": ["a", "b"]})
    with (
        patch.object(cohort_service, "get_engine", return_value=MagicMock()),
        patch("data_access_api.services.cohort._read_frame", return_value=frame),
    ):
        result = cohort_service.get_records("SELECT person_id, accession_id FROM omop.person", use_cache=False)

    assert list(result.columns) == ["person_id", "accession_id"]


def test_get_records_reports_a_missing_snowflake_object_as_a_named_400(snowflake):
    """The diagnostic must not degrade to an opaque 500 merely because there is no psycopg2."""
    error = MagicMock()
    error.errno = 2003
    error.__str__ = lambda self: "Object 'OMOP.PERSONN' does not exist or not authorized."
    with (
        patch.object(cohort_service, "get_engine", return_value=MagicMock()),
        patch("data_access_api.services.cohort._read_frame", side_effect=DBAPIError("statement", "params", error)),
    ):
        with pytest.raises(HTTPException) as raised:
            cohort_service.get_records("SELECT * FROM omop.personn", use_cache=False)

    assert raised.value.status_code == 400
    assert "OMOP.PERSONN" in raised.value.detail
