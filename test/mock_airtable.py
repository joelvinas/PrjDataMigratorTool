#!/usr/bin/env python3
"""
Tiny stand-in for the Airtable API, for testing the control plane without touching real data.
Standard library only.

  python test/mock_airtable.py            (listens on 127.0.0.1:9100)

Then start the app against it:
  Mac/Linux:   AIRTABLE_API_BASE=http://127.0.0.1:9100 AT_BACKOFF_BASE=0.2 python src/server.py
  Windows cmd: set AIRTABLE_API_BASE=http://127.0.0.1:9100 && set AT_BACKOFF_BASE=0.2 && python src/server.py

Behaviour:
  * GET /v0/meta/bases/<base>/tables  serves test/sample_schema.json (base appSampleBase001)
    or test/sample_schema_errors.json (base appSampleBase002)
  * GET /v0/<base>/<table>            serves generated records, 100 per page, with offset tokens
  * table tblFlaky0000001             answers 429 (with Retry-After: 1) twice, then succeeds
  * table tblForbidden0001            always answers 403
  * any token other than the one in MOCK_TOKEN (default "patMOCK.0000000000000000000000") gets 401
"""
import json
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
TOKEN = os.environ.get("MOCK_TOKEN", "patMOCK.0000000000000000000000")
SCHEMAS = {"appSampleBase001": "sample_schema.json", "appSampleBase002": "sample_schema_errors.json"}
ROWS = {"tblCustomers0001": 250, "tblOrders000001": 120, "tblProducts0001": 30, "tblOrderItems001": 301,
        "tblDepartments01": 5, "tblEmployees0001": 40, "tblArticles0001": 12, "tblTags00000001": 8,
        "tblFlaky0000001": 150, "tblWideCard00001": 1000}
flaky_hits = {"n": 0}


def load(base):
    with open(os.path.join(HERE, SCHEMAS[base]), encoding="utf-8") as f:
        return json.load(f)


FILES = os.environ.get("MOCK_FILES") == "1"
PUBLIC = os.environ.get("MOCK_PUBLIC", "http://127.0.0.1:%s" % os.environ.get("MOCK_PORT", "9100"))
file_hits = {}
fault = {"records": 0, "files": {}}   # test hooks: /_fault?records=<status> fails every filtered list; /_fault?file=<id>&status=<n>[&times=<k>] fails one file (k times, or always)
batch_calls = {"n": 0}


def file_body(aid):
    return (("bytes-of-%s;" % aid) * (1 + len(aid) * 40)).encode()


