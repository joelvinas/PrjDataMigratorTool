import json, urllib.request, os, shutil, re, hashlib, sqlite3, time
import os as _o
exec(open(_o.path.join(_o.path.dirname(_o.path.abspath(__file__)),"extract_test.py")).read().split("D=\"data_extract\"")[0])
D="data_extract"; shutil.rmtree(D,ignore_errors=True)
post("/api/db/create",{"path":"at.db"}); post("/api/db/connect",{"path":"at.db"})
post("/api/schema/ingest",{"base_id":"appSampleBase001","source":"api"})
cust=[t for b in json.loads(get("/api/schema"))["bases"] for t in b["tables"] if t["table_name"]=="Customers"][0]["table_id"]
r=post("/api/profile/start",{"scope":"table","table_id":cust,"download_attachments":True})
check("download without save_records is refused", "error" in r or "message" in r, r)
post("/api/profile/start",{"scope":"table","table_id":cust,"save_records":True}); j=wait()
check("save only: no attachments folder", not os.path.exists(D+"/appSampleBase001/attachments") and j["download_files"] is False)
r=post("/api/profile/start",{"scope":"table","table_id":cust,"save_records":True,"download_attachments":True}); j=wait()
t=j["tables"][0]
check("job: downloading; only the 3 page calls (links from the pages are used as they are, no call per file)", j["download_files"] and j["api"]["calls"]==3 and t["pages"]==3, (j["api"],t))
ad=D+"/appSampleBase001/attachments"; files=sorted(os.listdir(ad))
check("125 files downloaded, 1 failed (expired link)", t["files"]==125 and t["file_failed"]==1 and len(files)==125, (t,len(files)))
check("names are <id>.<ext>; no .part left", all(re.match(r"^attR\d+A\d\.(jpg|pdf)$",f) for f in files), [f for f in files if not re.match(r"^attR\d+A\d\.(jpg|pdf)$",f)][:5])
check("extension follows filename (photo-4.JPG -> jpg; Report..PDF -> pdf); .jfif/noext fall back to MIME", "attR4A0.jpg" in files and any(f.endswith(".pdf") for f in files))
doc=json.load(open(D+"/appSampleBase001/%s.json"%cust,encoding="utf-8"))
idx=json.load(open(D+"/appSampleBase001/%s.attachments.json"%cust,encoding="utf-8"))
check("index: 126 entries, 1 failed with reason and no link", len(idx["attachments"])==126 and sum(e["status"]=="failed" for e in idx["attachments"])==1 and "http" not in json.dumps(idx), idx["attachments"][0])
ok_all=True
for e in idx["attachments"]:
    if e["status"]=="failed": continue
    p=D+"/appSampleBase001/"+e["file"]
    data=open(p,"rb").read()
    ok_all&= hashlib.sha256(data).hexdigest()==e["sha256"] and len(data)==e["bytes"]==e["size"]
