# mini SQL engine

`run(query, tables)` runs one SELECT statement against `tables`, a dict that maps table names to lists of row dicts, and returns a list of dicts, one per result row, with keys in select-list order. Results must match what SQLite returns for the same query on tables holding the same rows. A key missing from a row is NULL, and Python None is NULL.

Grammar (keywords are case-insensitive):

    SELECT [DISTINCT] select_list FROM table [alias] { [LEFT] JOIN table [alias] ON expr }
      [WHERE expr] [GROUP BY expr, ...] [HAVING expr]
      [ORDER BY expr [ASC|DESC], ...] [LIMIT n [OFFSET m]]

    select_list:  *  |  item, ...        item:  expr [AS name]

- Columns may be qualified as `table.col` or `alias.col`. An unqualified name refers to the only table in the query that has that column. A table's columns are all keys that appear in any of its rows.
- Output names: an aliased item uses its alias, and a plain or qualified column uses the bare column name. Other expressions are always given an alias. `SELECT *` (used without joins) returns the table's columns in the order they first appear in its rows.
- Expressions: ints and decimals such as 2.5, 'strings', columns, NULL, parentheses, unary minus, `* /`, `+ -`, comparisons `= != <> < > <= >=`, `IS NULL`, `IS NOT NULL`, `[NOT] IN (literal, ...)`, `NOT`, `AND` and `OR`. Precedence from lowest: OR, AND, NOT, comparisons/IS/IN, `+ -`, `* /`, unary minus.
- Numbers: int with int gives an int, and any float operand gives a float. `/` on two ints is integer division truncating toward zero (`-7 / 2` is -3). Division by zero gives NULL.
- NULL: arithmetic or a comparison involving NULL gives NULL. AND, OR and NOT use three-valued logic. WHERE, HAVING and ON keep a row only when the condition is true, not NULL.
- Aggregates: `COUNT(*)`, `COUNT(expr)`, `COUNT(DISTINCT expr)`, `SUM`, `MIN`, `MAX`, `AVG`. They skip NULLs. SUM, MIN, MAX and AVG of no values are NULL, and COUNT is then 0. AVG always gives a float. A query with aggregates and no GROUP BY returns exactly one row, even when no rows match. GROUP BY puts all NULLs in one group. HAVING and ORDER BY may use aggregates, including ones that are not selected.
- `JOIN` is an inner join. `LEFT JOIN` keeps each left row that has no match once, with NULL for the right table's columns.
- ORDER BY may use output aliases, columns or expressions. NULL sorts before every other value: first when ascending, last when descending. Without ORDER BY the row order does not matter.
- DISTINCT removes duplicate result rows. LIMIT n keeps the first n rows, and OFFSET m first skips m rows.
- A malformed query raises SyntaxError.
