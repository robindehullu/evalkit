"""The hidden tests: CASES holds (name, code), and PRE runs before the code of each."""

PRE = "from template import render\n"
CASES = [
 ("basics kept", 'assert render("Hi {{ name }}",{"name":"Bo"})=="Hi Bo"'),
 ("missing renders empty", 'assert render("[{{ x }}]",{})=="[]"'),
 ("else branch", 'assert render("{% if a %}y{% else %}n{% endif %}",{"a":0})=="n"\nassert render("{% if a %}y{% else %}n{% endif %}",{"a":1})=="y"'),
 ("nested if with else", 'assert render("{% if a %}{% if b %}1{% else %}2{% endif %}{% else %}3{% endif %}",{"a":1,"b":0})=="2"'),
 ("false branch not evaluated", 'assert render("{% if a %}{{ x|upper }}{% endif %}z",{"a":0,"x":"q"})=="z"'),
 ("loop variable does not leak", 'c={"x":"outer","xs":[1,2]}\nassert render("{% for x in xs %}{{ x }}{% endfor %}{{ x }}",c)=="12outer"\nassert c["x"]=="outer"'),
 ("nested loops", 'assert render("{% for r in rows %}{% for c in r %}{{ c }}{% endfor %};{% endfor %}",{"rows":[[1,2],[3]]})=="12;3;"'),
 ("inner loop same name", 'assert render("{% for x in a %}{% for x in b %}{{ x }}{% endfor %}{{ x }}{% endfor %}",{"a":[1],"b":[2,3]})=="231"'),
 ("loop over empty with if", 'assert render("{% for x in xs %}{% if x %}{{ x }}{% endif %}{% endfor %}.",{"xs":[0,1]})=="1."'),
 ("dotted lookup", 'assert render("{{ u.a.b }}",{"u":{"a":{"b":7}}})=="7"\nassert render("[{{ u.z }}]",{"u":{}})=="[]"'),
 ("dotted in if and for", 'assert render("{% if u.ok %}{% for i in u.xs %}{{ i }}{% endfor %}{% endif %}",{"u":{"ok":1,"xs":[1,2]}})=="12"'),
 ("upper and lower", 'assert render("{{ a|upper }}{{ a|lower }}",{"a":"Xy"})=="XYxy"'),
 ("chained filters", 'assert render("{{ a|lower|upper }}",{"a":"x"})=="X"'),
 ("default filter", 'assert render("{{ a|default:\\"none\\" }}",{})=="none"\nassert render("{{ a|default:\\"none\\" }}",{"a":"v"})=="v"'),
 ("default then upper", 'assert render("{{ a|default:\\"n\\"|upper }}",{})=="N"'),
 ("default keeps zero", 'assert render("{{ a|default:\\"n\\" }}",{"a":0})=="0"'),
 ("html escaped by default", 'assert render("{{ a }}",{"a":"<b>"})=="&lt;b&gt;"'),
 ("safe disables escaping", 'assert render("{{ a|safe }}",{"a":"<b>"})=="<b>"'),
 ("length filter", 'assert render("{{ a|length }}",{"a":[1,2,3]})=="3"'),
 ("loop metadata", 'assert render("{% for x in xs %}{{ x }}{% if loop.last %}.{% else %},{% endif %}{% endfor %}",{"xs":[1,2,3]})=="1,2,3."'),
 ("unclosed block raises", 'try:\n    render("{% if a %}x",{"a":1})\n    raise AssertionError("should raise")\nexcept SyntaxError: pass'),
 ("unknown filter raises", 'try:\n    render("{{ a|nope }}",{"a":1})\n    raise AssertionError("should raise")\nexcept SyntaxError: pass'),
]
