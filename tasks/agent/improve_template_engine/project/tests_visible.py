from template import render
assert render("Hi {{ name }}", {"name": "Bo"}) == "Hi Bo"
assert render("{% for x in xs %}{{ x }},{% endfor %}", {"xs": [1, 2]}) == "1,2,"
assert render("{% if a %}y{% else %}n{% endif %}", {"a": 0}) == "n"
assert render("{{ u.name|upper }}", {"u": {"name": "bo"}}) == "BO"
print("visible tests passed")
