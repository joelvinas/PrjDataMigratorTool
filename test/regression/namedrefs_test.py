"""Tests for namedrefs.py: how a field or table name is written inside a sentence, and how a page or report shows it. Fabricated names and IDs only; no server."""
import os, re, sys
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "src"))
import namedrefs as nr
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else x)

# ---- the plain text
check("a name with its ID is written [name] (ID)", nr.ref("Joinlist", "fldAAAAAAAAAAAAA1") == "[Joinlist] (fldAAAAAAAAAAAAA1)")
check("a name without a known ID is written [name]", nr.ref("Joinlist") == "[Joinlist]" and nr.ref("Joinlist", None) == "[Joinlist]")
check("a missing name falls back to the ID", nr.ref("", "tblAAAAAAAAAAAAA1") == "[tblAAAAAAAAAAAAA1]" and nr.ref(None) == "[?]")
check("several names are joined in the order given", nr.refs([("B", "fldB"), ("A", None)]) == "[B] (fldB), [A]")
check("codes are sorted, distinct, in parentheses with a leading space; none is nothing",
      nr.codes(["INVALID_DATA", "HTTP 400", "INVALID_DATA"]) == " (HTTP 400, INVALID_DATA)" and nr.codes([]) == "" and nr.codes(None) == "")

# ---- the HTML
s = "the reference field of link [Joinlist] (fldAAAAAAAAAAAAA1) was refused (HTTP 400, INVALID_DATA)"
h = nr.html(s)
check("a name with an ID becomes a closed <details> whose summary is the bracketed name",
      '<details class="ref"><summary>[Joinlist]</summary> (<span class="refid">fldAAAAAAAAAAAAA1</span>)</details>' in h, h)
check("the parentheses around the ID stay outside the selectable span", '(<span class="refid">' in h and "</span>)" in h, h)
check("codes are shown in code style", '(<code class="errcode">HTTP 400</code>, <code class="errcode">INVALID_DATA</code>)' in h, h)
check("a name without an ID is bold, with nothing to open", nr.html("waits for [Customers]") == 'waits for <b class="ref">[Customers]</b>')
check("a name and its ID are escaped", "&lt;b&gt;" in nr.html("[<b>] (fldX1)") and "<b>]" not in nr.html("[<b>] (fldX1)"))
check("the words around a name are escaped", nr.html("a < b [N]") == 'a &lt; b <b class="ref">[N]</b>')
check("a name may hold one pair of brackets", '<summary>[Notes [old]]</summary>' in nr.html("[Notes [old]] (fldN1)"), nr.html("[Notes [old]] (fldN1)"))
check("a plain word in parentheses is not a code", nr.html("in the stage (UAT) and (CSV)") == "in the stage (UAT) and (CSV)")
check("something in parentheses that is not an Airtable ID is not folded away", nr.html("[Orders] (12 records)") == '<b class="ref">[Orders]</b> (12 records)')
check("no codes when asked", "<code" not in nr.html(s, codes_too=False))
check("text with no names is only escaped", nr.html("plain & simple") == "plain &amp; simple" and nr.html(None) == "")

# ---- the page uses the same patterns (web/js/common.js)
js = open(os.path.join(ROOT, "web", "js", "common.js"), encoding="utf-8").read()
def js_const(name):
    m = re.search(r'const %s = "((?:[^"\\]|\\.)*)";' % name, js)
    return m.group(1).encode().decode("unicode_escape") if m else None
check("the page and the server agree on what an Airtable ID is", js_const("REF_ID") == nr.ID, js_const("REF_ID"))
check("the page and the server agree on what a code is", js_const("CODE_ONE") == nr._ONE, js_const("CODE_ONE"))
m = re.search(r'const REF_RE = new RegExp\("((?:[^"\\]|\\.)*)" \+ REF_ID \+ "((?:[^"\\]|\\.)*)"', js)
check("the page and the server agree on what a name is",
      m and (m.group(1).encode().decode("unicode_escape") + nr.ID + m.group(2).encode().decode("unicode_escape")) == nr.REF.pattern, m and m.groups())
css = open(os.path.join(ROOT, "web", "css", "style.css"), encoding="utf-8").read()
check("the page styles hide the ID until the name is clicked and let one click select it", "details.ref > summary" in css and "user-select: all" in css)
check("a downloaded report carries the same rules", "details.ref" in nr.CSS and "user-select:all" in nr.CSS)

print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
