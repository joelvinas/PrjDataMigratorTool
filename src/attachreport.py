#!/usr/bin/env python3
"""The attachment download report: which downloaded Airtable files are missing, incomplete or changed, and so which files must be downloaded again. Standard library only.

It reads what Stage 1 saved (the manifest and each <table>.attachments.json index) and compares it with the files on disk. It calls nothing, downloads nothing and changes nothing.

A file is a PROBLEM when any of these holds (one reason per file, the first that applies):
    not_downloaded     the pull stopped (or is still running) before it reached this file; run Stage 1 again with the download box ticked and it carries on.
    download_failed    Stage 1 could not download it (the index says failed; the reason is the one Stage 1 recorded, which never holds a link).
    not_recorded       the index has no saved file, size or check value for it.
    file_missing       the index names a file that is not on disk (or lies outside the base's folder).
    size_differs       the file on disk is not the size recorded when it was downloaded (cut short, or changed since).
    short_vs_airtable  the size recorded at download does not equal the size Airtable reported.
    hash_differs       (only with verify) the file on disk no longer hashes to the SHA-256 recorded at download time.
The SHA-256 proves the copy has not changed since it was downloaded. Airtable publishes no checksum for an attachment, so nothing here can prove a match with the source
beyond the size Airtable reports.

A report holds table, field and attachment Airtable IDs, reasons, and sizes. Never a file name and never a link (CLAUDE.md).
"""
import hashlib
import json
import os
import re

INDEX_FORMAT = "airtable-attachment-index/1"
ID_SAFE_RE = re.compile(r"^[A-Za-z0-9_-]+$")

PROBLEMS = ("download_failed", "not_downloaded", "not_recorded", "file_missing", "size_differs", "short_vs_airtable", "hash_differs")
COLUMNS = ["base_id", "table_id", "table_name", "airtable_record_id", "field_id", "attachment_id", "problem", "detail",
           "airtable_size_bytes", "downloaded_bytes", "disk_bytes"]


def _sha256(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for part in iter(lambda: f.read(chunk), b""):
            h.update(part)
    return h.hexdigest()


def _read_index(path):
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and doc.get("format") == INDEX_FORMAT and isinstance(doc.get("attachments"), list) else None


def _file_in_base(root, rel):
    """The saved file for an index entry, only if it lies inside the base's folder (the index is data, so its path is never trusted); None otherwise."""
    if not isinstance(rel, str) or not rel:
        return None
    path = os.path.realpath(os.path.join(root, rel))
    return path if path.startswith(root + os.sep) and os.path.isfile(path) else None


def _judge(entry, root, verify):
    """(problem or None, detail, disk size or None) for one index entry."""
    if entry.get("status") == "failed":
        return "download_failed", str(entry.get("error") or "no reason recorded")[:200], None
    if entry.get("status") == "pending":
        return "not_downloaded", "the file pull stopped before this file; run Stage 1 again with the download box ticked to carry on", None
    got, want, digest = entry.get("bytes"), entry.get("size"), entry.get("sha256")
    if not isinstance(got, int) or not isinstance(digest, str) or not entry.get("file"):
        return "not_recorded", "the index has no saved file, size or check value for it", None
    path = _file_in_base(root, entry.get("file"))
    if path is None:
        return "file_missing", "the file is not on disk", None
    disk = os.path.getsize(path)
    if disk != got:
        return "size_differs", "the file on disk is %d bytes but %d were recorded when it was downloaded" % (disk, got), disk
    if isinstance(want, int) and want != got:
        return "short_vs_airtable", "Airtable reported %d bytes but the download recorded %d" % (want, got), disk
    if verify and _sha256(path) != digest:
        return "hash_differs", "the file on disk no longer matches the check value recorded at download time", disk
    return None, "", disk


def build(extract_dir, manifest_tables, verify=False):
    """The report. manifest_tables: the manifest's table entries (base_id, table_id, table_name, record_count, attachments).

    Returns {rows, tables, totals, leftovers}. rows: one dict (COLUMNS) per problem file, sorted. tables: one dict per table, sorted. totals: counts across tables.
    A table with no index was saved without "Also download the attachment files": it is listed with indexed False, and nothing about its attachments is known here.
    """
    rows, tables = [], []
    totals = {"tables": 0, "tables_without_index": 0, "indexed": 0, "ok": 0, "problems": 0, "unique_to_download": 0, "verified": bool(verify)}
    todo = set()
    for t in sorted((x for x in manifest_tables if isinstance(x, dict)), key=lambda x: (str(x.get("base_id")), str(x.get("table_name") or "").lower(), str(x.get("table_id")))):
        b, tid = t.get("base_id"), t.get("table_id")
        if not (isinstance(b, str) and isinstance(tid, str) and ID_SAFE_RE.match(b) and ID_SAFE_RE.match(tid)):
            continue
        totals["tables"] += 1
        root = os.path.realpath(os.path.join(extract_dir, b))
        doc = _read_index(os.path.join(root, tid + ".attachments.json"))
        info = {"base_id": b, "table_id": tid, "table_name": t.get("table_name") or "", "indexed": doc is not None, "files": 0, "ok": 0, "problems": 0, "by_problem": {}}
        if doc is None:
            totals["tables_without_index"] += 1
            tables.append(info)
            continue
        for e in doc["attachments"]:
            if not isinstance(e, dict):
                continue
            problem, detail, disk = _judge(e, root, verify)
            info["files"] += 1
            totals["indexed"] += 1
            if problem is None:
                info["ok"] += 1
                totals["ok"] += 1
                continue
            info["problems"] += 1
            totals["problems"] += 1
            info["by_problem"][problem] = info["by_problem"].get(problem, 0) + 1
            todo.add((b, tid, e.get("attachment_id")))
            rows.append({"base_id": b, "table_id": tid, "table_name": info["table_name"], "airtable_record_id": e.get("record_id") or "", "field_id": e.get("field_id") or "",
                         "attachment_id": e.get("attachment_id") or "", "problem": problem, "detail": detail,
                         "airtable_size_bytes": e.get("size") if isinstance(e.get("size"), int) else "",
                         "downloaded_bytes": e.get("bytes") if isinstance(e.get("bytes"), int) else "", "disk_bytes": disk if disk is not None else ""})
        tables.append(info)
    totals["unique_to_download"] = len(todo)
    rows.sort(key=lambda r: (r["base_id"], r["table_name"].lower(), r["table_id"], r["airtable_record_id"], r["field_id"], r["attachment_id"]))
    return {"rows": rows, "tables": tables, "totals": totals, "leftovers": _leftover_parts(extract_dir, tables)}


def _leftover_parts(extract_dir, tables):
    """How many unfinished .part files lie in the attachment folders (a stopped download). Counted only; they are never read."""
    n = 0
    for b in sorted({t["base_id"] for t in tables}):
        d = os.path.join(extract_dir, b, "attachments")
        try:
            n += sum(1 for f in os.listdir(d) if f.endswith(".part"))
        except OSError:
            pass
    return n