def make_record(table, i):
    """Deterministic fake record. Empty values are omitted, like Airtable does."""
    fields = {}
    for f in table["fields"]:
        fid, t = f["id"], f["type"]
        if t == "checkbox":
            if i % 3 == 0:
                fields[fid] = True            # unchecked boxes are omitted by Airtable
        elif t == "multipleAttachments":
            if FILES and i % 4 == 0:
                # real downloadable files (MOCK_FILES=1): two per record, unique IDs, odd filenames
                names = [("photo-%d.JPG" % i, "image/jpeg"), (".jfif", "image/jpeg"), ("noext", "application/pdf"),
                         ("Report %d.final.PDF" % i, "application/pdf")]
                fields[fid] = []
                for j in range(2):
                    nm, mt = names[(i // 4 + j) % 4]
                    aid = "attR%dA%d" % (i, j)
                    fields[fid].append({"id": aid, "filename": nm, "type": mt, "size": len(file_body(aid)),
                                        "url": "%s/files/%s" % (PUBLIC.rstrip("/"), aid)})
            elif i % 4 == 0:
                fields[fid] = [{"id": "att%d" % (i % 7), "url": "https://example.invalid/x", "filename": "f.png"}]
        elif t == "multipleRecordLinks":
            if i % 2 == 0:
                fields[fid] = ["rec%05d" % (i % 10)]
            elif i % 5 == 1:
                fields[fid] = []              # an empty array, counted as null
        elif t in ("number", "currency", "autoNumber"):
            fields[fid] = 0 if i % 5 == 0 else i % 17   # zero is a real value
        elif f["name"] == "Unique Key":
            fields[fid] = "key-%d" % i                  # every value distinct
        elif f["name"] == "Bucket":
            fields[fid] = "b%d" % (i % 4)
        elif t == "email":
            if i % 10 != 0:
                fields[fid] = "user%d@example.com" % (i % 50)
        else:
            if i % 6 == 1:
                fields[fid] = ""              # empty string, counted as null
            elif i % 6 != 2:
                fields[fid] = "%s %d" % (f["name"], i % 20)
    return {"id": "rec%05d" % i, "createdTime": "2026-01-01T00:00:00.000Z", "fields": fields}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, status, obj, headers=None):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/files/"):
            aid = self.path.split("/files/", 1)[1].split("?")[0]
            file_hits[aid] = file_hits.get(aid, 0) + 1
            if self.headers.get("Authorization"):      # the real file host must never receive the token
                return self._json(400, {"error": "token leaked to file host"})
            if aid == "attR8A1":                        # simulates an expired link
                return self._json(410, {"error": "expired"})
            fl = fault["files"].get(aid)
            if fl and fl[0] and (fl[1] is None or fl[1] > 0):
                if fl[1] is not None:
                    fl[1] -= 1
                return self._json(fl[0], {"error": "fault"})
            if os.environ.get("MOCK_FILE_DELAY"):
                time.sleep(float(os.environ["MOCK_FILE_DELAY"]))
            data = file_body(aid)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path == "/_file_hits":
            return self._json(200, file_hits)
        if self.path.startswith("/_fault"):
            fq = parse_qs(urlparse(self.path).query)
            if "records" in fq:
                fault["records"] = int(fq["records"][0])
            if "file" in fq:
                fault["files"][fq["file"][0]] = [int(fq.get("status", ["0"])[0]), int(fq.get("times", ["0"])[0]) or None]
            return self._json(200, fault)
        if self.headers.get("Authorization") != "Bearer " + TOKEN:
            return self._json(401, {"error": {"type": "AUTHENTICATION_REQUIRED", "message": "Authentication required"}})
        u = urlparse(self.path)
        parts = [p for p in u.path.split("/") if p]
        q = parse_qs(u.query)
        if len(parts) == 5 and parts[:3] == ["v0", "meta", "bases"] and parts[4] == "tables":
            if parts[3] not in SCHEMAS:
                return self._json(404, {"error": {"type": "NOT_FOUND", "message": "Could not find base"}})
            doc = load(parts[3])
            if q.get("include") != ["visibleFieldIds"]:   # like the real API: visible fields only when asked for
                doc = json.loads(json.dumps(doc))
                for t in doc["tables"]:
                    for v in t.get("views", []):
                        v.pop("visibleFieldIds", None)
            return self._json(200, doc)
        if len(parts) == 3 and parts[0] == "v0" and parts[1] in SCHEMAS:
            base, tid = parts[1], parts[2]
            table = next((t for t in load(base)["tables"] if t["id"] == tid), None)
            if not table:
                return self._json(404, {"error": {"type": "TABLE_NOT_FOUND", "message": "Table not found"}})
            if tid == "tblForbidden0001":
                return self._json(403, {"error": {"type": "INVALID_PERMISSIONS_OR_MODEL_NOT_FOUND", "message": "Invalid permissions"}})
            if tid == "tblFlaky0000001" and flaky_hits["n"] < 2:
                flaky_hits["n"] += 1
                return self._json(429, {"error": {"type": "RATE_LIMIT_REACHED", "message": "Too many requests"}}, {"Retry-After": "1"})
            if q.get("returnFieldsByFieldId") != ["true"]:
                return self._json(422, {"error": {"type": "INVALID_REQUEST_UNKNOWN", "message": "returnFieldsByFieldId must be true in this mock"}})
            total = ROWS.get(tid, 10)
            if q.get("filterByFormula"):                  # a list of the records named in OR(RECORD_ID()="rec..",...): fresh file links
                if fault["records"]:
                    return self._json(fault["records"], {"error": {"type": "LIST_RECORDS_ITERATOR_NOT_AVAILABLE", "message": "fault"}})
                batch_calls["n"] += 1
                ids = re.findall(r"rec\d{5}", q["filterByFormula"][0])
                return self._json(200, {"records": [make_record(table, int(x[3:])) for x in ids if int(x[3:]) < total]})
            start = int(q.get("offset", ["0"])[0].replace("itr", "") or 0)
            size = int(q.get("pageSize", ["100"])[0])
            end = min(start + size, total)
            out = {"records": [make_record(table, i) for i in range(start, end)]}
            if end < total:
                out["offset"] = "itr%d" % end
            return self._json(200, out)
        return self._json(404, {"error": "NOT_FOUND"})


if __name__ == "__main__":
    port = int(os.environ.get("MOCK_PORT", "9100"))
    print("Mock Airtable on http://127.0.0.1:%d (token: %s)" % (port, TOKEN))
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
