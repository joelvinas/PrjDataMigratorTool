"""How a field or table name is written inside a sentence, everywhere in the app (owner, 29 November 2026).

A name in a sentence (a message, reason, cause, advice, error or report line) is written in square brackets, so it stands apart from the words around it:
`[Joinlist]`. When its Airtable ID is known, the ID follows in parentheses: `[Joinlist] (fldAbc123)`. That plain text is what goes into the database, logs, CSVs
and error messages. A page or HTML report shows the same text through one renderer (`html` here, `richText` in web/js/common.js): the name in bold, and the ID
hidden until the name is clicked, then selectable in one click for copying. Codes (HTTP status, error codes) go in parentheses, `(HTTP 400, INVALID_DATA)`,
never in square brackets, so they cannot be mistaken for a name; a page shows them in code style.

A grid cell that holds only a name (a Table or Field column) is not a sentence and is not bracketed. Plain deterministic code, standard library only."""
import html as _html
import re

# An Airtable table or field ID: the only IDs the renderer folds away. Anything else in parentheses (a code, a count) is left as written.
ID = r"(?:tbl|fld)[A-Za-z0-9]+"
# A name, allowing one level of square brackets inside it ("Notes [old]"), then the optional ID.
REF = re.compile(r"\[([^\[\]]*(?:\[[^\[\]]*\][^\[\]]*)*)\](?: \((" + ID + r")\))?")
# A list of codes in parentheses: HTTP statuses and upper-case codes with an underscore (INVALID_DATA). A plain word such as (UAT) or (CSV) is not a code.
_ONE = r"(?:HTTP \d{3}|[A-Z][A-Z0-9.-]*_[A-Z0-9_.-]{1,58})"
CODE = re.compile(r"\((" + _ONE + r"(?:, " + _ONE + r")*)\)")

# The styles a downloaded HTML report adds so its names look and behave as they do on the pages (web/css/style.css has the same rules).
CSS = ("details.ref,details.ref>summary{display:inline}details.ref>summary{cursor:pointer;font-weight:700;list-style:none}"
       "details.ref>summary::-webkit-details-marker{display:none}details.ref>summary::marker{content:''}"
       ".refid{font-family:Consolas,monospace;user-select:all;-webkit-user-select:all}code.errcode{font-family:Consolas,monospace;font-size:.92em}")


def ref(name, rid=None):
    """'[name]', or '[name] (ID)' when the ID is known. A missing name falls back to the ID itself."""
    name = "" if name is None else str(name)
    if not name:
        return "[%s]" % (rid or "?")
    return "[%s] (%s)" % (name, rid) if rid else "[%s]" % name


def refs(pairs):
    """'[A] (fld1), [B] (fld2)' for a list of (name, ID) pairs, in the order given."""
    return ", ".join(ref(n, i) for n, i in pairs)


def codes(items):
    """' (HTTP 400, INVALID_DATA)' with a leading space, or '' when there are none. Sorted and distinct."""
    items = sorted({str(c) for c in items or () if c})
    return " (%s)" % ", ".join(items) if items else ""


def html(text, codes_too=True):
    """The HTML of one sentence: escaped, each bracketed name in bold, its ID folded into a <details> that opens on a click. With codes_too, a parenthesised list
    of codes is shown in code style."""
    text = "" if text is None else str(text)
    out, at = [], 0
    for m in REF.finditer(text):
        out.append(_plain(text[at:m.start()], codes_too))
        name, rid = _html.escape(m.group(1)), m.group(2)
        if rid:
            out.append('<details class="ref"><summary>[%s]</summary> (<span class="refid">%s</span>)</details>' % (name, _html.escape(rid)))
        else:
            out.append('<b class="ref">[%s]</b>' % name)
        at = m.end()
    out.append(_plain(text[at:], codes_too))
    return "".join(out)


def _plain(s, codes_too):
    if not codes_too:
        return _html.escape(s)
    out, at = [], 0
    for m in CODE.finditer(s):
        out.append(_html.escape(s[at:m.start()]))
        out.append("(%s)" % ", ".join('<code class="errcode">%s</code>' % _html.escape(c) for c in m.group(1).split(", ")))
        at = m.end()
    out.append(_html.escape(s[at:]))
    return "".join(out)
