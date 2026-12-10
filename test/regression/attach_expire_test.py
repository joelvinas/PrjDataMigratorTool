# A link that dies earlier than the clock says (AT_LINK_GAP=0): one batch refresh and one retry; a file that is simply gone stays failed.
import json, urllib.request, os, shutil
import os as _o
exec(open(_o.path.join(_o.path.dirname(_o.path.abspath(__file__)),"extract_test.py")).read().split("D=\"data_extract\"")[0])
D="data_extract"; shutil.rmtree(D,ignore_errors=True)
post("/api/db/create",{"path":"ate.db"}); post("/api/db/connect",{"path":"ate.db"})
post("/api/schema/ingest",{"base_id":"appSampleBase001","source":"api"})
cust=[t for b in json.loads(get("/api/schema"))["bases"] for t in b["tables"] if t["table_name"]=="Customers"][0]["table_id"]
urllib.request.urlopen("http://127.0.0.1:9100/_fault?file=attR4A0&status=403&times=1").read()   # dies once, works after a refresh
post("/api/profile/start",{"scope":"table","table_id":cust,"save_records":True,"download_attachments":True}); j=wait(); t=j["tables"][0]
hits=json.loads(urllib.request.urlopen("http://127.0.0.1:9100/_file_hits").read())
check("an early-expired link: refreshed in one batch call and retried once, the file arrives", hits.get("attR4A0")==2 and t["files"]==125, (hits.get("attR4A0"), t))
check("a file that is simply gone fails after the same single refresh and retry, no more", hits.get("attR8A1")==2 and t["file_failed"]==1, (hits.get("attR8A1"), t))
check("calls: 3 pages + 2 batch refreshes (one per dead link), not one per file", j["api"]["calls"]==5, j["api"])
shutil.rmtree(D,ignore_errors=True)
print("ALL PASS" if ok else "SOME FAILED")
