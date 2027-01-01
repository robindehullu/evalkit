"""The hidden tests: CASES holds (name, code), and PRE runs before the code of each."""

PRE = 'from executor import run\nT = {"t":[{"a":1,"b":"x","c":5},{"a":2,"b":"y","c":5},{"a":3,"b":"x","c":1},{"a":4,"b":"z"}]}\ndef ids(r): return [x["a"] for x in r]\n'
CASES = [
 ("basic still works", 'assert ids(run("SELECT a FROM t WHERE b = \'x\'",T))==[1,3]'),
 ("AND binds tighter than OR", 'assert ids(run("SELECT a FROM t WHERE b = \'z\' OR b = \'x\' AND a > 1",T))==[3,4]'),
 ("OR then AND chain", 'assert ids(run("SELECT a FROM t WHERE a = 1 AND b = \'x\' OR a = 2 AND b = \'q\' OR a = 4",T))==[1,4]'),
 ("parentheses", 'assert ids(run("SELECT a FROM t WHERE (b = \'z\' OR b = \'x\') AND a > 1",T))==[3,4]'),
 ("nested parentheses", 'assert ids(run("SELECT a FROM t WHERE ((a = 1) OR (a = 2 AND (b = \'y\'))) AND c = 5",T))==[1,2]'),
 ("NOT", 'assert ids(run("SELECT a FROM t WHERE NOT b = \'x\'",T))==[2,4]'),
 ("NOT with parentheses", 'assert ids(run("SELECT a FROM t WHERE NOT (b = \'x\' OR a = 2)",T))==[4]'),
 ("ORDER BY default ascending", 'assert ids(run("SELECT a FROM t WHERE c > 0 ORDER BY c",T))==[3,1,2]'),
 ("ORDER BY DESC", 'assert ids(run("SELECT a FROM t ORDER BY a DESC",T))==[4,3,2,1]'),
 ("ORDER BY several columns", 'assert ids(run("SELECT a FROM t WHERE c > 0 ORDER BY c DESC, a DESC",T))==[2,1,3]'),
 ("ORDER BY puts missing last", 'assert ids(run("SELECT a FROM t ORDER BY c",T))==[3,1,2,4]'),
 ("ORDER BY column not selected", 'assert run("SELECT b FROM t WHERE c > 0 ORDER BY a DESC",T)==[{"b":"x"},{"b":"y"},{"b":"x"}]'),
 ("LIMIT", 'assert ids(run("SELECT a FROM t LIMIT 2",T))==[1,2]'),
 ("LIMIT after ORDER", 'assert ids(run("SELECT a FROM t ORDER BY a DESC LIMIT 2",T))==[4,3]'),
 ("syntax error raised", 'try:\n    run("SELECT a FROM t ORDER a",T)\n    raise AssertionError("should raise")\nexcept SyntaxError: pass'),
]
