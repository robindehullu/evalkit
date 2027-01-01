# sheet

A small spreadsheet engine. `Sheet()` holds cells addressed like `A1` or `AB12`: column letters A to Z, then AA, AB and so on (as in Excel), and row numbers from 1. Cell references and function names are written in upper case.

`set(ref, value)` stores a value: an int or float, a text string, a formula (a string starting with `=`), or None to clear the cell. `get(ref)` returns the cell's current value: None for an empty cell, the stored number or text, or, for a formula, its result. Results always reflect the current contents of every cell. Errors are returned as one of these strings, never raised: `#DIV/0!`, `#VALUE!`, `#CYCLE!`, `#NAME?`, `#PARSE!`.

## Formula syntax

From lowest to highest precedence:

1. At most one comparison: `=`, `<>`, `<`, `>`, `<=`, `>=` (so `1<2<3` is `#PARSE!`). A comparison gives the int 1 or 0.
2. `+` and `-`, left to right.
3. `*` and `/`, left to right.
4. Unary `-` and `+`.
5. `^`, right to left, binding tighter than a unary minus on its left: `-2^2` is -4, `2^3^2` is 512 and `2^-1` is 0.5.
6. Numbers (`3`, `2.5`, `.5`), text in double quotes, cell references, ranges such as `A1:B3` or `B3:A1` (only as function arguments; anywhere else a range is `#VALUE!`), function calls and parentheses.

Anything that does not parse is `#PARSE!`.

## Values

- Arithmetic follows Python: `+`, `-`, `*` and `^` keep ints as ints where Python does; `/` is true division and always gives a float. Division by zero, and 0 raised to a negative power, give `#DIV/0!`. A result of an arithmetic operator that is not a real number, or whose magnitude exceeds 1e100, is `#VALUE!`.
- An empty cell counts as 0 in arithmetic, and a formula whose result is an empty cell gives 0.
- Text in arithmetic is `#VALUE!`.
- Comparisons: numbers compare numerically and text compares by Python string order (case-sensitive). An empty cell compares as 0 against a number or another empty cell, and as "" against text. Comparing a number with text gives 0 for `=`, 1 for `<>` and `#VALUE!` for the others.
- Errors propagate: an operation or function whose inputs include an error gives the first error, reading left to right (ranges row by row, left to right within a row). Operands after the first error are not evaluated.

## Functions

Any other name is `#NAME?`; a wrong number of arguments is `#VALUE!`.

- `SUM`, `MIN`, `MAX`, `AVERAGE` and `COUNT` take any number of arguments: ranges, cell references and other expressions. Within ranges and references, numbers are used and empty and text cells are skipped. Any other argument must give a number: text is `#VALUE!` and an empty result is skipped. `SUM`, `MIN` and `MAX` of nothing are 0, `AVERAGE` of nothing is `#DIV/0!`, and `AVERAGE` is always a float. `COUNT` counts the numbers.
- `IF(cond, a, b)`: cond must be a number (empty counts as 0, text is `#VALUE!`); non-zero is true. Only the chosen branch is evaluated, so an error or a cycle in the other branch does not matter.
- `ABS(x)`.

## Cycles

A formula that needs its own value, directly or through other cells, is `#CYCLE!`, and so is any formula that needs a `#CYCLE!` cell. Once the cycle is broken, the cells compute normally again.
