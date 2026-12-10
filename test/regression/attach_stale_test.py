# Links that are always stale (AT_LINK_LIFETIME=0): the pull must refresh them in BATCHES, never one call per file, and survive a refusal.
import json, urllib.request, os, shutil, time
import os as _o
exec(open(_o.path.join(_o.path.dirname(_o.path.abspath(__file__)),"extract_test.py")).read().split("D=\"data_extract\"")[0])
D="data_extract"; shutil.rmtree(D,ignore_errors=True)
post("/api/db/create",{"path":"ats.db"}); post("/api/db/connect",{"path":"ats.db"})
post("/api/schema/ingest",{"base_id":"appSampleBase001","source":"api"})
cust=[t for b in json.loads(get("/api/schema"))["bases"] for t in b["tables"] if t["table_name"]=="Customers"][0]["table_id"]
ad=D+"/appSampleBase001/attachments"
def setfault(q): urllib.request.urlopen("http://127.0.0.1:9100/_fault?"+q).read()
def ixfile(): return json.load(open(D+"/appSampleBase001/%s.attachments.json"%cust,encoding="utf-8"))
def run():
    post("/api/profile/start",{"scope":"table","table_id":cust,"save_records":True,"download_attachments":True}); return wait()
# first run, watched from outside: the index on disk must grow file by file (not in blocks of 25) while the pull is still running
post("/api/profile/start",{"scope":"table","table_id":cust,"save_records":True,"download_attachments":True})
seen=set(); torn=0; ipath=D+"/appSampleBase001/%s.attachments.json"%cust
for _ in range(600):
    st=json.loads(get("/api/profile/status"))["job"]
    try:
        n=sum(e["status"] in ("downloaded","existing") for e in json.load(open(ipath,encoding="utf-8"))["attachments"]); seen.add(n)
    except ValueError: torn+=1
    except OSError: pass
    if st and st["status"]!="running": break
    time.sleep(0.01)
j=wait(); t=j["tables"][0]
small=sorted(n for n in seen if 0<n<25)
check("the index on disk is saved after each file: counts seen below 25 while running", len(small)>=3, sorted(seen)[:40])
check("the index on disk was never seen half written", torn==0, torn)
check("stale links: 126 files from 63 records cost 2 refresh calls (batches of 50), not 63 or 126", j["api"]["calls"]==3+2 and t["files"]==125 and t["file_failed"]==1 and t["files_pending"]==0, (t.get("files_note"),j["api"]))
# files go missing and Airtable stops answering the refresh
gone=sorted(os.listdir(ad))[:20]
for f in gone: os.remove(ad+"/"+f)
setfault("records=422")
j=run(); t=j["tables"][0]; ix=ixfile(); mf=json.load(open(D+"/manifest.json"))["tables"][0]
check("refusals: gives up after five refresh calls in a row (3 pages + 5)", j["api"]["calls"]==3+5 and "five times" in (t["files_note"] or ""), (j["api"],t))
check("refusals: the table is still done and its records file is kept", t["status"]=="done" and t["saved"] and os.path.exists(D+"/appSampleBase001/%s.json"%cust), t)
check("refusals: index saved, marked incomplete, pending files counted in index, manifest and progress", ix["complete"] is False and t["files_pending"]>0 and sum(e["status"]=="pending" for e in ix["attachments"])==t["files_pending"]==mf["attachments"]["pending"], (ix["complete"], t["files_pending"], mf["attachments"]))
check("refusals: files already saved stay listed with check values", sum(1 for e in ix["attachments"] if e["status"]=="existing" and e["sha256"])>=100)
rp=json.loads(get("/api/attachments/download-report"))
check("report lists the unfinished files as not downloaded", any(p["problem"]=="not_downloaded" for p in rp["problems"]), rp["totals"])
check("the stop is in the runbook", "attachment_files" in get("/api/runbook"))
check("no link in the index, runbook or call log", "http" not in json.dumps(ix) and "/files/" not in get("/api/runbook")+get("/api/calllog"))
# Airtable answers again: one batch call finishes the job
setfault("records=0")
j=run(); t=j["tables"][0]; ix=ixfile()
check("recovery: one refresh call, every missing file back, index complete", j["api"]["calls"]==3+1 and t["files"]==125 and t["files_pending"]==0 and ix["complete"] is True and t["file_failed"]==1, (j["api"],t))
shutil.rmtree(D,ignore_errors=True)
print("ALL PASS" if ok else "SOME FAILED")