check("every file: size equals Airtable's size, sha256 matches index", ok_all)
check("index ties file to record+field", all(e["record_id"].startswith("rec") and e["field_id"].startswith("fld") for e in idx["attachments"]))
mf=json.load(open(D+"/manifest.json"))["tables"][0]
check("manifest summary", mf["attachments"]["files"]==125 and mf["attachments"]["failed"]==1, mf.get("attachments"))
fl=json.loads(get("/api/extract/files"))
check("files endpoint totals", fl["total_attachment_files"]==125 and fl["total_attachment_failed"]==1 and fl["total_attachment_bytes"]>0)
dr=json.loads(get("/api/attachments/download-report"))
check("download report: 126 indexed, 125 ok, the 1 expired link listed", dr["totals"]["indexed"]==126 and dr["totals"]["ok"]==125 and dr["problems_total"]==1 and dr["problems"][0]["problem"]=="download_failed" and "HTTP" in dr["problems"][0]["detail"], dr["totals"])
dv=json.loads(get("/api/attachments/download-report?verify=1"))
check("download report with hashes verified: same result", dv["totals"]["verified"] and dv["totals"]["ok"]==125 and dv["problems_total"]==1, dv["totals"])
vic=sorted(os.listdir(ad))[0]; open(ad+"/"+vic,"ab").write(b"x")
dc=json.loads(get("/api/attachments/download-report"))
check("a file grown on disk is reported as size differs", dc["problems_total"]==2 and any(p["problem"]=="size_differs" for p in dc["problems"]), dc["totals"])
csvt=get("/api/export/attachment_download_report.csv")
check("failed-files csv: header and 2 rows, no link and no file name", csvt.splitlines()[0].startswith("base_id,table_id") and len(csvt.strip().splitlines())==3 and "http" not in csvt and "photo-4" not in csvt, csvt[:300])
os.truncate(ad+"/"+vic,os.path.getsize(ad+"/"+vic)-1)   # put the file back as it was, for the rerun check below
hits=json.loads(urllib.request.urlopen("http://127.0.0.1:9100/_file_hits").read())
check("token never sent to file host (no 400s), each file fetched once", all(v==1 for k,v in hits.items() if k!="attR8A1"), {k:v for k,v in hits.items() if v!=1})
check("expired link not retried", hits.get("attR8A1")==1, hits.get("attR8A1"))
# rerun: existing files kept, not refetched
post("/api/profile/start",{"scope":"table","table_id":cust,"save_records":True,"download_attachments":True}); j=wait()
hits2=json.loads(urllib.request.urlopen("http://127.0.0.1:9100/_file_hits").read())
check("rerun reuses saved files (no new fetches except the failed one)", j["tables"][0]["files"]==125 and sum(hits2.values())-sum(hits.values())==1, sum(hits2.values())-sum(hits.values()))
check("index says complete when nothing is left to download", idx["complete"] is True and mf["attachments"]["pending"]==0, (idx["complete"], mf["attachments"]))
# ---- a pull that is run again after files went missing: only those are fetched, with no extra Airtable call
def ixfile(): return json.load(open(D+"/appSampleBase001/%s.attachments.json"%cust,encoding="utf-8"))
def setfault(q): urllib.request.urlopen("http://127.0.0.1:9100/_fault?"+q).read()
def hitsnow(): return json.loads(urllib.request.urlopen("http://127.0.0.1:9100/_file_hits").read())
gone=sorted(os.listdir(ad))[:20]
extra=[f for f in os.listdir(ad) if f.startswith("attR12A1.")]
gone=sorted(set(gone+extra))
for f in gone: os.remove(ad+"/"+f)
setfault("file=attR12A1&status=422")
b5=hitsnow()
post("/api/profile/start",{"scope":"table","table_id":cust,"save_records":True,"download_attachments":True}); j=wait(); t=j["tables"][0]
b6=hitsnow(); ix=ixfile()
check("rerun: only the 3 page calls again, however many files are fetched", j["api"]["calls"]==3, j["api"])
check("rerun carries on: only the missing files (and last time's refused one) were fetched, once each", sum(b6.values())-sum(b5.values())==len(gone)+1 and all(b6.get(g.rsplit(".",1)[0],0)-b5.get(g.rsplit(".",1)[0],0)==1 for g in gone), (sum(b6.values())-sum(b5.values()), len(gone)))
check("a 422 on a file is final: one attempt, recorded as failed", b6.get("attR12A1",0)-b5.get("attR12A1",0)==1 and any(e["attachment_id"]=="attR12A1" and e["status"]=="failed" and "422" in e["error"] for e in ix["attachments"]))
check("rerun: nothing pending, index complete, the two bad files are the only failures", t["files_pending"]==0 and ix["complete"] is True and t["file_failed"]==2 and t["files"]==124, t)
setfault("file=attR12A1&status=0")
post("/api/profile/start",{"scope":"table","table_id":cust,"save_records":True,"download_attachments":True}); j=wait(); t=j["tables"][0]
check("after the link works again the last file is recovered", t["files"]==125 and t["file_failed"]==1 and t["files_pending"]==0, t)
# leaks
blob=b""
for f in ["at.db","server.log"]:
    blob+=open(f,"rb").read()
for ep in ["/api/profile/status","/api/calllog","/api/runbook","/api/extract/files","/api/schema","/api/profile/results"]:
    blob+=get(ep).encode()
check("no file URLs, attachment ids or file names in db/log/browser responses", b"/files/" not in blob and b"attR4A0" not in blob and b"photo-4" not in blob and b"patMOCK" not in blob)
# delete
r=post("/api/extract/delete",{})
check("delete removes files, folder, index", r["removed"]>=127 and not os.path.exists(D), r)
print("ALL PASS" if ok else "SOME FAILED")
