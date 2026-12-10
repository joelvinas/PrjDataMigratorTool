"""Tests for the attachment download report: every problem kind, ordering, verify, that nothing sensitive is reported. Fabricated data; a throwaway folder."""
import hashlib, json, os, shutil, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "src"))
import attachreport as ar
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ok = True
def check(n, c, x=""):
    global ok; ok &= bool(c); print(("PASS " if c else "FAIL ") + n, "" if c else str(x)[:300])

D = tempfile.mkdtemp(prefix="attreport_")
try:
    B, T = "appFake0000000001", "tblFake0000000001"
    os.makedirs(os.path.join(D, B, "attachments"))
    def put(aid, data):
        rel = "attachments/%s.bin" % aid
        with open(os.path.join(D, B, rel), "wb") as f: f.write(data)
        return rel
    def entry(aid, data, rec="recA", **kw):
        rel = put(aid, data)
        e = {"record_id": rec, "field_id": "fldF", "attachment_id": aid, "filename": "secret-name.pdf", "type": "application/pdf", "size": len(data),
             "file": rel, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "status": "downloaded", "error": None}
        e.update(kw); return e
    good = entry("attGood", b"hello")
    cut = entry("attCut", b"abc", size=10, bytes=10)             # recorded as 10, only 3 on disk
    short = entry("attShort", b"abcd", size=9)                   # download recorded 4, Airtable said 9
    changed = entry("attChanged", b"same-size")
    with open(os.path.join(D, B, changed["file"]), "wb") as f: f.write(b"other-siz")   # same length, different bytes
    gone = entry("attGone", b"x"); os.remove(os.path.join(D, B, gone["file"]))
    escape = entry("attEscape", b"x", file="../outside.bin")
    failed = {"record_id": "recB", "field_id": "fldF", "attachment_id": "attFail", "filename": "secret-name.pdf", "type": "x", "size": 5, "file": None, "bytes": None, "sha256": None,
              "status": "failed", "error": "link expired or file no longer available (HTTP 410)"}
    unrecorded = dict(good, attachment_id="attBlank", sha256=None)
    dup = dict(failed, record_id="recC")                         # the same attachment on another record
    idx = {"format": ar.INDEX_FORMAT, "base_id": B, "table_id": T, "attachments": [good, cut, short, changed, gone, escape, failed, unrecorded, dup, "junk"]}
    json.dump(idx, open(os.path.join(D, B, T + ".attachments.json"), "w"))
    open(os.path.join(D, B, "attachments", "attHalf.bin.part"), "wb").write(b"zz")
    tables = [{"base_id": B, "table_id": T, "table_name": "Fake table"}, {"base_id": B, "table_id": "tblNoIndex000001", "table_name": "Another"}, {"base_id": "../bad", "table_id": T}]

    r = ar.build(D, tables, verify=False)
    by = {(x["attachment_id"], x["airtable_record_id"]): x["problem"] for x in r["rows"]}
    check("good file is not listed", "attGood" not in {k[0] for k in by})
    check("failed in Stage 1", by[("attFail", "recB")] == "download_failed")
    check("size differs from what was recorded", by[("attCut", "recA")] == "size_differs")
    check("recorded size differs from Airtable's", by[("attShort", "recA")] == "short_vs_airtable")
    check("missing file", by[("attGone", "recA")] == "file_missing")
    check("an index path that leaves the base folder is treated as missing", by[("attEscape", "recA")] == "file_missing")
    check("no check value recorded", by[("attBlank", "recA")] == "not_recorded")
    check("same-size change is not seen without verify", ("attChanged", "recA") not in by)
    check("the same attachment on two records is two rows, one distinct download", len(r["rows"]) == 7 and r["totals"]["unique_to_download"] == 6, (len(r["rows"]), r["totals"]))
    check("totals: 9 indexed (junk skipped), 1 ok + 1 unverified-change ok", r["totals"]["indexed"] == 9 and r["totals"]["ok"] == 2 and r["totals"]["problems"] == 7, r["totals"])
    check("table without an index is listed, a bad base ID is skipped", [t["indexed"] for t in r["tables"]] == [False, True] and r["totals"]["tables"] == 2 and r["totals"]["tables_without_index"] == 1, r["tables"])
    check("unfinished .part file counted", r["leftovers"] == 1)

    v = ar.build(D, tables, verify=True)
    check("verify finds the same-size change", {x["attachment_id"]: x["problem"] for x in v["rows"]}.get("attChanged") == "hash_differs" and v["totals"]["verified"] is True)
    check("deterministic", json.dumps(ar.build(D, tables, True), sort_keys=True) == json.dumps(v, sort_keys=True))
    blob = json.dumps(v)
    check("no file name and no link in the report", "secret-name" not in blob and "http" not in blob.replace("(HTTP 410)", ""))
    check("empty folder and no tables: nothing, no error", ar.build(os.path.join(D, "nothing"), [])["totals"]["tables"] == 0)
finally:
    shutil.rmtree(D, ignore_errors=True)
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
