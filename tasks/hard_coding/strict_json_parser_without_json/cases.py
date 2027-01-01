"""The hidden tests: CASES holds (name, code), and PRE runs before the code of each."""

PRE = "from solution import *\n"
JSON_OK = ['1','-0','0.5','1e3','1E-2','-1.5e+2','"a"','""','"\\n\\t\\"\\\\\\/"','"\\u00e9"','"\\ud83d\\ude00"','true','false','null','[]','{}','[1,2,[3,[4]]]','{"a":{"b":[1,{"c":null}]}}',' \n\t[ 1 , 2 ]\r\n','{"a":1,"a":2}','"é"','[true,false,null]','{"":0}','1.0']
JSON_BAD = ['','   ','01','1.','.5','+1','1e','-','tru','truex','nul','NaN','Infinity','[1,]','[,1]','[1 2]','{"a":1,}','{a:1}','{"a"}','{"a":}','"abc','"\\x"','"\\u12"','"a\nb"','"a\tb"',"'a'",'[1]]','{}{}','[','{"a":1']
CASES = [(f"valid {i}", f"import json\nv=loads({d!r});w=json.loads({d!r})\nassert v==w and type(v)==type(w),v") for i, d in enumerate(JSON_OK)]
CASES += [(f"invalid {i}", f"try:\n    r=loads({d!r})\nexcept ValueError:\n    pass\nelse:\n    raise AssertionError('accepted {i}')") for i, d in enumerate(JSON_BAD)]
