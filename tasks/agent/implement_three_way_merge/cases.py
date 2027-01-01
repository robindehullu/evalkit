"""The hidden tests: CASES holds (name, code), and PRE runs before the code of each."""

PRE = "from merge3 import merge3\n"
CASES = [
 ("no changes", 'assert merge3(list("abc"),list("abc"),list("abc"))==(list("abc"),False)'),
 ("empty inputs", 'assert merge3([],[],[])==([],False)'),
 ("ours only", 'assert merge3(list("abc"),list("aXc"),list("abc"))==(list("aXc"),False)'),
 ("theirs only", 'assert merge3(list("abc"),list("abc"),list("aXc"))==(list("aXc"),False)'),
 ("two separate edits", 'assert merge3(list("abcde"),list("Abcde"),list("abcdE"))==(list("AbcdE"),False)'),
 ("identical edit once", 'assert merge3(list("abc"),list("aXc"),list("aXc"))==(list("aXc"),False)'),
 ("conflict markers", 'assert merge3(list("abc"),list("aXc"),list("aYc"))==(["a","<<<<<<< ours","X","=======","Y",">>>>>>> theirs","c"],True)'),
 ("insert one side", 'assert merge3(list("ab"),list("aXb"),list("ab"))==(list("aXb"),False)'),
 ("delete one side", 'assert merge3(list("abc"),list("ac"),list("abc"))==(list("ac"),False)'),
 ("delete vs edit conflicts", 'r,c=merge3(list("abc"),list("ac"),list("aXc"))\nassert c is True\nassert r==["a","<<<<<<< ours","=======","X",">>>>>>> theirs","c"]'),
 ("both insert at end differently", 'r,c=merge3(["a"],["a","x"],["a","y"])\nassert c is True\nassert r==["a","<<<<<<< ours","x","=======","y",">>>>>>> theirs"]'),
 ("edit at start and insert at end", 'assert merge3(list("abc"),list("Xbc"),list("abcY"))==(list("XbcY"),False)'),
 ("two conflicts with clean middle", 'r,c=merge3(list("abcde"),list("Xbcde"[:1])+list("bcQe"),list("Ybcde"[:1])+list("bcRe"))\nassert c is True\nassert r.count("<<<<<<< ours")==2\nassert r[r.index(">>>>>>> theirs")+1:r.index(">>>>>>> theirs")+3]==["b","c"]'),
 ("repeated lines", 'assert merge3(["a","a","a"],["a","a","a","b"],["c","a","a","a"])==(["c","a","a","a","b"],False)'),
 ("clean merge leaves no markers", 'r,c=merge3(list("abcdef"),list("aXcdef"),list("abcdeY"))\nassert not c;assert not any(x.startswith("<<<") for x in r)'),
]
