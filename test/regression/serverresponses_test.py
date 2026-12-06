"""The server responses report (src/serverresponses.py): which replies are kept, what the HTTP layer hands over, and what the written report says. A fake opener stands in for
Planning and echoes fabricated values in its errors; a fabricated secret must never get through."""
import email, io, json, os, shutil, sys, tempfile, urllib.error
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "src"))
import loadconfig as lc, serverresponses as sr
from workfronthttp import Http, HttpError
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:600])

BULK = "/v2/record-types/RT1/records/bulk"
SENT = [{"recordTypeId": "RT1", "data": {"PK": "recAAA", "PN": "VALUE-ONE"}}, {"recordTypeId": "RT1", "data": {"PK": "recBBB", "PN": "VALUE-TWO"}}]
def kept(method, path, status, reply, sent=None, error=None):
    return sr.failed(method, path, status, reply if isinstance(reply, str) else json.dumps(reply), sent, error)
good = {"results": [{"requestIndex": 0, "id": "a"}, {"requestIndex": 1, "id": "b"}]}
check("a clean create is not kept", not kept("POST", BULK, 201, good, SENT) and not kept("GET", "/v2/x", 200, {"content": [{"id": "r"}]}) and not kept("PATCH", "/v2/records/1", 204, ""))
check("a refusal, a 207, no answer and an unreadable answer are kept", kept("POST", BULK, 400, "{}", SENT) and kept("POST", BULK, 207, good, SENT) and kept("GET", "/v2/x", None, "down") and kept("GET", "/v2/x", 200, "<html>", error="not JSON"))
check("a 2xx that reports a failed result, or cannot be matched to the records sent, is kept", kept("PATCH", BULK, 200, {"results": [{"requestIndex": 0, "status": "error"}]}, SENT)
      and kept("POST", BULK, 201, {"results": good["results"][:1]}, SENT) and kept("POST", BULK, 201, {"ok": True}, SENT) and kept("POST", BULK, 201, {"results": [{"requestIndex": 0}, {"requestIndex": 1}]}, SENT))

class Reply(io.BytesIO):
    def __init__(self, status, body):
        super(Reply, self).__init__(body); self.status, self.headers = status, {"Content-Type": "application/json", "X-Request-Id": "req-77"}
class Opener(object):
    def __init__(self): self.next = []
    def open(self, req, timeout=None):
        status, body = self.next.pop(0)
        if status is None:
            raise urllib.error.URLError("no route")
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "x", {"Content-Type": "application/json"}, io.BytesIO(body))
        return Reply(status, body)
class Creds(object):
    base_url, api_path, workspace_id, extra = "http://example.invalid", "", "ws1", {}
    def secret(self): return "SECRET-BEARER-123456"
    def authorization_header(self): return "Authorization", "Bearer " + self.secret()

op = Opener()
http = Http(Creds(), opener=op, sleep=lambda s: None)
cap = sr.Capture(lambda: "2026-01-01T10:00:00Z")
log = []
http.capture, http.recorder, http.record_text = cap, log.append, False
long_tail = "x" * 3000 + " END-OF-MESSAGE"
mixed = {"status": "partial", "results": [{"requestIndex": 0, "id": "new1"}, {"requestIndex": 1, "status": "error", "error": {"code": "INVALID_DATA", "message": "bad VALUE-TWO in PN " + long_tail}}],
         "errors": [{"code": "INVALID_DATA", "affectedIds": ["PN"]}]}
op.next = [(201, json.dumps(good).encode()), (207, json.dumps(mixed).encode())]
http.request("POST", BULK, SENT); http.request("POST", BULK, SENT)
check("only the failed reply is kept, with its request ID", len(cap.entries) == 1 and cap.entries[0]["status"] == 207 and cap.entries[0]["request_id"] == "req-77", cap.entries)
check("the call log is unchanged by capturing: no error text and no response text", all("response_text" not in e and "VALUE" not in json.dumps(e) for e in log), log)
for status, body in ((400, b'{"code":"BAD","message":"VALUE-ONE rejected; token SECRET-BEARER-123456"}'), (None, b""), (200, b"<html>VALUE-ONE</html>")):
    op.next = [(status, body)] * 4
    try:
        http.request("PATCH", "/v2/records/R9", {"data": {"PN": "VALUE-ONE"}})
    except HttpError:
        pass
check("a refusal, an unreachable server (each try) and a page that is not JSON are all kept", [e["status"] for e in cap.entries] == [207, 400, None, None, None, None, 200], [e["status"] for e in cap.entries])
check("the secret is removed from what is kept", "SECRET-BEARER" not in json.dumps([e["text"] for e in cap.entries]))
check("no logged call holds a value", "VALUE" not in json.dumps(log), log)

tmp = tempfile.mkdtemp(prefix="resp_")
head = {"title": "Git-R-Done", "base_id": "appResp", "table_id": "tR", "table_name": "Widgets", "stage": "dev", "workspace_id": "ws1", "started_at": "2026-01-01T10:00:00Z"}
def mh(html, title): return html.encode("utf-8")
name = sr.write(cap, tmp, head, "PK", {"PK": "AirtableRecordId", "PN": "Note Text"}, "recBBB", mh, "", "")
text = open(os.path.join(tmp, name), encoding="utf-8").read()
check("the report is named for the table and the time", name == "Git-R-Done-responses_appResp_tR_20260101-100000.mhtml", name)
check("it holds the server's whole answer, not an excerpt", "END-OF-MESSAGE" in text and "affectedIds" in text and "VALUE-TWO" in text and "HTTP 207" in text and "VALUE-ONE rejected" in text)
check("it names the refused record, the field set by an update, and the field IDs", "Refused: record recBBB (position 1" in text and "Updating the record recBBB. Field set: Note Text (PN)." in text and "recAAA, recBBB" in text)
check("it warns that it can hold values and cannot be made again", "can contain record values" in text and "cannot be made again" in text)
check("what was sent is not copied into it, and no secret is", "SECRET-BEARER" not in text and text.count("VALUE-ONE") == text.count("VALUE-ONE rejected") + text.count("&lt;html&gt;VALUE-ONE"))
check("the replies are dropped once written, so nothing can write it again", cap.entries == [] and sr.write(cap, tmp, head, "PK", {}, None, mh, "", "") is None)
shutil.rmtree(tmp, ignore_errors=True)
sys.exit(0 if ok else 1)
