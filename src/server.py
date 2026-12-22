#!/usr/bin/env python3
"""
Airtable -> Workfront Planning migration control plane, stage 1.

Python standard library only. Run with:  python server.py
Then open http://127.0.0.1:8765

What this stage does:
  * keeps a SQLite database (the attached DDL, used exactly as written)
  * ingests Airtable schema metadata (from the Metadata API or pasted JSON)
  * computes a table load order from link fields (dependency_matrix)
  * profiles record data (row_count / null_count / cardinality) page by page,
    in memory only, never persisting raw records

The server binds to 127.0.0.1 only. It owns every database and Airtable call.
The Airtable token is read from config.json and is never stored, logged, or
sent to the browser.
"""
import base64
import csv
import fnmatch
import hashlib
import io
import heapq
import html as _html
import quopri
import http.client
import json
import mimetypes
import os
import re
import socket
import sqlite3
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import draftmigrations
import fieldcompare as names_compare
import fieldlength
import fieldwriters
import planningchecklist
import postmantests
import sandboxplan
import linkdirections as ld
import scopecascade as sc
import namedrefs as nr
import loadconfig
import loadreset
import tableflush
import tablereset
import loadrun
import recordmap
import tableload
import coretargets
import corefields
import corefields_report
import calcforms
import calcpreflight
import calcpush
import workfronthttp
import emergency
import emergency_links
import emergency_report
import linkdiagnose
import recorddiagnose
import serverresponses
import prunestale
import prunestale_report
import recalcflag
import recalcstore
import migrationreports
import abandonoffer
import fieldremoval
import orchestrator
import orchestrator_report
import attachreport
import extractcsv
import recordload
import rekey
import selectvalues
import fieldnames_io as names_io
import fieldnames_report as names_report
import fieldnames_store as names_store
import datatypes_store as types_store
import lookupstore
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from random import random
from urllib.parse import parse_qs, quote, urlencode, urlparse

# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))     # the project root: server.py itself lives in src/
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
HOST = "127.0.0.1"  # never anything else
PORT = int(os.environ.get("PORT", "8765"))

# AIRTABLE_API_BASE / AT_* are test hooks (the mock-server test plan uses them).
# Normal use: leave them unset.
AIRTABLE_API_BASE = os.environ.get("AIRTABLE_API_BASE", "https://api.airtable.com").rstrip("/")
MAX_ATTEMPTS = int(os.environ.get("AT_MAX_ATTEMPTS", "5"))
BACKOFF_BASE = float(os.environ.get("AT_BACKOFF_BASE", "1.0"))  # seconds; doubles each retry
BACKOFF_CAP = 30.0
RETRY_AFTER_CAP = 60.0
MAX_RPS = 5.0   # Airtable limit per base; config "requests_per_second" may lower it
_EMPTY_CFG = {"airtable_pat": "", "db_path": "", "scopes": [], "bases": [], "requests_per_second": MAX_RPS,
             "extract_dir": ""}
HTTP_TIMEOUT = 30
MAX_BODY_BYTES = 25 * 1024 * 1024
DEFAULT_CARDINALITY_CAP = 1_000
PAGE_SIZE = 100
# Bump when the API changes. The page compares it with its own expected version, so an old server process
# left running after files were replaced is reported instead of failing with confusing 'Not found' errors.
APP_VERSION = "1.16"

# --------------------------------------------------------------------------
# The finalized DDL (sql/DatabaseSchemaLibrary.sql). Compared with the original file, airtable_fields has two
# added columns: prefers_single_record_link, cardinality_is_capped and (migration 035) max_length. Nothing else was renamed or changed.
# --------------------------------------------------------------------------
DDL = r'''-- 1. Airtable Schema & Metadata Tracking
CREATE TABLE airtable_fields (
    base_id TEXT NOT NULL,
    table_id TEXT NOT NULL,
    table_name TEXT NOT NULL,
    field_id TEXT NOT NULL PRIMARY KEY,
    field_name TEXT NOT NULL,
    data_type TEXT NOT NULL,
    linked_table_id TEXT,          -- populated only for multipleRecordLinks (options.linkedTableId)
    inverse_link_field_id TEXT,    -- optional: options.inverseLinkFieldId, the paired field on the linked table
    prefers_single_record_link INTEGER, -- 1/0 from options.prefersSingleRecordLink (link fields only), NULL otherwise
    row_count INTEGER DEFAULT 0,
    null_count INTEGER DEFAULT 0,
    cardinality INTEGER DEFAULT 0,
    cardinality_is_capped INTEGER DEFAULT 0, -- 1 = cardinality is a lower bound: more distinct values than the cap
    max_length INTEGER,            -- migration 035: the longest value of a text field, in characters (a number only; NULL = not measured)
    -- Field settings from the Metadata API (all NULL when not applicable or not reported)
    field_description TEXT,        -- the description typed on the field in Airtable
    is_primary_field INTEGER,      -- 1 = the table's primary field, 0 = not, NULL = not reported
    options_json TEXT,             -- the field's full options object exactly as returned (lossless backup of everything below)
    choices_json TEXT,             -- singleSelect / multipleSelects: [{"id","name","color"}] in Airtable's order
    formula_text TEXT,             -- formula fields: options.formula (and a rollup's formula when Airtable returns one)
    referenced_field_ids TEXT,     -- JSON array: options.referencedFieldIds (formula, rollup, lookup, lastModifiedTime)
    source_link_field_id TEXT,     -- rollup / lookup / count: options.recordLinkFieldId, the link field it reads through
    source_field_id TEXT,          -- rollup / lookup: options.fieldIdInLinkedTable, the field read in the linked table
    is_valid INTEGER,              -- formula / rollup / lookup / count: 1 = valid, 0 = broken (options.isValid)
    result_type TEXT,              -- computed fields: options.result.type (what the formula, rollup or lookup returns)
    result_options_json TEXT,      -- computed fields: options.result.options (precision, date format, choices of the result)
    number_precision INTEGER,      -- number / percent / currency: decimal places (options.precision)
    currency_symbol TEXT,          -- currency: options.symbol
    date_format TEXT,              -- date / dateTime: options.dateFormat.name (for example us, european, iso, local, friendly)
    time_format TEXT,              -- dateTime: options.timeFormat.name (12hour or 24hour)
    time_zone TEXT,                -- dateTime: options.timeZone
    duration_format TEXT,          -- duration: options.durationFormat (for example h:mm:ss)
    rating_max INTEGER,            -- rating: options.max
    icon TEXT,                     -- rating / checkbox: options.icon
    option_color TEXT,             -- rating / checkbox: options.color
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_airtable_fields_table ON airtable_fields(table_id);
CREATE INDEX idx_airtable_fields_linked ON airtable_fields(linked_table_id);

-- 1b. Table-level and view metadata from the Metadata API (no record data)
CREATE TABLE airtable_tables (
    table_id TEXT NOT NULL PRIMARY KEY,
    base_id TEXT NOT NULL,
    table_name TEXT NOT NULL,
    table_description TEXT,        -- the description typed on the table in Airtable
    primary_field_id TEXT,         -- the table's primaryFieldId
    table_json TEXT,               -- the table object as returned, minus its fields and views (lossless for anything else)
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_airtable_tables_base ON airtable_tables(base_id);

CREATE TABLE airtable_views (
    view_id TEXT NOT NULL PRIMARY KEY,
    base_id TEXT NOT NULL,
    table_id TEXT NOT NULL,
    view_name TEXT NOT NULL,
    view_type TEXT NOT NULL,       -- grid, form, calendar, gallery, kanban, timeline, block (Gantt), ...
    view_position INTEGER,         -- 0-based position in the order Airtable listed the table's views
    visible_field_ids TEXT,        -- JSON array of Airtable field IDs the view shows (requested with include=visibleFieldIds)
    view_json TEXT,                -- the view object exactly as returned (lossless backup of everything above)
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (table_id) REFERENCES airtable_tables(table_id)
);

CREATE INDEX idx_airtable_views_table ON airtable_views(table_id);
CREATE INDEX idx_airtable_views_type ON airtable_views(view_type);

-- 1c. Attachment size and type statistics (counts, bytes and file types only: no filenames, links or file contents)
CREATE TABLE airtable_attachment_stats (
    base_id TEXT NOT NULL,
    table_id TEXT NOT NULL,
    field_id TEXT NOT NULL,
    file_extension TEXT NOT NULL,   -- from the attachment filename, else the MIME type, else 'bin'
    mime_type TEXT NOT NULL,        -- as reported by Airtable, lower case, 'unknown' if none
    file_count INTEGER NOT NULL DEFAULT 0,
    total_bytes INTEGER NOT NULL DEFAULT 0,
    min_bytes INTEGER,
    max_bytes INTEGER,
    unknown_size_count INTEGER NOT NULL DEFAULT 0,  -- attachments for which Airtable reported no size
    size_lt_1mb INTEGER NOT NULL DEFAULT 0,         -- size buckets use 1 MB = 1,048,576 bytes
    size_1_10mb INTEGER NOT NULL DEFAULT 0,
    size_10_100mb INTEGER NOT NULL DEFAULT 0,
    size_100mb_1gb INTEGER NOT NULL DEFAULT 0,
    size_ge_1gb INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (field_id, file_extension, mime_type)
);

CREATE INDEX idx_attachment_stats_table ON airtable_attachment_stats(table_id);
CREATE INDEX idx_attachment_stats_base ON airtable_attachment_stats(base_id);

-- 2. Workfront Planning Environment Schema (Dev & Prod)
CREATE TABLE workfront_fields (
    workfront_field_pk TEXT PRIMARY KEY, -- Composite key: environment + field_id
    environment TEXT CHECK(environment IN ('DEV', 'PROD')) NOT NULL,
    workspace_name TEXT NOT NULL,
    record_type TEXT NOT NULL,
    sub_record_type TEXT,
    field_id TEXT NOT NULL,
    field_name TEXT NOT NULL,
    data_type TEXT NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 3. Field & ID Crosswalk Mapping
CREATE TABLE field_crosswalk (
    crosswalk_id INTEGER PRIMARY KEY AUTOINCREMENT,
    airtable_base_id TEXT NOT NULL,
    airtable_table_name TEXT NOT NULL,
    airtable_field_id TEXT NOT NULL,
    airtable_field_name TEXT NOT NULL,
    workfront_dev_field_id TEXT,
    workfront_prod_field_id TEXT,
    mapping_notes TEXT,
    FOREIGN KEY (airtable_field_id) REFERENCES airtable_fields(field_id)
);

-- 4. Stage 2 Form Recorder (one versioned JSON spec per save, plus tables rebuilt from it for queries)
CREATE TABLE form_specs (
    spec_id INTEGER PRIMARY KEY AUTOINCREMENT,
    form_id TEXT NOT NULL,          -- the form key: an Airtable form view ID, or a name you chose
    version_no INTEGER NOT NULL,    -- 1, 2, 3 ... one row per saved version, never edited
    form_name TEXT NOT NULL,
    base_id TEXT,
    table_id TEXT,
    view_id TEXT,                   -- the Airtable form view this was recorded from, if any
    version_note TEXT,
    spec_json TEXT NOT NULL,        -- the whole recorded form (the audit record). The tables below are rebuilt from it
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (form_id, version_no)
);
CREATE INDEX idx_form_specs_form ON form_specs(form_id);

CREATE TABLE form_items (
    spec_id INTEGER NOT NULL,
    item_id TEXT NOT NULL,
    parent_item_id TEXT,            -- the containing section, NULL at the top level
    item_order INTEGER NOT NULL,    -- position in document order across the whole form
    path TEXT NOT NULL,             -- for example 2.1.3 (1-based, among siblings)
    item_type TEXT NOT NULL CHECK(item_type IN ('section', 'field', 'hidden_field', 'heading', 'help_text', 'text_block')),
    title TEXT,                     -- section title, heading text, or a field's custom label
    content_md TEXT,                -- section description, field help text, help text or text block (Markdown)
    airtable_field_id TEXT,         -- field and hidden_field items
    is_required INTEGER DEFAULT 0,
    preset_value TEXT,              -- hidden_field: the value the form link presets
    preset_source TEXT,             -- hidden_field: where the value comes from (URL parameter, default, ...)
    PRIMARY KEY (spec_id, item_id),
    FOREIGN KEY (spec_id) REFERENCES form_specs(spec_id) ON DELETE CASCADE
);
CREATE INDEX idx_form_items_field ON form_items(airtable_field_id);

CREATE TABLE form_logic (
    spec_id INTEGER NOT NULL,
    owner_item_id TEXT NOT NULL,    -- the section or item the rule belongs to
    logic_kind TEXT NOT NULL CHECK(logic_kind IN ('display', 'skip')),
    junction TEXT NOT NULL CHECK(junction IN ('AND', 'OR')),
    cond_order INTEGER NOT NULL,
    controlling_field_id TEXT NOT NULL,
    operator TEXT NOT NULL,
    value TEXT,
    skip_to_item_id TEXT,           -- skip rules only: a later section's item_id, 'END', or NULL for just skipping this section
    PRIMARY KEY (spec_id, owner_item_id, logic_kind, cond_order),
    FOREIGN KEY (spec_id) REFERENCES form_specs(spec_id) ON DELETE CASCADE
);
CREATE INDEX idx_form_logic_field ON form_logic(controlling_field_id);

CREATE TABLE form_links (
    spec_id INTEGER NOT NULL,
    item_id TEXT NOT NULL,          -- 'form' for the form description
    text_role TEXT NOT NULL,        -- description, help or content
    ordinal INTEGER NOT NULL,       -- order of the link inside that text
    link_text TEXT NOT NULL,        -- what the person sees
    url TEXT NOT NULL,              -- the real address, verbatim
    PRIMARY KEY (spec_id, item_id, text_role, ordinal),
    FOREIGN KEY (spec_id) REFERENCES form_specs(spec_id) ON DELETE CASCADE
);

-- 5. Stage 3 Automation Recorder (one versioned JSON spec per save, plus tables rebuilt from it for queries)
CREATE TABLE automation_specs (
    spec_id INTEGER PRIMARY KEY AUTOINCREMENT,
    automation_id TEXT NOT NULL,    -- the automation key: a name-based key you chose
    version_no INTEGER NOT NULL,    -- 1, 2, 3 ... one row per saved version, never edited
    automation_name TEXT NOT NULL,
    base_id TEXT,
    trigger_type TEXT,
    target_scenario_name TEXT,      -- the Workfront Fusion scenario this will become
    version_note TEXT,
    spec_json TEXT NOT NULL,        -- the whole recorded automation (the audit record). The tables below are rebuilt from it
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (automation_id, version_no)
);
CREATE INDEX idx_automation_specs_key ON automation_specs(automation_id);

CREATE TABLE automation_items (
    spec_id INTEGER NOT NULL,
    item_id TEXT NOT NULL,          -- 'trigger', or the step or branch id within the spec
    parent_item_id TEXT,            -- the containing step (for a branch) or branch/repeat/NULL (for a step)
    item_order INTEGER NOT NULL,    -- position in document order across the whole automation (the trigger is 0)
    path TEXT NOT NULL,             -- 0 for the trigger, then for example 2, 2.1, 2.1.3
    item_kind TEXT NOT NULL CHECK(item_kind IN ('trigger', 'step', 'branch')),
    step_type TEXT,                 -- trigger type, action type, 'conditional', 'repeat' or 'branch'
    title TEXT,
    content_md TEXT,                -- the description (Markdown)
    table_id TEXT,                  -- the Airtable table the item works on, if any
    record_source TEXT,             -- update steps: which earlier step's record is updated (NULL = the trigger record)
    PRIMARY KEY (spec_id, item_id),
    FOREIGN KEY (spec_id) REFERENCES automation_specs(spec_id) ON DELETE CASCADE
);

CREATE TABLE automation_logic (
    spec_id INTEGER NOT NULL,
    owner_item_id TEXT NOT NULL,    -- the trigger, find step or branch the condition group belongs to
    node_path TEXT NOT NULL,        -- position in the nested group: 0 is the root group, 0.1 its second item, 0.1.0 and so on
    node_kind TEXT NOT NULL CHECK(node_kind IN ('group', 'condition')),
    junction TEXT,                  -- groups: AND or OR
    controlling_field_id TEXT,      -- conditions on an Airtable field
    source_item_id TEXT,            -- which record the field is read from: NULL = the trigger record, else an earlier step
    left_text TEXT,                 -- conditions on something that is not a field (a step output, a date, ...)
    operator TEXT,
    value TEXT,
    PRIMARY KEY (spec_id, owner_item_id, node_path),
    FOREIGN KEY (spec_id) REFERENCES automation_specs(spec_id) ON DELETE CASCADE
);
CREATE INDEX idx_automation_logic_field ON automation_logic(controlling_field_id);

CREATE TABLE automation_field_refs (
    spec_id INTEGER NOT NULL,
    item_id TEXT NOT NULL,
    ref_order INTEGER NOT NULL,
    field_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('condition', 'set', 'read', 'use', 'watch')),
    detail TEXT,                    -- the value a field is set to, or how it is used
    PRIMARY KEY (spec_id, item_id, ref_order),
    FOREIGN KEY (spec_id) REFERENCES automation_specs(spec_id) ON DELETE CASCADE
);
CREATE INDEX idx_automation_field_refs_field ON automation_field_refs(field_id);

CREATE TABLE automation_links (
    spec_id INTEGER NOT NULL,
    item_id TEXT NOT NULL,          -- 'automation' for the automation description
    text_role TEXT NOT NULL,        -- description, or setting:<name>
    ordinal INTEGER NOT NULL,       -- order of the link inside that text
    link_text TEXT NOT NULL,        -- what the person sees
    url TEXT NOT NULL,              -- the real address, verbatim
    PRIMARY KEY (spec_id, item_id, text_role, ordinal),
    FOREIGN KEY (spec_id) REFERENCES automation_specs(spec_id) ON DELETE CASCADE
);

-- 6. Dependency Matrix & Data Ingestion Load Order
CREATE TABLE dependency_matrix (
    table_id TEXT PRIMARY KEY,
    table_name TEXT NOT NULL,
    parent_table_ids TEXT, -- Comma-separated or JSON list of required parent table IDs
    load_order_sequence INTEGER NOT NULL,
    dependency_depth INTEGER DEFAULT 0
);

-- 7. Audit Log & Migration Runbook
CREATE TABLE runbook_logs (
    error_id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    source_system TEXT NOT NULL,
    failing_component TEXT NOT NULL,
    error_message TEXT NOT NULL,
    root_cause_summary TEXT,
    mitigation_steps_taken TEXT,
    preventative_action TEXT,
    status TEXT CHECK(status IN ('OPEN', 'INVESTIGATING', 'RESOLVED', 'BYPASSED')) DEFAULT 'OPEN',
    verified_by TEXT
);

-- 8. API Call Log (every call, success or failure)
CREATE TABLE api_call_log (
    call_id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,   -- UTC
    source_system TEXT NOT NULL,                     -- 'Airtable' (later 'Workfront Planning')
    purpose TEXT NOT NULL,                           -- 'schema_fetch', 'profile_page', etc.
    http_method TEXT NOT NULL,
    endpoint TEXT NOT NULL,                          -- URL path only, never headers or token
    base_id TEXT,
    table_id TEXT,
    attempt INTEGER DEFAULT 1,                       -- retry number for the same request
    http_status INTEGER,                             -- NULL if no response (network error, timeout)
    success INTEGER NOT NULL CHECK(success IN (0, 1)),
    duration_ms INTEGER,
    records_returned INTEGER,
    error_message TEXT
);

CREATE INDEX idx_api_call_log_time ON api_call_log(timestamp);
CREATE INDEX idx_api_call_log_status ON api_call_log(success, http_status);

-- 9. Field and table name review (migration 007: the field name validator's saved decisions)
-- One row per Airtable field (keyed by the stable Airtable field ID): the names a person chose or imported, the approval state of each
-- target, the description and Workfront type, and the abandon decision. Names are validated per target (see fieldnames.py).
CREATE TABLE field_names (
    airtable_field_id TEXT NOT NULL PRIMARY KEY,
    planning_name TEXT,               -- Workfront Planning field name (NULL until imported or approved)
    core_name TEXT,                   -- Workfront Core custom field name
    core_label TEXT,                  -- Workfront Core custom field label
    planning_name_status TEXT NOT NULL DEFAULT 'unreviewed' CHECK(planning_name_status IN ('unreviewed', 'approved', 'needs_human')),
    core_name_status TEXT NOT NULL DEFAULT 'unreviewed' CHECK(core_name_status IN ('unreviewed', 'approved', 'needs_human')),
    core_label_status TEXT NOT NULL DEFAULT 'unreviewed' CHECK(core_label_status IN ('unreviewed', 'approved', 'needs_human')),
    description TEXT,                 -- generated from the lineage syntax, then hand-edited
    target_type TEXT,                 -- target Workfront data type
    core_target_type TEXT,            -- the Workfront Core data type (migration 012); target_type is the Planning data type
    core_display_type TEXT,           -- the Workfront Core displayType (migration 022); core_target_type is the dataType
    planning_connection TEXT CHECK(planning_connection IN ('single', 'multiple')),   -- a reference field's connection type (migration 034); NULL = use the default from Airtable
    planning_name_verdict TEXT,       -- cache of the last validation: PASS, AUTO_FIXABLE or NEEDS_HUMAN (always recomputable)
    core_name_verdict TEXT,
    core_label_verdict TEXT,
    verdict_rules TEXT,               -- JSON: rule IDs per target from the last validation
    validated_at TIMESTAMP,
    abandoned INTEGER NOT NULL DEFAULT 0,   -- 1 = a person abandoned this field (never automatic)
    abandoned_by TEXT,
    abandoned_at TIMESTAMP,
    abandoned_reason TEXT,
    import_batch TEXT,                -- which spreadsheet import last set the names
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (airtable_field_id) REFERENCES airtable_fields(field_id)
);
CREATE INDEX idx_field_names_abandoned ON field_names(abandoned);

-- One row per Airtable table: the new table name a person approved. The suggestion itself is always recomputed, never stored.
-- The table-name swap in field names reads this (approved name first, else the suggestion).
CREATE TABLE table_names (
    airtable_table_id TEXT NOT NULL PRIMARY KEY,
    new_table_name TEXT,
    status TEXT NOT NULL DEFAULT 'unreviewed' CHECK(status IN ('unreviewed', 'approved', 'needs_human')),
    approved_by TEXT,
    approved_at TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (airtable_table_id) REFERENCES airtable_tables(table_id)
);

-- Append-only audit trail of every human decision and of the settings in force (toggles and presets), so any run can be reproduced.
-- Rows are never updated or deleted. Current settings for a base = its newest 'settings' event. No record values are ever stored here.
CREATE TABLE name_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_type TEXT NOT NULL CHECK(subject_type IN ('field', 'table', 'settings')),
    subject_id TEXT NOT NULL,         -- Airtable field ID, Airtable table ID, or the base ID for settings
    event_type TEXT NOT NULL CHECK(event_type IN ('import', 'approve', 'reject', 'needs_human', 'abandon', 'unabandon', 'settings')),
    target TEXT,                      -- planning_name, core_name, core_label (NULL when it applies to the whole field or table)
    old_value TEXT,
    new_value TEXT,                   -- for 'settings': the JSON of the toggles and presets
    actor TEXT NOT NULL,              -- who decided (free text: the app has no logins)
    reason TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_name_events_subject ON name_events(subject_type, subject_id);

-- 10. Table scope and target decisions (migration 008: human decisions kept apart from the ingested table definitions)
-- Which tables are relevant is a human decision, not part of the ingested table definition, so it lives here and a schema re-ingest can
-- never overwrite it. A table with NO row is UNDECIDED, which is different from 'out'. The name validator and everything downstream run on
-- every table that is not explicitly 'out'.
CREATE TABLE table_scope (
    base_id TEXT NOT NULL,
    table_id TEXT NOT NULL,
    decision TEXT NOT NULL CHECK(decision IN ('in', 'out')),
    decided_by TEXT NOT NULL,         -- initials or a short name (the app has no logins)
    decided_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    reason TEXT,
    PRIMARY KEY (base_id, table_id),
    FOREIGN KEY (table_id) REFERENCES airtable_tables(table_id)
);
CREATE INDEX idx_table_scope_decision ON table_scope(base_id, decision);

-- For each in-scope table: does it land in Workfront Planning only, or in Planning plus a Workfront Core presence (attachments, a front-facing
-- data entry form, or a defined major workflow)? A table with no row has no target decision yet.
CREATE TABLE table_targets (
    table_id TEXT NOT NULL PRIMARY KEY,
    base_id TEXT NOT NULL,
    target TEXT NOT NULL CHECK(target IN ('planning_only', 'planning_and_core')),
    decided_by TEXT NOT NULL,
    decided_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    reason TEXT,
    FOREIGN KEY (table_id) REFERENCES airtable_tables(table_id)
);
CREATE INDEX idx_table_targets_base ON table_targets(base_id);

-- 11. Field consolidation groups (migration 009: several fields of one table become one Workfront field)
-- A consolidation group is several Airtable fields of ONE table that will become ONE Workfront field. A person chooses the survivor (the
-- field whose name and settings carry forward), records why, and says what the loader should do later when two members are both filled
-- and differ. Merged members drop out of the name review and the duplicate checks, and the survivor's description lists every origin.
-- A group can be dissolved at any time (the rows are deleted; the decision history stays in name_events, which is append-only).
CREATE TABLE field_groups (
    group_id INTEGER PRIMARY KEY AUTOINCREMENT,
    base_id TEXT NOT NULL,
    table_id TEXT NOT NULL,
    survivor_field_id TEXT NOT NULL,
    conflict_rule TEXT NOT NULL DEFAULT 'review' CHECK(conflict_rule IN ('review', 'survivor_wins', 'first_filled')),
                                      -- for the loader, when two members are both filled and differ:
                                      -- 'review' = a person resolves each such record, 'survivor_wins' = keep the survivor's value,
                                      -- 'first_filled' = use the first non-empty value in member order
    reason TEXT NOT NULL,             -- why these fields are being consolidated
    decided_by TEXT NOT NULL,         -- initials or a short name (the app has no logins)
    decided_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (table_id) REFERENCES airtable_tables(table_id),
    FOREIGN KEY (survivor_field_id) REFERENCES airtable_fields(field_id)
);
CREATE INDEX idx_field_groups_table ON field_groups(base_id, table_id);

-- The members of each group, including the survivor. A field can be in at most one group (field_id is the primary key).
CREATE TABLE field_group_members (
    group_id INTEGER NOT NULL,
    field_id TEXT NOT NULL PRIMARY KEY,
    member_order INTEGER NOT NULL,    -- 0 = the survivor; the others in the order their origins are listed and 'first_filled' is applied
    FOREIGN KEY (group_id) REFERENCES field_groups(group_id),
    FOREIGN KEY (field_id) REFERENCES airtable_fields(field_id)
);
CREATE INDEX idx_field_group_members_group ON field_group_members(group_id);

-- 12. The load ID map (migration 010: Workfront IDs against the loader's temporary IDs, per stage)
-- Every item the loader creates in Workfront (a Planning record type or field, a Core custom field, a select option) has a TEMPORARY ID that
-- depends only on the Airtable IDs (see loadplan.py), such as P-F-fldXXXX. The moment a create call returns, its Workfront ID is written here
-- against the temporary ID, and a restart skips every row that already has one, so nothing is ever created twice. One row per temporary ID
-- per stage: Core has four environments; Workfront Planning has NO environments, only Workspaces (owner, 14 November 2026): everything goes into
-- one Workspace treated as isolated for Dev, which is then either wiped and recreated as a UAT Workspace or promoted to UAT. So 'environment' is the
-- stage label ('sandbox1', 'sandbox2', 'preview' and 'production' for Core, 'dev' and 'uat' for Planning) and workspace_id names the Planning Workspace the IDs belong to.
-- Promoting Dev to UAT relabels that Workspace's rows (a person's recorded decision); a wipe and recreate makes new rows. Each stage has its own IDs. Option rows (kind 'option') are rows
-- like any other, with their position in Airtable's order, so every select field's options are recorded by ID in order.
-- Every create call's result is ALSO logged against its temporary ID in runbook_logs (failing_component = the temporary ID), the existing log.
-- Nothing here holds a credential or a record value.
CREATE TABLE load_id_map (
    temp_id TEXT NOT NULL,            -- for example P-T-tblXXXX, P-F-fldXXXX, C-F-fldXXXX, P-O-fldXXXX-selXXXX
    environment TEXT NOT NULL CHECK(environment IN ('sandbox1', 'sandbox2', 'preview', 'production', 'dev', 'uat')),
    workspace_id TEXT,                -- the Planning Workspace these IDs belong to (NULL for Core)
    workspace_key TEXT NOT NULL DEFAULT '' CHECK(workspace_key = COALESCE(workspace_id, '')),   -- part of the key: the Workspace ID, or '' for Core (migration 016)
    system TEXT NOT NULL CHECK(system IN ('planning', 'core')),
    kind TEXT NOT NULL CHECK(kind IN ('record_type', 'form', 'field', 'option')),
    base_id TEXT NOT NULL,
    table_id TEXT,                    -- the Airtable table the item belongs to
    airtable_field_id TEXT,           -- the Airtable field (NULL for a record type or form, and for fields the migration adds itself)
    parent_temp_id TEXT,              -- the record type (for a Planning field) or the field (for an option)
    position INTEGER,                 -- an option's position in Airtable's order
    name TEXT NOT NULL,               -- the name sent to Workfront
    workfront_id TEXT,                -- NULL until the create call returns; once set, the item is never created again
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'created', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,                  -- a short message with any credential removed
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (temp_id, environment, workspace_key)
);
CREATE INDEX idx_load_id_map_base ON load_id_map(base_id, environment);
CREATE INDEX idx_load_id_map_field ON load_id_map(airtable_field_id);

-- 13. The Core object type of each table (migration 011)
-- A table that has a Workfront Core presence (table_targets.target = 'planning_and_core') becomes ONE kind of Core object: a project, a request
-- or a task. That is a human decision, recorded with who, when and why. A table with no row has no Core object type yet, and the loader keeps
-- its Core form on hold until it does.
CREATE TABLE table_core_objects (
    table_id TEXT NOT NULL PRIMARY KEY,
    base_id TEXT NOT NULL,
    core_object_type TEXT NOT NULL CHECK(core_object_type IN ('project', 'request', 'task')),
    decided_by TEXT NOT NULL,         -- initials or a short name (the app has no logins)
    decided_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    reason TEXT,
    FOREIGN KEY (table_id) REFERENCES airtable_tables(table_id)
);
CREATE INDEX idx_table_core_objects_base ON table_core_objects(base_id);

-- 14. Relationships between tables, defined by the Airtable schema and stored (migration 013)
-- Relationships are DEFINED BY THE AIRTABLE SCHEMA (airtable_fields.linked_table_id and inverse_link_field_id) and are STORED here so the
-- loader and the reports read one decided answer. The tool proposes: one row per link field, with its paired field when the schema reports
-- one. Exactly one side of a two-way pair is the real Planning relationship (is_primary = 1); the other side is the reverse view. A person
-- approves (approved_by, approved_at); nothing is decided silently, and a row that is not approved keeps the loader's second pass on hold.
-- No record values are stored here.
CREATE TABLE field_relationships (
    airtable_field_id TEXT NOT NULL PRIMARY KEY,   -- the link field (multipleRecordLinks)
    base_id TEXT NOT NULL,
    from_table_id TEXT NOT NULL,                   -- the table the link field is on
    to_table_id TEXT NOT NULL,                     -- the table it links to (airtable_fields.linked_table_id)
    inverse_field_id TEXT,                         -- the paired field on the other table, when the schema reports one (NULL = one-way)
    cardinality TEXT CHECK(cardinality IN ('one', 'many')),   -- how many records this side may link (from prefers_single_record_link)
    is_primary INTEGER NOT NULL DEFAULT 1 CHECK(is_primary IN (0, 1)),   -- 1 = this side creates the relationship; 0 = the reverse view
    source TEXT NOT NULL DEFAULT 'schema' CHECK(source IN ('schema', 'manual')),
    approved_by TEXT,                              -- NULL until a person approves
    approved_at TIMESTAMP,
    reason TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    suggested_type TEXT CHECK(suggested_type IN ('one_to_many', 'many_to_one', 'one_to_one', 'many_to_many')),   -- what the tool proposed from the schema (migration 015)
    relationship_type TEXT CHECK(relationship_type IN ('one_to_many', 'many_to_one', 'one_to_one', 'many_to_many')),   -- what a person chose; NULL until they do
    tiebreaker TEXT CHECK(tiebreaker IN ('this_first', 'other_first', 'automatic')),   -- one_to_one / many_to_many only: which table loads first ('automatic' = the load order decides)
    confirmed INTEGER NOT NULL DEFAULT 0 CHECK(confirmed IN (0, 1)),   -- 1 = a person confirmed the direction (approved_by and approved_at say who and when)
    derived INTEGER NOT NULL DEFAULT 0 CHECK(derived IN (0, 1)),       -- 1 = an automatic pair the confirmed order already settles (the tool, not a person)
    auto_set INTEGER NOT NULL DEFAULT 0 CHECK(auto_set IN (0, 1)),     -- 1 = set because its partner was chosen (shown as auto-set)
    FOREIGN KEY (airtable_field_id) REFERENCES airtable_fields(field_id),
    FOREIGN KEY (from_table_id) REFERENCES airtable_tables(table_id),
    FOREIGN KEY (to_table_id) REFERENCES airtable_tables(table_id)
);
CREATE INDEX idx_field_relationships_base ON field_relationships(base_id);
CREATE INDEX idx_field_relationships_inverse ON field_relationships(inverse_field_id);

-- 15. Approved select option names and the option IDs read back from Workfront (migration 014)
-- Option names follow the Core label rules. The tool proposes a repair for a name that breaks them; a person approves it here, with who, when
-- and why. The Airtable option is identified by its stable choice ID (airtable_fields.choices_json), never by its name. An option whose name
-- breaks the rules and has no approved row stays on hold in the load plan. No record values are stored.
CREATE TABLE option_names (
    airtable_field_id TEXT NOT NULL,
    choice_id TEXT NOT NULL,          -- the Airtable select option's ID
    approved_name TEXT NOT NULL,      -- the name to create in Workfront
    approved_by TEXT NOT NULL,        -- initials or a short name (the app has no logins)
    approved_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    reason TEXT,
    PRIMARY KEY (airtable_field_id, choice_id),
    FOREIGN KEY (airtable_field_id) REFERENCES airtable_fields(field_id)
);

-- The option IDs PULLED BACK from Workfront, so what exists there can be compared with what was approved. Core: the option object (POPT, a
-- parameter option, per Workfront's API as reported by the community; not confirmed in Adobe's pages) of a custom field. Planning: the select
-- option ID of a Planning field, in a Workspace. IDs differ per stage, so a row is per Core environment or per Planning Workspace.
-- load_id_map (migration 010) records what the loader CREATED; this records what was READ BACK, with the name Workfront reports.
CREATE TABLE option_workfront_ids (
    airtable_field_id TEXT NOT NULL,
    choice_id TEXT NOT NULL,
    system TEXT NOT NULL CHECK(system IN ('core', 'planning')),
    environment TEXT NOT NULL CHECK(environment IN ('sandbox1', 'sandbox2', 'preview', 'production', 'dev', 'uat')),
    workspace_id TEXT NOT NULL DEFAULT '',   -- the Planning Workspace (empty for Core)
    workfront_option_id TEXT NOT NULL,       -- the Core POPT ID, or the Planning option ID
    workfront_name TEXT,                     -- the name Workfront reports for it
    position INTEGER,                        -- its position in Workfront's order
    pulled_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (airtable_field_id, choice_id, system, environment, workspace_id),
    FOREIGN KEY (airtable_field_id) REFERENCES airtable_fields(field_id)
);
CREATE INDEX idx_option_workfront_ids_wf ON option_workfront_ids(system, workfront_option_id);

-- 16. The record ID map (migration 017)
-- Every Airtable record gets ONE surrogate ID (an integer assigned in sorted order, so runs are repeatable: no random UUID), and everything
-- else points to it. Holds IDs, statuses, file sizes and hashes ONLY: no record value, no file name, no link.
-- 1. The registry: one row per Airtable record, the three IDs stored once.
CREATE TABLE source_records (
    source_record_uid INTEGER PRIMARY KEY AUTOINCREMENT,
    base_id TEXT NOT NULL,
    table_id TEXT NOT NULL,
    record_id TEXT NOT NULL,                  -- the Airtable record ID (recXXXX)
    first_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (base_id, table_id, record_id),    -- the same record can never be registered twice
    FOREIGN KEY (table_id) REFERENCES airtable_tables(table_id)
);
CREATE INDEX idx_source_records_table ON source_records(base_id, table_id);

-- 2. Target mappings: one row per target record. Consolidation (several source records into one target) and fan-out (one source into several
-- targets) are just more rows against the same surrogate. workspace_key is the Planning Workspace ID, or '' for Core.
CREATE TABLE target_mappings (
    mapping_id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_record_uid INTEGER NOT NULL,
    system TEXT NOT NULL CHECK(system IN ('planning', 'core')),
    environment TEXT NOT NULL CHECK(environment IN ('sandbox1', 'sandbox2', 'preview', 'production', 'dev', 'uat')),
    workspace_key TEXT NOT NULL DEFAULT '',
    target_kind TEXT NOT NULL,                -- for example 'record' (Planning) or 'project', 'request', 'task' (Core)
    target_record_id TEXT NOT NULL,           -- the new Workfront ID
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (source_record_uid, system, environment, workspace_key, target_record_id),
    FOREIGN KEY (source_record_uid) REFERENCES source_records(source_record_uid)
);
CREATE INDEX idx_target_mappings_target ON target_mappings(system, environment, target_record_id);

-- 3. Pass-completed markers: a restart reads these to know what is done and never repeats it. One row per record, pass and stage.
CREATE TABLE record_pass_markers (
    source_record_uid INTEGER NOT NULL,
    pass TEXT NOT NULL CHECK(pass IN ('records', 'links', 'attachments', 'core_backfill')),
    environment TEXT NOT NULL CHECK(environment IN ('sandbox1', 'sandbox2', 'preview', 'production', 'dev', 'uat')),
    workspace_key TEXT NOT NULL DEFAULT '',
    completed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (source_record_uid, pass, environment, workspace_key),
    FOREIGN KEY (source_record_uid) REFERENCES source_records(source_record_uid)
);

-- 4. Attachment rows: each Airtable attachment ID paired with the Core document ID, so a rerun does not upload a file twice. Airtable returns no
-- checksum, so the hash is of the file the tool downloaded (it proves the transfer and upload, not a match with the source); the API-reported size
-- is the second check. No file name and no link is stored (links expire and are not secret-free).
CREATE TABLE attachment_map (
    attachment_row_id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_record_uid INTEGER NOT NULL,
    airtable_field_id TEXT NOT NULL,
    airtable_attachment_id TEXT NOT NULL,     -- attXXXX
    environment TEXT NOT NULL CHECK(environment IN ('sandbox1', 'sandbox2', 'preview', 'production', 'dev', 'uat')),
    core_document_id TEXT,                    -- NULL until the upload returns
    api_size_bytes INTEGER,                   -- the size Airtable reported
    downloaded_bytes INTEGER,                 -- the size of the file as downloaded
    sha256 TEXT,                              -- hash of the downloaded file
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'downloaded', 'uploaded', 'failed')),
    last_error TEXT,                          -- a short message with any credential removed
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (source_record_uid, airtable_field_id, airtable_attachment_id, environment),
    FOREIGN KEY (source_record_uid) REFERENCES source_records(source_record_uid)
);

-- 17. The history of link direction decisions (migration 018)
-- field_relationships keeps only the latest decision, so every confirm, change, clear and auto-set is also appended here: who, when, why and the old
-- and new choice. Append-only. Field IDs and choices only: no record value.
CREATE TABLE link_direction_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    airtable_field_id TEXT NOT NULL,              -- the link field the event is about
    base_id TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK(event_type IN ('confirm', 'change', 'clear', 'auto_set')),   -- auto_set = the partner of a field a person chose on
    old_relationship_type TEXT,                   -- NULL when there was no decision before
    old_tiebreaker TEXT,
    new_relationship_type TEXT,                   -- NULL after a clear
    new_tiebreaker TEXT,
    actor TEXT NOT NULL,                          -- initials or a short name (the app has no logins)
    reason TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (airtable_field_id) REFERENCES airtable_fields(field_id)
);
CREATE INDEX idx_link_direction_events_field ON link_direction_events(airtable_field_id, event_id);

-- 18. Field-writer decisions and their history (migration 019)
-- The matrix of who fills each field is computed each time; what a person DECIDES about a formula-only or automation-only field is kept here (who,
-- when, why), with an append-only history. Field IDs and choices only: no record value.
CREATE TABLE field_writer_decisions (
    airtable_field_id TEXT NOT NULL PRIMARY KEY,
    base_id TEXT NOT NULL,
    decision TEXT NOT NULL CHECK(decision IN ('recompute', 'park', 'fusion_owned', 'go_stale', 'users_also_edit')),
    decided_by TEXT NOT NULL,                    -- initials or a short name (the app has no logins)
    decided_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    reason TEXT,
    FOREIGN KEY (airtable_field_id) REFERENCES airtable_fields(field_id)
);
CREATE INDEX idx_field_writer_decisions_base ON field_writer_decisions(base_id);

-- Append-only history, so a changed or cleared decision does not lose what it was (the lesson of migration 018).
CREATE TABLE field_writer_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    airtable_field_id TEXT NOT NULL,
    base_id TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK(event_type IN ('decide', 'change', 'clear')),
    old_decision TEXT,                           -- NULL when there was none before
    new_decision TEXT,                           -- NULL after a clear
    actor TEXT NOT NULL,
    reason TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (airtable_field_id) REFERENCES airtable_fields(field_id)
);
CREATE INDEX idx_field_writer_events_field ON field_writer_events(airtable_field_id, event_id);

-- 19. Where each table's Core objects are created, and the history of that decision (migration 020)
-- table_core_objects says what a table BECOMES in Core (project, request or task); this says where each new object GOES: the parent's object code and
-- ID as plain text (Workfront IDs are 32-character hex GUIDs; that check belongs to the page, not the database). A person decides; nothing is automatic.
-- Codes and IDs only: no record value.
CREATE TABLE table_core_parents (
    table_id TEXT NOT NULL PRIMARY KEY,
    base_id TEXT NOT NULL,
    parent_obj_code TEXT,
    parent_obj_id TEXT,
    decided_by TEXT NOT NULL,                    -- initials or a short name (the app has no logins)
    decided_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    reason TEXT,
    CHECK ((parent_obj_code IS NULL) = (parent_obj_id IS NULL)),
    FOREIGN KEY (table_id) REFERENCES airtable_tables(table_id)
);
CREATE INDEX idx_table_core_parents_base ON table_core_parents(base_id);

-- Append-only history of both decisions (the object type in table_core_objects, and the parent above), so a changed or cleared decision keeps what it was
-- (the lesson of migrations 018 and 019).
CREATE TABLE table_core_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    table_id TEXT NOT NULL,
    base_id TEXT NOT NULL,
    subject TEXT NOT NULL CHECK(subject IN ('object_type', 'parent')),
    event_type TEXT NOT NULL CHECK(event_type IN ('decide', 'change', 'clear')),
    old_value TEXT,                              -- NULL when there was none before; for a parent: 'PROJ:<id>'
    new_value TEXT,                              -- NULL after a clear
    actor TEXT NOT NULL,
    reason TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (table_id) REFERENCES airtable_tables(table_id)
);
CREATE INDEX idx_table_core_events_table ON table_core_events(table_id, event_id);

-- 20. The data type mapping per system: the default mapping, who set each field's type and how, and the history (migration 021, with 022 and 023)
-- Planning and Core have different type lists, so each field has two answers (field_names.target_type = Planning, core_target_type + core_display_type = Core).
-- The default mapping rows are seeded by seed() in src/draftmigrations.py (from migrations 021 and 023); a person edits a default and every edit is kept in data_type_events.
-- The default mapping: one row per (system, Airtable field type). A person may edit a default; every edit goes to data_type_events.
-- NULL default_type = the tool proposes nothing and a person must decide.
CREATE TABLE data_type_defaults (
    system TEXT NOT NULL CHECK(system IN ('planning', 'core')),
    airtable_type TEXT NOT NULL,
    default_type TEXT,                           -- Planning type, or the Core dataType
    default_display_type TEXT,                   -- Core displayType; NULL for Planning
    note TEXT,
    rule_text TEXT,                              -- the transformation rule in words (migration 023)
    updated_by TEXT NOT NULL DEFAULT 'seed',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (system, airtable_type)
);

-- Who set each field's type for each system, and how: default (taken from the mapping), override (a person chose another), import (spreadsheet).
CREATE TABLE field_type_decisions (
    airtable_field_id TEXT NOT NULL,
    system TEXT NOT NULL CHECK(system IN ('planning', 'core')),
    chosen_type TEXT NOT NULL,
    chosen_display_type TEXT,                    -- Core only
    source TEXT NOT NULL CHECK(source IN ('default', 'override', 'import')),
    decided_by TEXT NOT NULL,                    -- initials or a short name (the app has no logins)
    decided_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    reason TEXT,
    PRIMARY KEY (airtable_field_id, system),
    FOREIGN KEY (airtable_field_id) REFERENCES airtable_fields(field_id)
);

-- Append-only history (the lesson of migrations 018 and 019). A bulk update shares one batch_id. Default edits have airtable_field_id = NULL.
-- 'clear' also records a value that was not on the allowed list and was removed (the old value is kept here, so nothing is lost).
CREATE TABLE data_type_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT,
    airtable_field_id TEXT,
    system TEXT NOT NULL CHECK(system IN ('planning', 'core')),
    airtable_type TEXT,                          -- set on default edits
    event_type TEXT NOT NULL CHECK(event_type IN ('set', 'change', 'clear', 'default_change')),
    old_type TEXT,
    old_display_type TEXT,
    new_type TEXT,
    new_display_type TEXT,
    source TEXT,
    actor TEXT NOT NULL,
    reason TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_data_type_events_field ON data_type_events(airtable_field_id, event_id);

CREATE INDEX idx_data_type_events_batch ON data_type_events(batch_id);

-- 21. Lookup lists: select fields authorized to become a record type of their own, and the history (migration 024)
-- A lookup list: the name of the record type to be created in Planning. The name is a Planning name and follows the Planning naming rules (checked by the app).
CREATE TABLE lookup_lists (
    list_id INTEGER PRIMARY KEY AUTOINCREMENT,
    base_id TEXT NOT NULL,
    list_name TEXT NOT NULL,
    created_by TEXT NOT NULL,                    -- initials or a short name (the app has no logins)
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    reason TEXT
);

-- The latest decision per select field: this field's options go to this list. A field with no row stays an ordinary select field.
-- Several fields may share one list.
CREATE TABLE field_lookup_decisions (
    airtable_field_id TEXT NOT NULL PRIMARY KEY,
    list_id INTEGER NOT NULL,
    decided_by TEXT NOT NULL,
    decided_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    reason TEXT,
    FOREIGN KEY (airtable_field_id) REFERENCES airtable_fields(field_id),
    FOREIGN KEY (list_id) REFERENCES lookup_lists(list_id)
);

-- Append-only history (the lesson of migrations 018 and 019): rows are never updated or deleted. A bulk change shares one batch_id.
CREATE TABLE lookup_list_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT,
    base_id TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK(event_type IN ('list_create', 'list_rename', 'list_delete', 'assign', 'unassign')),
    list_id INTEGER,
    airtable_field_id TEXT,
    old_list_id INTEGER,
    old_name TEXT,
    new_name TEXT,
    actor TEXT NOT NULL,
    reason TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_lookup_list_events_field ON lookup_list_events(airtable_field_id, event_id);

CREATE INDEX idx_lookup_list_events_batch ON lookup_list_events(batch_id);

-- 22. The field results of a Git-R-Done run (migration 025)
CREATE TABLE emergency_field_results (
    result_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,                  -- one Go run: E<UTC start as yyyymmddThhmmssZ>-<Airtable table ID>
    run_at TIMESTAMP NOT NULL,             -- when the run started (UTC)
    base_id TEXT NOT NULL,
    table_id TEXT NOT NULL,
    airtable_field_id TEXT NOT NULL,
    airtable_field_name TEXT NOT NULL,
    airtable_type TEXT NOT NULL,
    planning_name TEXT,                    -- the Planning name the naming rules suggest (a suggestion for the crosswalk; the name SENT is the Airtable name, or PRE- + it)
    core_name TEXT,                        -- the suggested Core name
    label_name TEXT,                       -- the suggested Core label
    attempted_planning_type TEXT,          -- the Planning type tried first
    outcome TEXT NOT NULL CHECK(outcome IN ('clean', 'pre-converted', 'skipped', 'failed')),
    planning_field_id TEXT,                -- the Planning field ID (also in load_id_map, against the Airtable field ID)
    error_code TEXT,                       -- Planning's error code for the refused attempt
    error_text TEXT,                       -- a short message with any credential removed
    max_length INTEGER,                    -- the longest value, in characters (a number only; the values themselves are never kept)
    cardinality INTEGER,                   -- from the profile (airtable_fields.cardinality)
    null_count INTEGER,
    total_records INTEGER,
    option_list TEXT,                      -- JSON array of the select options' names (schema metadata)
    formula_definition TEXT,               -- the formula, or the lookup or rollup definition in words
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (run_id, airtable_field_id)
);

CREATE INDEX idx_emergency_results_table ON emergency_field_results(base_id, table_id, run_at);

-- 23. The Core fields created by the Core fields in bulk page (migration 026)
CREATE TABLE core_field_crosswalk (
    crosswalk_id INTEGER PRIMARY KEY AUTOINCREMENT,
    environment TEXT NOT NULL CHECK(environment IN ('sandbox1', 'sandbox2', 'preview', 'production')),
    airtable_field_id TEXT NOT NULL,       -- the field_id column of the upload (an Airtable field ID); several rows may share it
    workfront_name TEXT NOT NULL,
    workfront_label TEXT,
    workfront_data_type TEXT NOT NULL,     -- CURC, DATE, NMBR or TEXT
    workfront_display_type TEXT NOT NULL,  -- CHCK or TEXT
    workfront_description TEXT,
    workfront_is_required INTEGER NOT NULL DEFAULT 0 CHECK(workfront_is_required IN (0, 1)),
    parameter_id TEXT NOT NULL,            -- the Core PARAM ID Workfront returned
    last_update_date TEXT,                 -- the parameter's lastUpdateDate as Workfront reported it
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (environment, parameter_id),
    UNIQUE (environment, airtable_field_id, workfront_name)
);
CREATE INDEX idx_core_field_crosswalk_env ON core_field_crosswalk(environment, airtable_field_id);

-- 24. The calculated fields page (migration 027): Airtable formulas translated into Workfront Core calculated fields. Metadata only (formula and expression text,
-- statuses, IDs, call outcomes). One Core field (PARAM) may be shared by several Airtable formula fields and placed on several custom forms (CTGY), each placement
-- (CTGYPA) with its own expression, so calc_formula_crosswalk is keyed by (environment, category_id, parameter_id).
-- One row per preflight run: what was chosen, who approved it, and the fingerprints used to detect drift before a push.
CREATE TABLE calc_preflight_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    environment TEXT NOT NULL CHECK(environment IN ('sandbox1', 'sandbox2', 'preview', 'production')),
    base_id TEXT NOT NULL,
    table_id TEXT NOT NULL,
    category_id TEXT NOT NULL,             -- the Core CTGY (custom form) ID chosen for this run
    category_name TEXT,                    -- its name as Workfront reported it, for display
    run_at TEXT NOT NULL,                  -- UTC
    run_by TEXT NOT NULL,
    schema_hash TEXT NOT NULL,             -- fingerprint of the table's formula fields (ID, formula text, result type) at preflight time
    crosswalk_hash TEXT NOT NULL,          -- fingerprint of the crosswalk rows the run used (core_field_crosswalk, calc_formula_crosswalk)
    state TEXT NOT NULL DEFAULT 'preflight' CHECK(state IN ('preflight', 'approved', 'pushing', 'pushed', 'superseded')),
    approved_by TEXT,
    approved_at TEXT,
    approval_reason TEXT
);
CREATE INDEX idx_calc_preflight_runs_table ON calc_preflight_runs(environment, table_id, run_id);

-- One row per formula per run: the outcome of the preflight (the approved snapshot the push reads, and the audit trail).
CREATE TABLE calc_preflight_items (
    item_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    formula_field_id TEXT NOT NULL,        -- the Airtable field ID of the formula field
    status TEXT NOT NULL CHECK(status IN ('TRANSLATABLE', 'BLOCKED_MISSING_REFERENCE', 'BLOCKED_UNSUPPORTED_FUNCTION', 'BLOCKED_DEPENDENCY')),
    reason TEXT,
    source_formula TEXT,                   -- the Airtable formula as stored (the snapshot)
    referenced_field_ids TEXT,             -- JSON array
    functions_found TEXT,                  -- JSON array of distinct function names, sorted
    depends_on TEXT,                       -- JSON array: formula field IDs this one reads
    push_order INTEGER,                    -- dependency order, 1 first
    translated_expression TEXT,            -- the Workfront expression for THIS form (NULL when blocked)
    target_name TEXT,                      -- the Core field name (the API name; the shared field's name when several Airtable fields consolidate)
    target_label TEXT,
    workfront_data_type TEXT,              -- result type of the PARAM (set when the PARAM is created; a reused PARAM keeps its own)
    workfront_display_type TEXT,
    reuse_parameter_id TEXT,               -- the PARAM already in Core under target_name (shared field): the push does not create it, it only places it on this form
    FOREIGN KEY (run_id) REFERENCES calc_preflight_runs(run_id),
    UNIQUE (run_id, formula_field_id)
);

-- Durable record of every placement of a calculated field on a form: one row per (environment, form, field). This is what the crosswalk of migration 026 cannot say:
-- the same parameter_id appears on several forms, each with its own expression and its own CTGYPA.
CREATE TABLE calc_formula_crosswalk (
    placement_id INTEGER PRIMARY KEY AUTOINCREMENT,
    environment TEXT NOT NULL CHECK(environment IN ('sandbox1', 'sandbox2', 'preview', 'production')),
    category_id TEXT NOT NULL,             -- CTGY: the custom form this placement is on
    parameter_id TEXT NOT NULL,            -- PARAM: the (possibly shared) calculated field
    ctgypa_id TEXT,                        -- CTGYPA: the field-on-form association (NULL until the field is attached)
    airtable_field_id TEXT NOT NULL,       -- the Airtable formula field this placement came from
    airtable_table_id TEXT NOT NULL,
    workfront_name TEXT NOT NULL,
    expression TEXT,                       -- the expression last written to this CTGYPA (NULL until step 3)
    source_run_id INTEGER,                 -- the approved preflight run that produced it
    created_at TEXT,
    updated_at TEXT,
    UNIQUE (environment, category_id, parameter_id),
    UNIQUE (environment, category_id, airtable_field_id),
    FOREIGN KEY (source_run_id) REFERENCES calc_preflight_runs(run_id)
);
CREATE INDEX idx_calc_formula_crosswalk_param ON calc_formula_crosswalk(environment, parameter_id);

-- Push progress per item, so a retry touches only the failed ones. The IDs live in calc_formula_crosswalk once known.
CREATE TABLE calc_push_items (
    item_id INTEGER PRIMARY KEY,           -- the calc_preflight_items row
    step_done TEXT NOT NULL DEFAULT 'none' CHECK(step_done IN ('none', 'created', 'attached', 'expression_written', 'verified')),
    last_error TEXT,                       -- cleaned message, never a token
    updated_at TEXT,
    FOREIGN KEY (item_id) REFERENCES calc_preflight_items(item_id)
);

-- Every Workfront call the push makes (separate from api_call_log, which is the Airtable call log).
CREATE TABLE calc_push_log (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    item_id INTEGER,
    step TEXT NOT NULL,                    -- create_param, read_form, attach_param, read_association, write_expression, verify
    http_method TEXT NOT NULL,
    endpoint TEXT NOT NULL,                -- path only, never headers or token
    sent_at TEXT NOT NULL,                 -- UTC
    received_at TEXT,
    http_status INTEGER,
    success INTEGER NOT NULL CHECK(success IN (0, 1)),
    error_message TEXT,                    -- cleaned
    FOREIGN KEY (run_id) REFERENCES calc_preflight_runs(run_id)
);
CREATE INDEX idx_calc_push_log_run ON calc_push_log(run_id, log_id);

-- 25. The list of valid custom forms of the calculated fields page (migration 028): the last accepted upload (category_id, name). Metadata only. One list for the whole tool.
CREATE TABLE calc_valid_forms (
    category_id TEXT PRIMARY KEY,          -- the Core CTGY ID
    name TEXT NOT NULL,                    -- the form's name as the uploaded list gives it
    position INTEGER NOT NULL,             -- the row order of the upload, so the list comes back in the same order
    uploaded_at TEXT NOT NULL,             -- UTC
    source_filename TEXT                   -- the name of the uploaded file, for display only
);

-- 26. The decisions of the re-key step (migration 029): who decided, when and why, and for each record type the IDs involved and the outcome. Only ever added to. No record value, no credential.
CREATE TABLE rekey_decisions (
    decision_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,                  -- one re-key run: R<UTC start as yyyymmddThhmmssZ>-<Airtable base ID>
    decided_at TIMESTAMP NOT NULL,         -- when the run started (UTC)
    decided_by TEXT NOT NULL,              -- the person's initials or short name, as typed on the page
    reason TEXT NOT NULL,                  -- why, in the person's words (plain text, at most 500 characters)
    base_id TEXT NOT NULL,
    environment TEXT NOT NULL,             -- the Planning stage (dev)
    workspace_key TEXT NOT NULL,           -- the Planning Workspace ID
    table_id TEXT NOT NULL,                -- the Airtable table
    record_type_id TEXT,                   -- the Planning record type
    airtable_field_id TEXT,                -- the field that was the primary field in Airtable
    planning_field_id TEXT,                -- the Planning field it became, which was made the primary field
    previous_primary_field_id TEXT,        -- the primary field the record type had before (AirtableRecordId after a Git-R-Done run)
    outcome TEXT NOT NULL CHECK(outcome IN ('rekeyed', 'skipped', 'failed')),
    detail TEXT,                           -- a short message with any credential removed: why it was skipped or failed
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (run_id, table_id)
);
CREATE INDEX idx_rekey_decisions_table ON rekey_decisions(base_id, table_id, decided_at);

-- 27. The action log of the Run everything orchestrator (migration 031): the runs (written at start), their events, every step with its outcome class and input fingerprint, and a
-- person's requests to try one step again. Only ever added to. IDs, counts, hashes, classes, error codes and short scrubbed text: no record value, no file name, no credential.
CREATE TABLE orchestrator_runs (
    run_id TEXT NOT NULL PRIMARY KEY,      -- R<UTC start as yyyymmddThhmmssZ>
    run_at TIMESTAMP NOT NULL,             -- when the run started (UTC)
    base_id TEXT NOT NULL,
    environment TEXT NOT NULL CHECK(environment IN ('dev', 'uat', 'production')),   -- the Planning stage
    workspace_key TEXT NOT NULL,           -- the Planning Workspace ID
    resumed_from_run_id TEXT,              -- Resume only: the run this one continues (its finished steps are not repeated)
    round_cap INTEGER NOT NULL,            -- the constant in force for this run (5 today)
    ignore_memory INTEGER NOT NULL DEFAULT 0 CHECK(ignore_memory IN (0, 1)),       -- 1: "Ignore failure memory" was ticked, every step ran once
    actor_name TEXT NOT NULL,              -- who pressed Go, as entered on the page (the app has no logins)
    actor_initials TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_orchestrator_runs_ws ON orchestrator_runs(environment, workspace_key, run_at);

CREATE TABLE orchestrator_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    event TEXT NOT NULL CHECK(event IN ('run_started', 'round_started', 'phase_started', 'phase_finished', 'round_finished', 'cancel_requested', 'run_ended')),
    at TIMESTAMP NOT NULL,                 -- when it happened (UTC)
    round INTEGER,                         -- round and phase events
    phase TEXT CHECK(phase IS NULL OR phase IN ('A', 'B')),                       -- phase events
    seconds REAL,                          -- *_finished and run_ended: the duration, from a monotonic clock (never the wall clock)
    status TEXT CHECK(status IS NULL OR status IN ('converged', 'stopped_no_progress', 'round_cap', 'cancelled', 'failed', 'stale', 'ended_by_person')),   -- run_ended only
    progress INTEGER CHECK(progress IS NULL OR progress IN (0, 1)),               -- round_finished: 1 when the round loaded, linked, created or finished anything new
    rounds_run INTEGER,                    -- run_ended: the totals
    tables_done INTEGER,
    tables_not_done INTEGER,
    steps_run INTEGER,
    steps_skipped INTEGER,
    actor_name TEXT,                       -- cancel_requested and ended_by_person: who
    actor_initials TEXT,
    detail TEXT,                           -- short scrubbed text (the reason a person gave, the failure of a failed run); at most 500 characters
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (run_id) REFERENCES orchestrator_runs(run_id)
);
CREATE INDEX idx_orchestrator_events_run ON orchestrator_events(run_id, event_id);

CREATE TABLE orchestrator_steps (
    step_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    base_id TEXT NOT NULL,
    environment TEXT NOT NULL CHECK(environment IN ('dev', 'uat', 'production')),  -- here as well as on the run, for the bypass index
    workspace_key TEXT NOT NULL,
    round INTEGER NOT NULL CHECK(round >= 1),
    phase TEXT NOT NULL CHECK(phase IN ('A', 'B')),                                -- A: run_table (record type, fields, records); B: run_links
    table_id TEXT NOT NULL,                -- the Airtable table
    action TEXT NOT NULL CHECK(action IN ('run_table', 'run_links')),
    started_at TIMESTAMP NOT NULL,         -- UTC
    finished_at TIMESTAMP,                 -- UTC
    seconds REAL,                          -- from a monotonic clock
    outcome_class TEXT NOT NULL CHECK(outcome_class IN ('done', 'transient', 'waiting', 'partial', 'needs_decision', 'data', 'structural', 'cancelled', 'skipped')),
    fingerprint TEXT NOT NULL,             -- SHA-256 (hex) over the named components below
    fingerprint_parts_json TEXT NOT NULL,  -- JSON object, sorted keys: component name -> hash or count (never a value)
    calls INTEGER NOT NULL DEFAULT 0,      -- Workfront calls the step made
    calls_failed INTEGER NOT NULL DEFAULT 0,
    records_done INTEGER NOT NULL DEFAULT 0,
    records_waiting INTEGER NOT NULL DEFAULT 0,
    records_failed INTEGER NOT NULL DEFAULT 0,
    links_set INTEGER NOT NULL DEFAULT 0,
    links_waiting INTEGER NOT NULL DEFAULT 0,
    references_created INTEGER NOT NULL DEFAULT 0,
    error_codes TEXT,                      -- comma list of error codes only (HTTP statuses and Planning codes), sorted
    detail TEXT,                           -- short scrubbed text: the causes, field and table names and counts only (at most 500 characters)
    skipped_because_run_id TEXT,           -- 'skipped' only: the run whose failure had the same fingerprint
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (run_id) REFERENCES orchestrator_runs(run_id)
);
CREATE INDEX idx_orchestrator_steps_bypass ON orchestrator_steps(environment, workspace_key, table_id, action, step_id);
CREATE INDEX idx_orchestrator_steps_run ON orchestrator_steps(run_id, step_id);

-- A person's "try this step again": the fix was made where the fingerprint cannot see it (a clashing name removed in Planning, a reference field deleted by hand). The latest
-- request for a stage, Workspace, table and action is one component of that step's fingerprint, so a new request changes the fingerprint and the step runs once more. Narrower than
-- "Ignore failure memory", which reruns every step. Who, when and why are kept (a human decision, CLAUDE.md).
CREATE TABLE orchestrator_retry_requests (
    request_id INTEGER PRIMARY KEY AUTOINCREMENT,
    requested_at TIMESTAMP NOT NULL,       -- UTC
    base_id TEXT NOT NULL,
    environment TEXT NOT NULL CHECK(environment IN ('dev', 'uat', 'production')),
    workspace_key TEXT NOT NULL,
    table_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('run_table', 'run_links')),
    actor_name TEXT NOT NULL,
    actor_initials TEXT NOT NULL,
    reason TEXT NOT NULL,                  -- what the person fixed (scrubbed, at most 500 characters)
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_orchestrator_retry_step ON orchestrator_retry_requests(environment, workspace_key, table_id, action, request_id);
'''


def _split_statements(ddl):
    out, buf = [], ""
    for line in ddl.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            out.append(buf.strip())
            buf = ""
    return out


def _parse_ddl():
    stmts = []  # (kind, table, sql)
    for sql in _split_statements(DDL):
        m = re.search(r"CREATE\s+TABLE\s+(\w+)", sql, re.I)
        if m:
            stmts.append(("table", m.group(1), sql))
            continue
        m = re.search(r"CREATE\s+INDEX\s+\w+\s+ON\s+(\w+)", sql, re.I)
        if m:
            stmts.append(("index", m.group(1), sql))
    return stmts


DDL_STATEMENTS = _parse_ddl()
EXPECTED_TABLES = [t for k, t, _ in DDL_STATEMENTS if k == "table"]


def _expected_columns():
    mem = sqlite3.connect(":memory:")
    mem.executescript(DDL)
    cols = {t: [r[1] for r in mem.execute('PRAGMA table_info("%s")' % t)] for t in EXPECTED_TABLES}
    mem.close()
    return cols


EXPECTED_COLUMNS = _expected_columns()

# --------------------------------------------------------------------------
# Errors, time, config, token hygiene
# --------------------------------------------------------------------------


class AppError(Exception):
    def __init__(self, message, status=400, extra=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.extra = extra or {}


class DbError(AppError):
    def __init__(self, message):
        super().__init__(message, status=500)


class ApiError(AppError):
    def __init__(self, message, http_status=None, detail=None):
        super().__init__(message, status=502, extra={"http_status": http_status})
        self.http_status = http_status
        self.detail = detail


class Cancelled(Exception):
    pass


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


_cfg_cache = {"mtime": None, "cfg": None, "err": None}
_cfg_lock = threading.Lock()


def load_config():
    """Returns (config dict, problem message or None). Re-reads when the file changes."""
    with _cfg_lock:
        try:
            mtime = os.path.getmtime(CONFIG_PATH)
        except OSError:
            mtime = None
        if _cfg_cache["cfg"] is not None and _cfg_cache["mtime"] == mtime:
            return _cfg_cache["cfg"], _cfg_cache["err"]
        cfg = dict(_EMPTY_CFG)
        err = None
        if mtime is None:
            err = ("config.json was not found next to server.py. Copy config.example.json to "
                   "config.json, paste your Airtable personal access token into it, then reload this page.")
        else:
            try:
                with open(CONFIG_PATH, encoding="utf-8-sig") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    raise ValueError("not an object")
                token = str(data.get("token") or data.get("airtable_pat") or "").strip()   # old key still accepted
                if not token or "REPLACE" in token.upper() or "PASTE" in token.upper():
                    err = ("config.json has no Airtable token yet. Paste your personal access token into "
                           "the \"token\" value, save the file, then reload this page.")
                    token = ""
                scopes = [str(x) for x in data.get("scopes") or [] if isinstance(x, str)]
                bases = []
                for b in data.get("bases") or []:
                    if isinstance(b, dict) and BASE_ID_RE.match(str(b.get("baseId") or "")) \
                            and "XXXX" not in str(b.get("baseId")).upper():
                        bases.append({"name": str(b.get("name") or "")[:80], "baseId": str(b["baseId"])})
                try:
                    rps = float(data.get("requests_per_second") or MAX_RPS)
                except (TypeError, ValueError):
                    rps = MAX_RPS
                rps = min(max(rps, 0.5), MAX_RPS)   # Airtable allows 5 per second per base
                cfg = {"airtable_pat": token, "db_path": str(data.get("db_path") or "").strip(),
                       "scopes": scopes, "bases": bases, "requests_per_second": rps,
                       "extract_dir": str(data.get("extract_dir") or "").strip()}
            except (OSError, ValueError):
                err = ("config.json could not be read. It must be valid JSON like "
                       "{\"token\": \"pat...\", \"bases\": [{\"name\": \"...\", \"baseId\": \"app...\"}]}.")
        _cfg_cache.update(mtime=mtime, cfg=cfg, err=err)
        return cfg, err


def get_token():
    return load_config()[0]["airtable_pat"]


_PAT_RE = re.compile(r"pat[A-Za-z0-9]{6,}\.[A-Za-z0-9]{20,}")
_BEARER_RE = re.compile(r"Bearer\s+[^\s'\"]+", re.I)


def scrub(text):
    """Remove anything that looks like the token from a string."""
    s = str(text)
    tok = get_token()
    if tok:
        s = s.replace(tok, "[token hidden]")
    s = _PAT_RE.sub("[token hidden]", s)
    s = _BEARER_RE.sub("Bearer [hidden]", s)
    return s


# --------------------------------------------------------------------------
# Database access
# --------------------------------------------------------------------------
STATE = {"db_path": None}
_state_lock = threading.Lock()


def resolve_path(raw):
    p = (raw or "").strip().strip('"').strip("'")
    if not p:
        raise AppError("Enter the path of a SQLite file first.")
    p = os.path.expanduser(p)
    if not os.path.isabs(p):
        p = os.path.join(BASE_DIR, p)
    return os.path.abspath(p)


def _open(path):
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def db(path=None):
    path = path or STATE["db_path"]
    if not path:
        raise AppError("No database is connected yet. Complete step 1 first.")
    try:
        conn = _open(path)
    except sqlite3.Error as e:
        raise DbError("Could not open the database: %s" % scrub(e))
    try:
        yield conn
    finally:
        conn.close()


def inspect_db(conn):
    present = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    missing = [t for t in EXPECTED_TABLES if t not in present]
    column_problems = []
    for t in EXPECTED_TABLES:
        if t in present:
            have = {r[1] for r in conn.execute('PRAGMA table_info("%s")' % t)}
            lacking = [c for c in EXPECTED_COLUMNS[t] if c not in have]
            if lacking:
                column_problems.append({"table": t, "missing_columns": lacking})
    counts = {t: conn.execute('SELECT COUNT(*) FROM "%s"' % t).fetchone()[0]
              for t in EXPECTED_TABLES if t in present}
    fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    pend = draftmigrations.pending(conn) if "field_names" in present else []   # drafts 021 to 023: reported, never blocking
    return {"missing_tables": missing, "column_problems": column_problems,
            "counts": counts, "foreign_keys": bool(fk),
            "pending_migrations": pend, "pending_message": draftmigrations.describe(pend)}


def _apply_pending(conn, info, path, backup=True):
    """Apply the draft migrations the database still lacks (draftmigrations: 021 to 033, additive and repeatable) and inspect again. Only the Update button (api_db_update)
    and a database api_db_create has just made get here; connecting never does. A backup copy is made
    FIRST (beside the database, in backups/, named to the second); if the copy cannot be made nothing is applied. If a migration cannot be applied the database is left as it
    was, the pending list stays, and the reason is added to the message."""
    if not info["pending_migrations"]:
        return info
    try:
        copy = draftmigrations.backup_before_update(conn, path) if backup else None   # a database this call has just created holds nothing to lose
    except (OSError, sqlite3.Error) as e:
        return dict(info, pending_message="%s Nothing was applied because the backup copy could not be made: %s" % (info["pending_message"], scrub(e)))
    try:
        ran = draftmigrations.apply(conn)
    except (ValueError, sqlite3.Error) as e:
        return dict(info, backup_file=copy, pending_message="%s Reason: %s" % (info["pending_message"], scrub(e)))
    return dict(inspect_db(conn), applied_migrations=ran, backup_file=copy)


def _connect_result(path, info):
    ready = not info["missing_tables"] and not info["column_problems"]
    if ready:
        with _state_lock:
            STATE["db_path"] = path
    return dict(info, exists=True, path=path, ready=ready)


def api_db_connect(body):
    path = resolve_path(body.get("path"))
    if os.path.isdir(path):
        raise AppError("That path is a folder. Enter the full path of a .db or .sqlite file.")
    if not os.path.exists(path):
        parent = os.path.dirname(path)
        if not os.path.isdir(parent):
            raise AppError("The folder %s does not exist. Create it first or choose another path." % parent)
        return {"exists": False, "path": path, "ready": False,
                "message": "That file does not exist yet. You can create it with the finalized schema."}
    try:
        with db(path) as conn:
            info = inspect_db(conn)   # connecting only reports; the Update button (api_db_update) is the one thing that backs up and applies
    except sqlite3.DatabaseError:
        raise AppError("That file exists but is not a SQLite database (or is damaged). Choose another file.")
    result = _connect_result(path, info)
    if info["column_problems"]:
        result["message"] = ("Some existing tables do not have the expected columns. This app never alters "
                             "existing tables. Run: python sql/apply_migrations.py <this database file> "
                             "(see the README), or choose a new file.")
    return result


def api_db_update(body):
    """The Update button on Setup, shown when a connected database is out of date: back the file up (beside it, in backups/, named to the second), then apply the pending
    migrations. This is the ONLY path that takes a backup, and nothing else changes an existing database's structure."""
    path = resolve_path(body.get("path"))
    if os.path.isdir(path) or not os.path.exists(path):
        raise AppError("That is not an existing database file. Connect to it first.")
    try:
        with db(path) as conn:
            before = inspect_db(conn)
            if not before["pending_migrations"]:
                info = before
            else:
                info = _apply_pending(conn, before, path)
    except sqlite3.DatabaseError:
        raise AppError("That file exists but is not a SQLite database (or is damaged). Choose another file.")
    result = _connect_result(path, info)
    if info.get("applied_migrations"):
        result["message"] = "Updated: applied migration(s) %s (additive: new tables and columns only)." % ", ".join("%03d" % n for n in info["applied_migrations"])
    return result


def api_db_create(body):
    path = resolve_path(body.get("path"))
    if os.path.isdir(path):
        raise AppError("That path is a folder. Enter the full path of a file.")
    parent = os.path.dirname(path)
    if not os.path.isdir(parent) and os.path.abspath(parent) == os.path.join(BASE_DIR, "db"):
        try:
            os.makedirs(parent, exist_ok=True)   # the app's own db folder is created for you
        except OSError as e:
            raise AppError("Could not create the folder %s: %s" % (parent, scrub(e)))
    if not os.path.isdir(parent):
        raise AppError("The folder %s does not exist. Create it first or choose another path." % parent)
    try:
        with db(path) as conn:
            present = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            to_create = [t for t in EXPECTED_TABLES if t not in present]
            with conn:
                for kind, table, sql in DDL_STATEMENTS:
                    if table in to_create:
                        conn.execute(sql)
            if "data_type_defaults" in to_create:
                draftmigrations.seed(conn)   # the view and the default type mapping (migrations 022, 021, 023)
            info = _apply_pending(conn, inspect_db(conn), path, backup=False)
    except sqlite3.DatabaseError as e:
        raise DbError("Could not create the tables: %s. Nothing was changed." % scrub(e))
    result = _connect_result(path, info)
    result["created_tables"] = to_create
    return result


def api_status(_q=None):
    cfg, err = load_config()
    return {
        "version": APP_VERSION,
        "token_configured": bool(cfg["airtable_pat"]),
        "config_problem": err,
        "default_db_path": cfg["db_path"],
        "bases": cfg["bases"],
        "scopes": cfg["scopes"],
        "requests_per_second": cfg["requests_per_second"],
        "extract_dir": extract_dir(),
        "db_path": STATE["db_path"],
        "expected_tables": EXPECTED_TABLES,
        "custom_api_base": AIRTABLE_API_BASE != "https://api.airtable.com",
    }


def api_db_counts(_q=None):
    with db() as conn:
        return inspect_db(conn)


# --------------------------------------------------------------------------
# Logging helpers (api_call_log, runbook_logs)
# --------------------------------------------------------------------------


def log_api_attempt(row):
    try:
        with db() as conn:
            with conn:
                conn.execute(
                    """INSERT INTO api_call_log(timestamp, source_system, purpose, http_method, endpoint,
                       base_id, table_id, attempt, http_status, success, duration_ms, records_returned,
                       error_message) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (utc_now(), "Airtable", row["purpose"], row["method"], row["endpoint"], row["base_id"],
                     row["table_id"], row["attempt"], row["http_status"], row["success"], row["duration_ms"],
                     row["records_returned"], row["error_message"]))
    except sqlite3.Error as e:
        raise DbError("Database write failed while recording an API call: %s. The operation was stopped." % scrub(e))


def write_runbook(component, message, root_cause=None, mitigation=None, preventative=None,
                  status="OPEN", conn=None, timestamp=None):
    sql = """INSERT INTO runbook_logs(timestamp, source_system, failing_component, error_message,
             root_cause_summary, mitigation_steps_taken, preventative_action, status)
             VALUES (?,?,?,?,?,?,?,?)"""
    args = (timestamp or utc_now(), "Airtable", component, scrub(message), root_cause, mitigation, preventative,
            status)
    try:
        if conn is not None:
            conn.execute(sql, args)
        else:
            with db() as c:
                with c:
                    c.execute(sql, args)
    except sqlite3.Error as e:
        raise DbError("Database write failed while writing the runbook: %s" % scrub(e))


# --------------------------------------------------------------------------
# The single outbound API function
# --------------------------------------------------------------------------
_rate_lock = threading.Lock()
_next_slot = {}


def _throttle(base_id):
    key = base_id or "_none"
    with _rate_lock:
        now = time.monotonic()
        slot = max(now, _next_slot.get(key, 0.0))
        _next_slot[key] = slot + 1.0 / load_config()[0]["requests_per_second"]
    wait = slot - now
    if wait > 0:
        time.sleep(wait)


class RunStats:
    def __init__(self):
        self.lock = threading.Lock()
        self.calls = self.success = self.failure = 0

    def add(self, ok):
        with self.lock:
            self.calls += 1
            if ok:
                self.success += 1
            else:
                self.failure += 1

    def as_dict(self):
        with self.lock:
            return {"calls": self.calls, "success": self.success, "failure": self.failure}


SCOPES = {"schema_fetch": "schema.bases:read", "profile_page": "data.records:read", "attachment_links": "data.records:read"}


def explain(status, purpose, attempts):
    scope = SCOPES.get(purpose, "the required scope")
    if status is None:
        return ("Could not reach Airtable (network error or timeout) after %d attempt(s). Check your internet "
                "connection, VPN or proxy, then try again." % attempts)
    if status == 401:
        return ("Airtable rejected the token (401). It is invalid, expired or revoked. Create a new personal "
                "access token and update config.json, then restart the server.")
    if status == 403:
        return ("Airtable refused access (403). This usually means the token does not have access to this base, "
                "or it is missing the %s scope. Edit the token at airtable.com/create/tokens, add the base and "
                "scope, and retry." % scope)
    if status == 404:
        return ("Airtable could not find that base or table (404). Check the ID. Airtable also answers 404 when "
                "the token cannot see the base.")
    if status == 422:
        return ("Airtable rejected the request as invalid (422). The base or table may use a feature this "
                "request does not support. See the call log for Airtable's message.")
    if status == 429:
        return ("Airtable is rate limiting requests (429) and all %d attempts were used. Wait a minute and run "
                "it again." % attempts)
    if 500 <= status < 600:
        return ("Airtable had a server problem (%d) and all %d attempts were used. Try again later." % (status, attempts))
    return "Airtable returned an unexpected status (%s). See the call log for details." % status


def _short(text, n=500):
    t = scrub(text)
    return t if len(t) <= n else t[:n] + "..."


def _airtable_message(raw):
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
        err = data.get("error")
        if isinstance(err, dict):
            return "%s: %s" % (err.get("type", "error"), err.get("message", ""))
        if err:
            return str(err)
    except (ValueError, AttributeError):
        pass
    return raw.decode("utf-8", "replace")[:300]


def _retry_after_seconds(value):
    try:
        return max(0.0, min(float(value), RETRY_AFTER_CAP))
    except (TypeError, ValueError):
        return None


class _BadBody(Exception):
    pass


def api_call(*, purpose, path, query=None, base_id=None, table_id=None, stats=None, cancel=None,
             records_key=None):
    """GET one Airtable endpoint. Every attempt is written to api_call_log.
    Retries 429, 5xx and network errors with exponential backoff. Fails fast on 4xx others.
    On final failure writes a runbook_logs row and raises ApiError."""
    token = get_token()
    if not token:
        raise AppError("No Airtable token is configured. Edit config.json (see the setup message) and reload.")
    url = AIRTABLE_API_BASE + path + ("?" + urlencode(query) if query else "")
    status = None
    msg = None
    attempt = 0
    for attempt in range(1, MAX_ATTEMPTS + 1):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        _throttle(base_id)
        t0 = time.monotonic()
        status, ok, nrec, msg, retry_after, body, retryable = None, 0, None, None, None, None, False
        try:
            req = urllib.request.Request(url, method="GET", headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/json",
                "User-Agent": "airtable-migration-control/1.0"})
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                status = resp.status
                raw = resp.read()
            try:
                body = json.loads(raw.decode("utf-8"))
            except ValueError:
                raise _BadBody()
            ok = 1
            if records_key and isinstance(body, dict):
                nrec = len(body.get(records_key) or [])
        except urllib.error.HTTPError as e:
            status = e.code
            retry_after = e.headers.get("Retry-After") if e.headers else None
            try:
                raw = e.read(4000)
            except Exception:
                raw = b""
            msg = "HTTP %s %s" % (status, _airtable_message(raw))
            retryable = status == 429 or 500 <= status < 600
        except _BadBody:
            msg = "Airtable returned a response that was not valid JSON."
        except (urllib.error.URLError, socket.timeout, TimeoutError, http.client.HTTPException, OSError) as e:
            reason = getattr(e, "reason", e)
            msg = "Network error (%s): %s" % (type(reason).__name__, reason)
            status = None
            retryable = True
        duration = int((time.monotonic() - t0) * 1000)
        log_api_attempt({"purpose": purpose, "method": "GET", "endpoint": path, "base_id": base_id,
                         "table_id": table_id, "attempt": attempt, "http_status": status, "success": ok,
                         "duration_ms": duration, "records_returned": nrec,
                         "error_message": _short(msg) if msg else None})
        if stats is not None:
            stats.add(bool(ok))
        if ok:
            return body
        if not retryable or attempt == MAX_ATTEMPTS:
            break
        delay = _retry_after_seconds(retry_after)
        if delay is None:
            delay = min(BACKOFF_BASE * (2 ** (attempt - 1)), BACKOFF_CAP) * (1 + 0.25 * random())
        if cancel is not None:
            if cancel.wait(delay):
                raise Cancelled()
        else:
            time.sleep(delay)
    hint = explain(status, purpose, attempt)
    retried = ("Retried %d time(s) with backoff." % (attempt - 1)) if attempt > 1 else "Not retried (this error cannot be fixed by retrying)."
    write_runbook("%s:%s" % (purpose, table_id or base_id or "-"), "%s (%s)" % (hint, _short(msg, 300)),
                  root_cause=hint, mitigation=retried,
                  preventative="Check token scopes/base access before large runs.")
    raise ApiError(hint, http_status=status, detail=_short(msg))


# --------------------------------------------------------------------------
# Schema ingestion
# --------------------------------------------------------------------------
BASE_ID_RE = re.compile(r"^app[A-Za-z0-9]{4,}$")
STALE_SQL = ("(f.updated_at < (SELECT MAX(x.updated_at) FROM airtable_fields x WHERE x.base_id = f.base_id))")


def check_base_id(raw):
    b = (raw or "").strip()
    if not BASE_ID_RE.match(b):
        raise AppError("Enter a valid Airtable base ID (it starts with \"app\", for example appXXXXXXXXXXXXXX).")
    return b


OPTION_COLUMNS = ["field_description", "is_primary_field", "options_json", "choices_json", "formula_text",
                  "referenced_field_ids", "source_link_field_id", "source_field_id", "is_valid", "result_type",
                  "result_options_json", "number_precision", "currency_symbol", "date_format", "time_format",
                  "time_zone", "duration_format", "rating_max", "icon", "option_color"]


def _j(v):
    """Compact, stable JSON for a value taken from the schema (None stays None)."""
    return None if v is None else json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _s(v):
    return v if isinstance(v, str) and v != "" else None


def _i(v):
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def extract_field_settings(f, primary_id):
    """Pull the settings that define a field out of one field of the Metadata API response. Anything the
    Metadata API did not report stays None. options_json keeps the whole options object, so nothing is lost
    even for a field type or setting this function does not know about."""
    ftype = f.get("type")
    opts = f.get("options")
    opts = opts if isinstance(opts, dict) else {}
    out = dict.fromkeys(OPTION_COLUMNS)
    out["field_description"] = _s(f.get("description"))
    out["is_primary_field"] = None if not primary_id else (1 if f.get("id") == primary_id else 0)
    out["options_json"] = _j(opts) if opts else None
    if ftype in ("singleSelect", "multipleSelects") and isinstance(opts.get("choices"), list):
        out["choices_json"] = json.dumps(
            [{"id": c.get("id"), "name": c.get("name"), "color": c.get("color")}
             for c in opts["choices"] if isinstance(c, dict)], separators=(",", ":"), ensure_ascii=False)
    if isinstance(opts.get("formula"), str):
        out["formula_text"] = opts["formula"]
    if isinstance(opts.get("referencedFieldIds"), list):
        out["referenced_field_ids"] = json.dumps(opts["referencedFieldIds"], separators=(",", ":"))
    out["source_link_field_id"] = _s(opts.get("recordLinkFieldId"))
    out["source_field_id"] = _s(opts.get("fieldIdInLinkedTable"))
    if isinstance(opts.get("isValid"), bool):
        out["is_valid"] = 1 if opts["isValid"] else 0
    res = opts.get("result")
    if isinstance(res, dict):
        out["result_type"] = _s(res.get("type"))
        if isinstance(res.get("options"), dict) and res["options"]:
            out["result_options_json"] = _j(res["options"])
    if ftype in ("number", "percent", "currency"):
        out["number_precision"] = _i(opts.get("precision"))
    if ftype == "currency":
        out["currency_symbol"] = _s(opts.get("symbol"))
    if ftype in ("date", "dateTime") and isinstance(opts.get("dateFormat"), dict):
        out["date_format"] = _s(opts["dateFormat"].get("name"))
    if ftype == "dateTime":
        if isinstance(opts.get("timeFormat"), dict):
            out["time_format"] = _s(opts["timeFormat"].get("name"))
        out["time_zone"] = _s(opts.get("timeZone"))
    if ftype == "duration":
        out["duration_format"] = _s(opts.get("durationFormat"))
    if ftype == "rating":
        out["rating_max"] = _i(opts.get("max"))
    if ftype in ("rating", "checkbox"):
        out["icon"] = _s(opts.get("icon"))
        out["option_color"] = _s(opts.get("color"))
    return out


def parse_schema(doc):
    if isinstance(doc, list):
        tables = doc
    elif isinstance(doc, dict) and isinstance(doc.get("tables"), list):
        tables = doc["tables"]
    else:
        raise AppError("The schema JSON must be an object with a \"tables\" list, in the shape the Airtable "
                       "Metadata API returns.")
    rows, seen_fields, seen_tables = [], set(), set()
    for i, t in enumerate(tables):
        if not isinstance(t, dict) or not t.get("id") or not t.get("name"):
            raise AppError("Table #%d in the schema has no \"id\" or \"name\"." % (i + 1))
        if t["id"] in seen_tables:
            raise AppError("Table ID %s appears twice in the schema." % t["id"])
        seen_tables.add(t["id"])
        fields = t.get("fields")
        if not isinstance(fields, list):
            raise AppError("Table \"%s\" has no \"fields\" list." % t["name"])
        for f in fields:
            if not isinstance(f, dict) or not f.get("id") or not f.get("name") or not f.get("type"):
                raise AppError("A field in table \"%s\" is missing \"id\", \"name\" or \"type\"." % t["name"])
            if f["id"] in seen_fields:
                raise AppError("Field ID %s appears twice in the schema." % f["id"])
            seen_fields.add(f["id"])
            linked = inverse = prefers = None
            if f["type"] == "multipleRecordLinks":
                opts = f.get("options") or {}
                linked = opts.get("linkedTableId")
                inverse = opts.get("inverseLinkFieldId")
                p = opts.get("prefersSingleRecordLink")
                prefers = None if p is None else (1 if p else 0)
            row = {"table_id": t["id"], "table_name": t["name"], "field_id": f["id"],
                   "field_name": f["name"], "data_type": f["type"],
                   "linked_table_id": linked, "inverse_link_field_id": inverse,
                   "prefers_single_record_link": prefers}
            row.update(extract_field_settings(f, t.get("primaryFieldId")))
            rows.append(row)
    if not rows:
        raise AppError("The schema contains no fields, so there is nothing to ingest.")
    return rows


def parse_table_meta(doc):
    """Table-level details and views from the same Metadata API response. Returns (table rows, view rows,
    whether any table reported a views list). Each view's whole object is kept in view_json."""
    tables = doc if isinstance(doc, list) else doc.get("tables")
    trows, vrows, seen_views, reported = [], [], set(), False
    for t in tables:
        rest = {k: v for k, v in t.items() if k not in ("fields", "views")}
        trows.append({"table_id": t["id"], "table_name": t["name"], "table_description": _s(t.get("description")),
                      "primary_field_id": _s(t.get("primaryFieldId")), "table_json": _j(rest)})
        views = t.get("views")
        if not isinstance(views, list):
            continue
        reported = True
        for pos, v in enumerate(views):
            if not isinstance(v, dict) or not v.get("id"):
                raise AppError("A view in table \"%s\" has no \"id\"." % t["name"])
            if v["id"] in seen_views:
                raise AppError("View ID %s appears twice in the schema." % v["id"])
            seen_views.add(v["id"])
            vis = v.get("visibleFieldIds")
            vrows.append({"view_id": v["id"], "table_id": t["id"], "view_name": _s(v.get("name")) or "(unnamed)",
                          "view_type": _s(v.get("type")) or "unknown", "view_position": pos,
                          "visible_field_ids": json.dumps(vis, separators=(",", ":")) if isinstance(vis, list) else None,
                          "view_json": _j(v)})
    return trows, vrows, reported


SOURCE_LABELS = {"api": "Pulled from the Airtable Metadata API",
                 "json": "Provided as a JSON document (uploaded file or pasted text)"}


def upsert_schema(base_id, rows, source, tables=None, views=None, views_reported=True):
    ts = utc_now()
    try:
        with db() as conn:
            existing = {r["field_id"]: r["base_id"] for r in conn.execute("SELECT field_id, base_id FROM airtable_fields")}
            clash = [r["field_id"] for r in rows if existing.get(r["field_id"], base_id) != base_id]
            if clash:
                other = existing[clash[0]]
                raise AppError("Field %s (and %d other(s)) already belong to base %s, not %s. Check that you "
                               "entered the right base ID. Nothing was saved." % (clash[0], len(clash) - 1, other, base_id))
            new_ids = {r["field_id"] for r in rows}
            before_in_base = {fid for fid, b in existing.items() if b == base_id}
            missing = sorted(before_in_base - new_ids)
            summary = {"base_id": base_id,
                       "tables": len({r["table_id"] for r in rows}),
                       "fields": len(rows),
                       "added": len(new_ids - before_in_base),
                       "updated": len(new_ids & before_in_base),
                       "no_longer_in_source": len(missing),
                       "views": len(views or [])}
            with conn:
                cols = (["base_id", "table_id", "table_name", "field_id", "field_name", "data_type", "linked_table_id",
                         "inverse_link_field_id", "prefers_single_record_link"] + OPTION_COLUMNS + ["updated_at"])
                updates = ", ".join("%s=excluded.%s" % (c, c) for c in cols if c != "field_id")
                conn.executemany(
                    "INSERT INTO airtable_fields(%s) VALUES (%s) ON CONFLICT(field_id) DO UPDATE SET %s"
                    % (", ".join(cols), ",".join("?" * len(cols)), updates),
                    [tuple([base_id if c == "base_id" else ts if c == "updated_at" else r[c] for c in cols])
                     for r in rows])
                if tables:
                    conn.executemany(
                        "INSERT INTO airtable_tables(table_id, base_id, table_name, table_description, primary_field_id, "
                        "table_json, updated_at) VALUES (?,?,?,?,?,?,?) ON CONFLICT(table_id) DO UPDATE SET "
                        "base_id=excluded.base_id, table_name=excluded.table_name, "
                        "table_description=excluded.table_description, primary_field_id=excluded.primary_field_id, "
                        "table_json=excluded.table_json, updated_at=excluded.updated_at",
                        [(t["table_id"], base_id, t["table_name"], t["table_description"], t["primary_field_id"],
                          t["table_json"], ts) for t in tables])
                if views:
                    conn.executemany(
                        "INSERT INTO airtable_views(view_id, base_id, table_id, view_name, view_type, view_position, "
                        "visible_field_ids, view_json, updated_at) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(view_id) DO "
                        "UPDATE SET base_id=excluded.base_id, table_id=excluded.table_id, view_name=excluded.view_name, "
                        "view_type=excluded.view_type, view_position=excluded.view_position, "
                        "visible_field_ids=excluded.visible_field_ids, view_json=excluded.view_json, "
                        "updated_at=excluded.updated_at",
                        [(v["view_id"], base_id, v["table_id"], v["view_name"], v["view_type"], v["view_position"],
                          v["visible_field_ids"], v["view_json"], ts) for v in views])
                elif tables and not views_reported:
                    # The schema had no views list at all, so nothing was reported as removed: keep existing views current.
                    conn.execute("UPDATE airtable_views SET updated_at=? WHERE base_id=?", (ts, base_id))
                # Audit entry, same transaction and same timestamp as the field rows, so the report can say
                # exactly where this schema came from and when. Informational: status RESOLVED.
                write_runbook("schema_ingest:%s" % base_id,
                              "Schema ingested for base %s: %d tables, %d fields (%d new, %d refreshed, %d no longer "
                              "in source)." % (base_id, summary["tables"], summary["fields"], summary["added"],
                                               summary["updated"], summary["no_longer_in_source"]),
                              root_cause="Source: " + SOURCE_LABELS[source],
                              mitigation="Informational audit entry; no action needed.",
                              status="RESOLVED", conn=conn, timestamp=ts)
            return summary
    except sqlite3.Error as e:
        raise DbError("Database write failed: %s. Nothing from this ingest was saved." % scrub(e))


def api_schema_ingest(body):
    base_id = check_base_id(body.get("base_id"))
    source = body.get("source")
    if source == "api":
        if not get_token():
            raise AppError("No Airtable token is configured. Edit config.json (see the setup message) and reload.")
        path = "/v0/meta/bases/%s/tables" % quote(base_id, safe="")
        try:
            # include=visibleFieldIds also returns the fields each view shows
            doc = api_call(purpose="schema_fetch", path=path, query={"include": "visibleFieldIds"},
                           base_id=base_id, records_key="tables")
        except ApiError as e:
            if e.http_status not in (400, 422):
                raise
            doc = api_call(purpose="schema_fetch", path=path, base_id=base_id, records_key="tables")
    elif source == "json":
        text = body.get("schema_json")
        if isinstance(text, str):
            if not text.strip():
                raise AppError("Paste or upload a schema JSON document first.")
            try:
                doc = json.loads(text)
            except ValueError:
                raise AppError("That text is not valid JSON. Paste the full response from the Metadata API.")
        elif isinstance(text, (dict, list)):
            doc = text
        else:
            raise AppError("Paste or upload a schema JSON document first.")
    else:
        raise AppError("Choose a schema source: Airtable API or JSON.")
    rows = parse_schema(doc)
    trows, vrows, reported = parse_table_meta(doc)
    result = upsert_schema(base_id, rows, source, trows, vrows, reported)
    result["source"] = source
    return result


def settings_summary(r):
    """One short, human-readable line of the settings that define a field (for the schema view and report)."""
    p = []
    if r["is_primary_field"] == 1:
        p.append("primary field")
    t = r["data_type"]
    if r["choices_json"]:
        try:
            names = [c.get("name") or "(unnamed)" for c in json.loads(r["choices_json"])]
            p.append("%d choices: %s" % (len(names), ", ".join(names[:8]) + (", ..." if len(names) > 8 else "")))
        except ValueError:
            pass
    if r["formula_text"]:
        p.append("formula: " + (r["formula_text"] if len(r["formula_text"]) <= 120 else r["formula_text"][:117] + "..."))
    if r["source_link_field_id"]:
        p.append("reads %s via link %s" % (r["source_field_id"] or "(count)", r["source_link_field_id"]))
    if r["result_type"]:
        p.append("returns " + r["result_type"])
    if r["currency_symbol"]:
        p.append("symbol " + r["currency_symbol"])
    if r["number_precision"] is not None:
        p.append("%d decimal place(s)" % r["number_precision"])
    if r["date_format"]:
        p.append("date " + r["date_format"])
    if r["time_format"]:
        p.append("time " + r["time_format"])
    if r["time_zone"]:
        p.append("zone " + r["time_zone"])
    if r["duration_format"]:
        p.append("duration " + r["duration_format"])
    if r["rating_max"] is not None:
        p.append("max %d" % r["rating_max"])
    if t in ("rating", "checkbox") and r["icon"]:
        p.append("icon " + r["icon"] + (" (%s)" % r["option_color"] if r["option_color"] else ""))
    if r["is_valid"] == 0:
        p.append("INVALID in Airtable")
    if r["field_description"]:
        d = r["field_description"]
        p.append("description: " + (d if len(d) <= 100 else d[:97] + "..."))
    return "; ".join(p)



VIEW_STALE_SQL = ("(v.updated_at < (SELECT MAX(x.updated_at) FROM airtable_fields x WHERE x.base_id = v.base_id))")


def load_tables_and_views(conn):
    """(table details by table_id, views by table_id), views in Airtable's order, with a stale flag.
    A table row whose table has no live fields is simply never looked up, so no stale flag is needed for it."""
    tinfo = {r["table_id"]: dict(r) for r in conn.execute("SELECT * FROM airtable_tables")}
    views = {}
    for r in conn.execute("SELECT v.*, %s AS stale FROM airtable_views v ORDER BY v.table_id, v.view_position, v.view_id"
                          % VIEW_STALE_SQL):
        views.setdefault(r["table_id"], []).append(dict(r))
    return tinfo, views


def view_field_ids(v):
    try:
        ids = json.loads(v["visible_field_ids"]) if v["visible_field_ids"] else None
    except ValueError:
        ids = None
    return ids if isinstance(ids, list) else None


def api_schema_view(_q=None):
    with db() as conn:
        rows = conn.execute("""SELECT f.*, %s AS stale FROM airtable_fields f
                               ORDER BY f.base_id, lower(f.table_name), f.table_id, lower(f.field_name), f.field_id"""
                            % STALE_SQL).fetchall()
        tinfo, vmap = load_tables_and_views(conn)
        scope = {r["table_id"]: r for r in conn.execute("SELECT table_id, decision, decided_by, decided_at, reason FROM table_scope")}
    fname = {r["field_id"]: r["field_name"] for r in rows}
    names = {r["table_id"]: r["table_name"] for r in rows if not r["stale"]}
    for r in rows:
        names.setdefault(r["table_id"], r["table_name"])
    bases = {}
    for r in rows:
        b = bases.setdefault(r["base_id"], {"base_id": r["base_id"], "tables": {}})
        t = b["tables"].setdefault(r["table_id"], {"table_id": r["table_id"], "table_name": r["table_name"],
                                                   "fields": [], "stale_fields": 0})
        link = r["linked_table_id"]
        t["fields"].append({
            "field_id": r["field_id"], "field_name": r["field_name"], "data_type": r["data_type"],
            "linked_table_id": link, "linked_table_name": names.get(link) if link else None,
            "inverse_link_field_id": r["inverse_link_field_id"],
            "prefers_single_record_link": r["prefers_single_record_link"],
            "settings": settings_summary(r),
            "self_link": bool(link and link == r["table_id"]),
            "stale": bool(r["stale"])})
        if r["stale"]:
            t["stale_fields"] += 1
    out = []
    for b in sorted(bases):
        tables = []
        for t in sorted(bases[b]["tables"].values(), key=lambda x: (x["table_name"].lower(), x["table_id"])):
            t["stale"] = t["stale_fields"] == len(t["fields"])
            info = tinfo.get(t["table_id"]) or {}
            t["description"] = info.get("table_description")
            t["primary_field_id"] = info.get("primary_field_id")
            t["primary_field_name"] = fname.get(info.get("primary_field_id"))
            t["details_captured"] = bool(info)
            sc = scope.get(t["table_id"])
            t["discarded"] = bool(sc and sc["decision"] == "out")
            t["discard_note"] = sc["reason"] if t["discarded"] else None
            t["discarded_by"] = sc["decided_by"] if t["discarded"] else None
            t["discarded_at"] = sc["decided_at"] if t["discarded"] else None
            t["views"] = []
            for v in vmap.get(t["table_id"], []):
                ids = view_field_ids(v)
                t["views"].append({"view_id": v["view_id"], "view_name": v["view_name"], "view_type": v["view_type"],
                                   "visible_field_count": None if ids is None else len(ids),
                                   "stale": bool(v["stale"])})
            tables.append(t)
        out.append({"base_id": b, "tables": tables})
    return {"bases": out}


def api_schema_discard(body):
    """Step 3: discard tables (or bring them back) in one batch. A discarded table is recorded as OUT of scope (who, when and why), which every
    later step already honours: no load order, graph, links, profiling or attachments. items: [{table_id, discard: bool, note}]; a note is
    required to discard. Nothing changes until this is called, so the page can collect many checkboxes first."""
    base = _names_base(body)
    items = body.get("items")
    if not isinstance(items, list) or not items:
        raise AppError("Tick or untick at least one table first.")
    conv = []
    for it in items:
        if not isinstance(it, dict):
            raise AppError("Unknown table change.")
        discard = bool(it.get("discard"))
        note = str(it.get("note") or "").strip()
        if discard and not note:
            raise AppError("Enter a short note for every table you discard (it is kept with the decision and shown in the tables download).")
        conv.append({"table_id": str(it.get("table_id") or ""), "decision": "out" if discard else "in",
                     "reason": note if discard else (note or "Brought back at the ingest step")})
    with db() as conn:
        r = _names(names_store.set_scope, conn, base, body.get("actor"), conv)
    return {"changed": r["updated"]}


# --------------------------------------------------------------------------
# Dependency graph
# --------------------------------------------------------------------------
def _tarjan(nodes, adj):
    index, low, onstack, stack, sccs = {}, {}, set(), [], []
    counter = 0
    for root in nodes:
        if root in index:
            continue
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        onstack.add(root)
        work = [(root, iter(adj[root]))]
        while work:
            v, it = work[-1]
            advanced = False
            for w in it:
                if w not in index:
                    index[w] = low[w] = counter
                    counter += 1
                    stack.append(w)
                    onstack.add(w)
                    work.append((w, iter(adj[w])))
                    advanced = True
                    break
                if w in onstack:
                    low[v] = min(low[v], index[w])
            if advanced:
                continue
            work.pop()
            if work:
                u = work[-1][0]
                low[u] = min(low[u], low[v])
            if low[v] == index[v]:
                comp = []
                while True:
                    w = stack.pop()
                    onstack.discard(w)
                    comp.append(w)
                    if w == v:
                        break
                sccs.append(comp)
    return sccs


def compute_graph(conn, mode="literal", detail=None):
    """Pure computation from airtable_fields. Writes nothing.
    mode 'literal': every link field is an edge (child -> parent), as specified.
    mode 'confirmed': each link pair (or one-way link) follows the direction a person confirmed (see linkdirections.py). A pair still
        undecided keeps its literal edges, so the order is provisional until every pair is decided. Automatic pairs are non-binding edges.
    mode 'collapse': two-way link pairs (a link field and its inverse) are resolved with Airtable's
        prefersSingleRecordLink hint. If exactly one side is a single-record link, that side's table is the
        child and only that field is an ordering edge. If both or neither side is (many-to-many, or the hint
        was not reported), the direction is unknown, so both fields stay as edges and the two tables form a
        cycle that loads together, with the links set in a second pass."""
    if mode not in ("literal", "collapse", "confirmed"):
        raise AppError("Unknown dependency mode.")
    rows = [r for r in conn.execute("SELECT f.*, %s AS stale FROM airtable_fields f" % STALE_SQL) if not r["stale"]]
    # Scope is a human decision: a table marked OUT is not part of the migration, so it takes no part in the order. A table with no decision is
    # undecided, not out, and stays in. A link TO an out-of-scope table has nowhere to point: it is listed for a person to decide, not ordered.
    out_ids = {r["table_id"] for r in conn.execute("SELECT table_id FROM table_scope WHERE decision='out'")}
    out_names = {r["table_id"]: r["table_name"] for r in rows if r["table_id"] in out_ids}
    rows = [r for r in rows if r["table_id"] not in out_ids]
    removed = ld.removed_ids(conn)
    tables, base_of = {}, {}
    for r in rows:
        tables[r["table_id"]] = r["table_name"]
        base_of[r["table_id"]] = r["base_id"]
    # A link field a person removed orders nothing; the other side of its pair stays, as a one-way link.
    rows = [r for r in rows if r["field_id"] not in removed]
    by_field = {r["field_id"]: r for r in rows}
    # A link to a discarded table is dropped with it: it is not listed, ordered or drawn.
    links = [r for r in rows if r["linked_table_id"] and r["linked_table_id"] not in out_ids]

    # inverse pair detection (always computed; only used for ordering in 'collapse' mode)
    paired, oriented, pair_list, pair_other = set(), set(), {}, {}
    for a in links:
        if a["table_id"] == a["linked_table_id"] or not a["inverse_link_field_id"]:
            continue
        b = by_field.get(a["inverse_link_field_id"])
        if b and b["linked_table_id"] == a["table_id"] and b["table_id"] == a["linked_table_id"]:
            paired.add(a["field_id"])
            paired.add(b["field_id"])
            pair_other[a["field_id"]] = b["field_id"]
            pair_other[b["field_id"]] = a["field_id"]
            key = tuple(sorted((a["field_id"], b["field_id"])))
            if key in pair_list:
                continue
            pa = a["prefers_single_record_link"] == 1
            pb = b["prefers_single_record_link"] == 1
            child = a if (pa and not pb) else (b if (pb and not pa) else None)
            if child is not None:
                oriented.add(child["field_id"])
            x, y = (a, b) if a["field_id"] <= b["field_id"] else (b, a)
            pair_list[key] = {"table_a": x["table_name"], "table_b": y["table_name"],
                              "field_a": x["field_name"], "field_b": y["field_name"],
                              "child_table": child["table_name"] if child else None,
                              "parent_table": tables[child["linked_table_id"]] if child else None}
    pairs = sorted(pair_list.values(), key=lambda p: (p["table_a"].lower(), p["table_b"].lower(), p["field_a"].lower()))

    stored = ld.read_stored(conn)
    units = [u for u in ld.build_units(rows, stored) if all(f["linked_table_id"] in tables for f in u["fields"])]
    decided_fields = {f["field_id"] for u in units if u["decision"] for f in u["fields"]} if mode == "confirmed" else set()
    self_links, unresolved, edges, out_links = [], [], {}, []
    for a in links:
        if a["linked_table_id"] == a["table_id"]:
            self_links.append({"table_id": a["table_id"], "table_name": a["table_name"], "field_name": a["field_name"]})
            continue
        if a["linked_table_id"] in out_ids:
            out_links.append({"table_id": a["table_id"], "table_name": a["table_name"], "field_id": a["field_id"], "field_name": a["field_name"],
                              "linked_table_id": a["linked_table_id"], "linked_table_name": out_names.get(a["linked_table_id"], a["linked_table_id"])})
            continue
        if a["linked_table_id"] not in tables:
            unresolved.append({"table_name": a["table_name"], "field_name": a["field_name"],
                               "linked_table_id": a["linked_table_id"]})
            continue
        if mode == "collapse" and a["field_id"] in paired and pair_other[a["field_id"]] in oriented:
            continue   # reverse side of a pair whose direction is set by the other field
        if a["field_id"] in decided_fields:
            continue   # a person decided this pair: its edge is added from the decision below
        edges.setdefault((a["table_id"], a["linked_table_id"]), []).append(a["field_name"])

    def skey(tid):
        return (tables[tid].lower(), tid)

    auto_status, direction_edges = {}, {}      # field_id -> 'derived' | 'chosen' | 'loop' ; field_id -> the edge it set
    auto_added, auto_loops = [], []
    if mode == "confirmed":
        automatic = []
        for u in sorted(units, key=lambda u: u["key"]):
            d = u["decision"]
            if not d:
                continue
            fld = next(f for f in u["fields"] if f["field_id"] == d["field_id"])
            if isinstance(d["ordering"], tuple):
                child, parent = d["ordering"]
                edges.setdefault((child, parent), []).append(fld["field_name"])
                direction_edges[fld["field_id"]] = (child, parent)
            elif d["ordering"] == "automatic":
                automatic.append((u["key"], d["table_id"], d["other_table_id"]))
        settled, added, loops = ld.settle_automatic(set(edges), automatic, skey)
        unit_of = {u["key"]: u for u in units}
        for key, (child, parent) in sorted(added.items()):
            u = unit_of[key]
            names = sorted(f["field_name"] for f in u["fields"] if f["table_id"] in (child, parent))
            edges.setdefault((child, parent), []).extend(names)
            auto_added.append({"table": "%s loads before %s" % (nr.ref(tables[parent], parent), nr.ref(tables[child], child)),
                               "fields": ["%s in %s" % (nr.ref(f["field_name"], f["field_id"]), nr.ref(f["table_name"], f["table_id"])) for f in u["fields"]]})
        for key in loops:
            auto_loops.append({"fields": ["%s in %s" % (nr.ref(f["field_name"], f["field_id"]), nr.ref(f["table_name"], f["table_id"])) for f in unit_of[key]["fields"]]})
        for key, u in unit_of.items():
            st = "derived" if key in settled else "chosen" if key in added else "loop" if key in loops else None
            for f in u["fields"]:
                if st:
                    auto_status[f["field_id"]] = st
        derived_keys = set(settled)
    else:
        derived_keys = set()

    nodes = sorted(tables, key=skey)
    adj = {n: [] for n in nodes}
    for (child, parent) in edges:
        adj[child].append(parent)
    for n in nodes:
        adj[n].sort(key=skey)
    sccs = _tarjan(nodes, adj)
    comp_of = {}
    for i, comp in enumerate(sccs):
        for n in comp:
            comp_of[n] = i
    parents_of, children_of = {i: set() for i in range(len(sccs))}, {i: set() for i in range(len(sccs))}
    for (child, parent) in edges:
        c, p = comp_of[child], comp_of[parent]
        if c != p:
            parents_of[c].add(p)
            children_of[p].add(c)
    ckey = {i: min(skey(n) for n in comp) for i, comp in enumerate(sccs)}
    indeg = {i: len(parents_of[i]) for i in parents_of}
    heap = [(ckey[i], i) for i in indeg if indeg[i] == 0]
    heapq.heapify(heap)
    depth, order = {}, []
    while heap:
        _, i = heapq.heappop(heap)
        depth[i] = 0 if not parents_of[i] else 1 + max(depth[p] for p in parents_of[i])
        order.append(i)
        for ch in children_of[i]:
            indeg[ch] -= 1
            if indeg[ch] == 0:
                heapq.heappush(heap, (ckey[ch], ch))

    parents_by_table = {n: [] for n in nodes}
    for (child, parent) in edges:
        parents_by_table[child].append(parent)
    matrix, seq = [], 0
    for i in order:
        for n in sorted(sccs[i], key=skey):
            seq += 1
            matrix.append({"table_id": n, "table_name": tables[n], "base_id": base_of[n],
                           "parent_table_ids": sorted(parents_by_table[n]),
                           "load_order_sequence": seq, "dependency_depth": depth[i],
                           "in_cycle": len(sccs[i]) > 1})
    cycles = []
    for comp in sccs:
        if len(comp) < 2:
            continue
        members = sorted(comp, key=skey)
        inside = set(members)
        cyc_edges = [{"child": tables[c], "parent": tables[p], "fields": sorted(f)}
                     for (c, p), f in sorted(edges.items(), key=lambda kv: (skey(kv[0][0]), skey(kv[0][1])))
                     if c in inside and p in inside]
        cycles.append({"table_ids": members, "tables": [tables[m] for m in members], "edges": cyc_edges})
    cycles.sort(key=lambda c: skey(c["table_ids"][0]))
    edge_list = [{"child": c, "parent": p, "fields": sorted(f)}
                 for (c, p), f in sorted(edges.items(), key=lambda kv: (skey(kv[0][0]), skey(kv[0][1])))]
    # How every link field is treated, for the report: does it order the load, or wait for a second pass?
    link_fields = []
    unit_state = {f["field_id"]: u["decision"] is not None for u in units for f in u["fields"]}
    undecided = sum(1 for u in units if u["decision"] is None)
    for a in sorted(links, key=lambda r: (r["table_name"].lower(), r["field_name"].lower(), r["field_id"])):
        tgt = a["linked_table_id"]
        if tgt == a["table_id"]:
            cls, second, why = ("Self-link", True,
                                "Links to its own table. Load the table's records first, then set these links.")
        elif tgt in out_ids:
            cls, second, why = ("Links to an out-of-scope table", False,
                                "The linked table is marked out of scope, so this link has nowhere to point. A person decides: bring the table in, or drop the field.")
        elif tgt not in tables:
            cls, second, why = ("Unresolved", True,
                                "The linked table is not in the database. Ingest its base, then recompute.")
        elif a["field_id"] in decided_fields and a["field_id"] not in direction_edges:
            st = auto_status.get(a["field_id"])
            if st == "derived":
                cls, second, why = ("Automatic: already ordered", False, "The pair is set to automatic, and the other confirmed directions already settle which table loads first. Adds no ordering.")
            elif st == "chosen":
                cls, second, why = ("Automatic: order chosen, review", False, "The pair is set to automatic and nothing else settles it, so the tool picked an order (the table that sorts first loads first). A person should confirm it.")
            elif st == "loop":
                cls, second, why = ("Automatic: loop, needs a person", True, "Automatic pairs form a loop that no decided direction breaks. A person must pick a direction on one of them.")
            else:
                cls, second, why = ("Inverse of a decided pair", False, "Reverse side of a two-way link whose direction a person confirmed on the other field. Adds no ordering.")
        elif mode == "collapse" and a["field_id"] in paired and pair_other[a["field_id"]] in oriented:
            cls, second, why = ("Inverse of an ordered pair", False,
                                "Reverse side of a two-way link whose direction is set by the other field. "
                                "Adds no ordering.")
        elif comp_of[a["table_id"]] == comp_of[tgt]:
            cls, second, why = ("In a dependency cycle", True,
                                "Part of a loop between tables. Load the records first, then set these links "
                                "in a second pass.")
        else:
            cls, second, why = ("Orders the load", False,
                                "The linked (parent) table must be loaded before this table.")
        link_fields.append({"direction_decided": unit_state.get(a["field_id"]), "base_id": a["base_id"], "table_id": a["table_id"], "table_name": a["table_name"],
                            "field_id": a["field_id"], "field_name": a["field_name"], "linked_table_id": tgt,
                            "linked_table_name": tables.get(tgt, tgt), "treatment": cls, "second_pass": second,
                            "explanation": why})
    if detail is not None:
        detail.update({"derived_keys": derived_keys, "units": units})
    return {"mode": mode, "matrix": matrix, "edges": edge_list, "cycles": cycles, "self_links": self_links,
            "unresolved_links": unresolved, "out_of_scope_links": sorted(out_links, key=lambda o: (o["table_name"].lower(), o["field_name"].lower(), o["field_id"])),
            "out_of_scope_tables": len(out_ids), "inverse_pairs": pairs, "link_fields": link_fields,
            "directions": {"pairs": len(units), "undecided": undecided, "decided": len(units) - undecided, "available": ld.has_direction_columns(conn),
                           "automatic_chosen": auto_added, "automatic_loops": auto_loops},
            "provisional": undecided > 0}


def _cycle_message(cyc, mode):
    members = ", ".join("%s (%s)" % (n, i) for n, i in zip(cyc["tables"], cyc["table_ids"]))
    via = "; ".join("%s -> %s via %s" % (e["child"], e["parent"], ", ".join(e["fields"])) for e in cyc["edges"])
    return ("Dependency cycle among %d tables: %s. Links: %s. Mode: %s. These tables need their records loaded "
            "first, with the link fields populated in a second pass." % (len(cyc["tables"]), members, via, mode))


def api_depgraph_recompute(body):
    mode = (body or {}).get("mode", "literal")
    try:
        with db() as conn:
            detail = {}
            g = compute_graph(conn, mode, detail)
            if mode == "confirmed":
                ld.mark_derived(conn, detail["derived_keys"], detail["units"])
            with conn:
                conn.execute("DELETE FROM dependency_matrix")
                conn.executemany(
                    "INSERT INTO dependency_matrix(table_id, table_name, parent_table_ids, load_order_sequence, "
                    "dependency_depth) VALUES (?,?,?,?,?)",
                    [(m["table_id"], m["table_name"], json.dumps(m["parent_table_ids"]),
                      m["load_order_sequence"], m["dependency_depth"]) for m in g["matrix"]])
                logged = 0
                for cyc in g["cycles"]:
                    msg = _cycle_message(cyc, mode)
                    dup = conn.execute("SELECT 1 FROM runbook_logs WHERE failing_component='dependency_graph' "
                                       "AND status='OPEN' AND error_message=?", (msg,)).fetchone()
                    if not dup:
                        write_runbook("dependency_graph", msg,
                                      root_cause="Tables link to each other in a loop, so no strict parent-first order exists.",
                                      mitigation="Best-effort deterministic order written to dependency_matrix.",
                                      preventative="Load records without links first, then populate links in a second pass.",
                                      conn=conn)
                        logged += 1
    except sqlite3.Error as e:
        raise DbError("Database write failed: %s. The previous load order was kept." % scrub(e))
    g["runbook_rows_written"] = logged
    g["tables"] = len(g["matrix"])
    return g


def api_depgraph_view(q):
    mode = (q.get("mode") or ["literal"])[0]
    with db() as conn:
        g = compute_graph(conn, mode)
        stored = conn.execute("SELECT * FROM dependency_matrix ORDER BY load_order_sequence").fetchall()
    stored_rows = [{"table_id": r["table_id"], "table_name": r["table_name"],
                    "parent_table_ids": json.loads(r["parent_table_ids"] or "[]"),
                    "load_order_sequence": r["load_order_sequence"],
                    "dependency_depth": r["dependency_depth"]} for r in stored]
    cyc_ids = {t for c in g["cycles"] for t in c["table_ids"]}
    for r in stored_rows:
        r["in_cycle"] = r["table_id"] in cyc_ids
    fresh = [{k: m[k] for k in ("table_id", "table_name", "parent_table_ids", "load_order_sequence", "dependency_depth")}
             for m in g["matrix"]]
    saved = [{k: m[k] for k in ("table_id", "table_name", "parent_table_ids", "load_order_sequence", "dependency_depth")}
             for m in stored_rows]
    g["stored_matrix"] = stored_rows
    g["matrix_in_sync"] = fresh == saved
    del g["matrix"]
    return g


def _link_direction_rows(conn):
    """Non-stale schema rows of the tables that are not out of scope: what the link direction screen and the load order are built from. Which tables count is
    ld.out_table_ids, the same rule ld.field_states uses for the load plan."""
    out_ids = ld.out_table_ids(conn)
    return [r for r in conn.execute("SELECT f.*, %s AS stale FROM airtable_fields f" % STALE_SQL) if not r["stale"] and r["table_id"] not in out_ids]


def _out_of_scope_link_rows(conn):
    """The link fields of in-scope tables that point at a table a person set out of scope: left out of link directions, and named so on the page, with the decision that
    put the table out (who, when, why). Schema and table_scope only; sorted by table, then field."""
    out_ids = ld.out_table_ids(conn)
    if not out_ids:
        return []
    rows = []
    for base_id in sorted({r[0] for r in conn.execute("SELECT DISTINCT base_id FROM table_scope WHERE decision='out'")}):
        dec = sc.out_decisions(conn, base_id)
        for r in conn.execute("SELECT f.*, %s AS stale FROM airtable_fields f WHERE f.base_id=? AND f.data_type='multipleRecordLinks'" % STALE_SQL, (base_id,)):
            if r["stale"] or r["table_id"] in out_ids or r["linked_table_id"] not in dec:
                continue
            o = dec[r["linked_table_id"]]
            rows.append({"table_id": r["table_id"], "table_name": r["table_name"], "field_id": r["field_id"], "field_name": r["field_name"], "linked_table_id": r["linked_table_id"],
                         "linked_table_name": o["table_name"], "decision": sc.decision_text(o)})
    return sorted(rows, key=lambda x: (x["table_name"].lower(), x["field_name"].lower(), x["field_id"]))


def _direction_payload(conn):
    if not ld.has_direction_columns(conn):
        return {"available": False, "pairs": [], "counts": {}, "schema_build_blocked": False, "out_of_scope_links": [],
                "message": "Link directions need migrations 015 to 017 on this database."}
    rows = _link_direction_rows(conn)
    tables = {r["table_id"] for r in rows}
    removed = ld.removed_ids(conn)
    units = [u for u in ld.build_units(rows, ld.read_stored(conn)) if all(f["linked_table_id"] in tables for f in u["fields"])
             and not any(f["field_id"] in removed for f in u["fields"])]           # a pair with a removed side asks for nothing; it is listed in removed_links
    removed_links = _removed_link_rows(conn, rows, removed)
    rows = [r for r in rows if r["field_id"] not in removed]
    for u in units:
        u["status"] = "undecided" if not u["decision"] else ("automatic" if u["decision"]["ordering"] == "automatic" else "confirmed")
        u["decision"] = None if not u["decision"] else {k: u["decision"][k] for k in ("field_id", "relationship_type", "tiebreaker")}
    undecided = sum(1 for u in units if u["status"] == "undecided")
    amb = ld.ambiguous([dict(u, decision=u["decision"]) for u in units])
    counts = {"ambiguous": amb["total"], "ambiguous_undecided": amb["undecided"], "ambiguous_by_type": amb["by_type"], "pairs": len(units), "undecided": undecided, "confirmed": sum(1 for u in units if u["status"] == "confirmed"),
              "automatic": sum(1 for u in units if u["status"] == "automatic"),
              "two_way": sum(1 for u in units if len(u["fields"]) == 2), "one_way": sum(1 for u in units if len(u["fields"]) == 1)}
    return {"available": True, "pairs": units, "counts": counts, "schema_build_blocked": undecided > 0, "type_labels": ld.TYPE_LABEL, "connection_counts": ld.connection_counts(rows), "connection_cap": ld.CAP,
            "out_of_scope_links": _out_of_scope_link_rows(conn), "removed_links": removed_links}


def _removed_link_rows(conn, rows, removed):
    """The link fields a person removed, each with who, when and why, and the other side that became a one-way link (it needs no direction decision). Schema and decisions only."""
    if not removed:
        return []
    by_field = {r["field_id"]: r for r in rows}
    converted = ld.converted_ids(rows, removed)
    why = {r["airtable_field_id"]: r for r in conn.execute("SELECT airtable_field_id, abandoned_by, abandoned_at, abandoned_reason FROM field_names WHERE abandoned=1")}
    out = []
    for r in rows:
        if r["field_id"] not in removed or r["data_type"] != "multipleRecordLinks":
            continue
        d, p = why[r["field_id"]], by_field.get(r["inverse_link_field_id"])
        kept = p if p is not None and p["field_id"] in converted else None
        out.append({"table_name": r["table_name"], "field_id": r["field_id"], "field_name": r["field_name"], "one_way_field_id": kept["field_id"] if kept else None,
                    "one_way_field_name": kept["field_name"] if kept else None, "one_way_table_name": kept["table_name"] if kept else None,
                    "decision": "removed by %s on %s: %s" % (d["abandoned_by"], d["abandoned_at"], d["abandoned_reason"])})
    return sorted(out, key=lambda x: (x["table_name"].lower(), x["field_name"].lower(), x["field_id"]))


def _direction_call(fn_, *a):
    try:
        return fn_(*a)
    except ld.DirectionError as e:
        raise AppError(e.message, e.status)


def api_link_directions(q):
    with db() as conn:
        return _direction_payload(conn)


def api_link_directions_sync(body):
    """Write the tool's PROPOSALS (one row per link field, with its pair and suggested direction). Decides nothing."""
    with db() as conn:
        r = _direction_call(ld.sync, conn, _link_direction_rows(conn))
        return dict(_direction_payload(conn), synced=r)


def api_link_directions_decide(body):
    """A person's choice on one link field (its partner is set to match). relationship_type 'clear' returns the pair to undecided."""
    with db() as conn:
        _direction_call(ld.sync, conn, _link_direction_rows(conn))
        done = [_direction_call(ld.decide, conn, body.get("actor"), str(it.get("field_id") or ""), it.get("relationship_type"), it.get("tiebreaker"), body.get("reason") or "")
                for it in (body.get("items") or [])]
        if not done:
            raise AppError("Nothing to save.")
        return dict(_direction_payload(conn), saved=len(done))


# --------------------------------------------------------------------------
# Profiling
# --------------------------------------------------------------------------
def canon(v):
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def digest(s):
    return int.from_bytes(hashlib.blake2b(s.encode("utf-8"), digest_size=8).digest(), "big")


def value_key(ftype, v):
    if ftype == "multipleAttachments" and isinstance(v, list):
        ids = [a["id"] if isinstance(a, dict) and a.get("id") else canon(a) for a in v]
        return digest(canon(ids))
    return digest(canon(v))


def is_null(v):
    # None / missing, "" and [] are null. 0 and False are real values.
    return v is None or (isinstance(v, str) and v == "") or (isinstance(v, list) and len(v) == 0)


class Job:
    def __init__(self, scope, cap, tables):
        self.id = str(int(time.time() * 1000))
        self.status = "running"
        self.error = None
        self.scope = scope
        self.cap = cap
        self.started_at = utc_now()
        self.finished_at = None
        self.cancel = threading.Event()
        self.api = RunStats()
        self.tables = tables  # list of dicts (serializable)
        self.fields = {}      # table_id -> [(field_id, type)]
        self.measured = {}    # table_id -> {field_id of a text field} whose longest value is measured
        self.save_records = False   # True = also write every record to the JSON files (RecordSink)
        self.names = {}             # field_id -> field name, only used when saving records
        self.sinks = {}             # table_id -> open RecordSink
        self.download_files = False # True = also download attachment files (needs save_records)


JOB = {"current": None}
_job_lock = threading.Lock()


def eligible_tables(conn):
    """Tables that can be profiled (and whose attachments are pulled): not stale, and not discarded (scope 'out')."""
    rows = conn.execute("SELECT f.base_id, f.table_id, f.table_name, f.field_id, f.data_type, f.result_type FROM airtable_fields f "
                        "WHERE NOT %s AND f.table_id NOT IN (SELECT table_id FROM table_scope WHERE decision='out') ORDER BY f.base_id, lower(f.table_name), f.table_id, f.field_id" % STALE_SQL).fetchall()
    out = {}
    for r in rows:
        t = out.setdefault(r["table_id"], {"base_id": r["base_id"], "table_id": r["table_id"],
                                           "table_name": r["table_name"], "fields": [], "measured": set()})
        t["fields"].append((r["field_id"], r["data_type"]))
        if fieldlength.is_measured(r["data_type"], r["result_type"]):
            t["measured"].add(r["field_id"])
    return list(out.values())


def api_profile_start(body):
    scope = body.get("scope", "all")
    try:
        cap = int(body.get("cap") or DEFAULT_CARDINALITY_CAP)
    except (TypeError, ValueError):
        raise AppError("The distinct-value cap must be a whole number.")
    if cap < 100:
        raise AppError("The distinct-value cap must be at least 100.")
    with db() as conn:
        tables = eligible_tables(conn)
    if scope == "base":
        tables = [t for t in tables if t["base_id"] == body.get("base_id")]
    elif scope == "table":
        tables = [t for t in tables if t["table_id"] == body.get("table_id")]
    elif scope == "tables":
        ids = body.get("table_ids")
        if not isinstance(ids, list) or not ids or not all(isinstance(x, str) for x in ids):
            raise AppError("Choose at least one table to profile.")
        known = {t["table_id"] for t in tables}
        missing = sorted(set(ids) - known)
        if missing:
            raise AppError("%d of the chosen tables are not in the database. Ingest the schema again (step 3) or refresh the list." % len(missing))
        want = set(ids)
        tables = [t for t in tables if t["table_id"] in want]
    elif scope != "all":
        raise AppError("Unknown profiling scope.")
    if not tables:
        raise AppError("There are no tables to profile for that choice. Ingest a schema first (step 3).")
    save = bool(body.get("save_records"))
    dl = bool(body.get("download_attachments"))
    if dl and not save:
        raise AppError("Downloading attachment files needs \"Also save every record to JSON files\" to be ticked too, "
                       "because the files are matched to records through the saved JSON.")
    names = {}
    if save:
        for t in tables:
            _extract_path(t["base_id"], t["table_id"])   # refuse unsafe IDs before starting
        with db() as conn:
            names = {r["field_id"]: r["field_name"] for r in conn.execute("SELECT field_id, field_name FROM airtable_fields")}
    if not get_token():
        raise AppError("No Airtable token is configured. Edit config.json (see the setup message) and reload.")
    with _job_lock:
        cur = JOB["current"]
        if cur and cur.status == "running":
            raise AppError("A profiling run is already in progress. Wait for it to finish or cancel it.")
        job = Job(scope, cap, [{"base_id": t["base_id"], "table_id": t["table_id"], "table_name": t["table_name"],
                                "fields": len(t["fields"]), "status": "pending", "pages": 0, "records": 0,
                                "error": None, "capped_fields": 0, "saved": False,
                                "files": 0, "file_bytes": 0, "file_failed": 0, "files_pending": 0, "files_note": None} for t in tables])
        job.save_records, job.names, job.download_files = save, names, dl
        for t in tables:
            job.fields[t["table_id"]] = t["fields"]
            job.measured[t["table_id"]] = t["measured"]
        JOB["current"] = job
    threading.Thread(target=_run_job, args=(job,), daemon=True).start()
    return {"started": True, "job_id": job.id, "tables": len(job.tables)}


def _profile_table(job, t):
    fields = job.fields[t["table_id"]]
    nulls = {fid: 0 for fid, _ in fields}
    sets = {fid: set() for fid, _ in fields}
    capped = set()
    measured = job.measured.get(t["table_id"]) or set()
    longest = {fid: 0 for fid in measured}   # the longest text value so far, in characters: a number only, never the value
    row_count, offset = 0, None
    path = "/v0/%s/%s" % (quote(t["base_id"], safe=""), quote(t["table_id"], safe=""))
    sink = None
    att_fields = {fid for fid, ftype in fields if ftype == "multipleAttachments"}
    att_stats = {}   # (field_id, extension, mime) -> counters; sizes and types only, never names or links
    if job.save_records:
        sink = job.sinks[t["table_id"]] = RecordSink(job, t)
    while True:
        q = {"pageSize": PAGE_SIZE, "returnFieldsByFieldId": "true"}
        if offset:
            q["offset"] = offset
        body = api_call(purpose="profile_page", path=path, query=q, base_id=t["base_id"], table_id=t["table_id"],
                        stats=job.api, cancel=job.cancel, records_key="records")
        for rec in body.get("records") or []:
            if sink:
                sink.add(rec)
            fv = rec.get("fields") or {}
            row_count += 1
            for fid in att_fields:
                for a in fv.get(fid) or []:
                    if isinstance(a, dict):
                        _tally_attachment(att_stats, fid, a)
            for fid, ftype in fields:
                v = fv.get(fid)
                if ftype == "checkbox" and v is None:
                    v = False  # Airtable omits unchecked boxes: that is a real "false"
                if is_null(v):
                    nulls[fid] += 1
                    continue
                if fid in longest:
                    n = fieldlength.value_length(v)
                    if n is not None and n > longest[fid]:
                        longest[fid] = n
                if fid in capped:
                    continue
                s = sets[fid]
                s.add(value_key(ftype, v))
                if len(s) > job.cap:
                    capped.add(fid)
                    sets[fid] = None  # free memory; exact count is no longer tracked
        t["pages"] += 1
        t["records"] = row_count
        t["capped_fields"] = len(capped)
        offset = body.get("offset")
        if not offset:
            break
    return row_count, nulls, sets, capped, att_stats, longest


MB = 1048576
ATT_BUCKET_EDGES = (MB, 10 * MB, 100 * MB, 1024 * MB)   # < 1 MB, 1-10, 10-100, 100 MB-1 GB, >= 1 GB


def _tally_attachment(stats, fid, a):
    """Add one attachment to the per-(field, extension, MIME type) counters. Sizes and types only."""
    mime = str(a.get("type") or "").split(";")[0].strip().lower() or "unknown"
    key = (fid, attachment_ext(a.get("filename"), a.get("type")), mime)
    c = stats.setdefault(key, {"n": 0, "bytes": 0, "min": None, "max": None, "unknown": 0, "buckets": [0] * 5})
    c["n"] += 1
    size = a.get("size")
    if isinstance(size, bool) or not isinstance(size, (int, float)) or size < 0:
        c["unknown"] += 1
        return
    size = int(size)
    c["bytes"] += size
    c["min"] = size if c["min"] is None else min(c["min"], size)
    c["max"] = size if c["max"] is None else max(c["max"], size)
    c["buckets"][sum(1 for e in ATT_BUCKET_EDGES if size >= e)] += 1


def _has_max_length(conn):
    return "max_length" in {r[1] for r in conn.execute("PRAGMA table_info(airtable_fields)")}


def _save_table(job, t, row_count, nulls, sets, capped, att_stats=None, longest=None):
    try:
        with db() as conn:
            with conn:
                # updated_at is deliberately left alone: it records "last seen in the schema".
                for fid, _ in job.fields[t["table_id"]]:
                    # A capped field stores the cap itself as a lower bound ("more than cap") and sets
                    # cardinality_is_capped = 1, so a capped number is never mistaken for an exact one.
                    conn.execute("UPDATE airtable_fields SET row_count=?, null_count=?, cardinality=?, "
                                 "cardinality_is_capped=? WHERE field_id=?",
                                 (row_count, nulls[fid], job.cap if fid in capped else len(sets[fid]),
                                  1 if fid in capped else 0, fid))
                if _has_max_length(conn):   # migration 035; without the column the profile still runs and the length is simply not kept
                    for fid, _ in job.fields[t["table_id"]]:
                        conn.execute("UPDATE airtable_fields SET max_length=? WHERE field_id=?", ((longest or {}).get(fid), fid))
                # Attachment sizes and types for this table are replaced as a whole, so a re-run never double counts.
                conn.execute("DELETE FROM airtable_attachment_stats WHERE table_id=?", (t["table_id"],))
                ts = utc_now()
                for (fid, ext, mime), c in sorted((att_stats or {}).items()):
                    conn.execute("INSERT INTO airtable_attachment_stats(base_id, table_id, field_id, file_extension, "
                                 "mime_type, file_count, total_bytes, min_bytes, max_bytes, unknown_size_count, "
                                 "size_lt_1mb, size_1_10mb, size_10_100mb, size_100mb_1gb, size_ge_1gb, updated_at) "
                                 "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (t["base_id"], t["table_id"], fid, ext, mime, c["n"], c["bytes"], c["min"], c["max"],
                                  c["unknown"], *c["buckets"], ts))
    except sqlite3.Error as e:
        raise DbError("Database write failed while saving %s: %s" % (nr.ref(t["table_name"], t["table_id"]), scrub(e)))


def _run_job(job):
    try:
        for idx, t in enumerate(job.tables):
            if job.cancel.is_set():
                break
            t["status"] = "running"
            try:
                result = _profile_table(job, t)
                _save_table(job, t, *result)
                sink = job.sinks.pop(t["table_id"], None)
                if sink:   # only after the statistics were saved, so file and statistics describe the same pass
                    sink.finish()
                    t["saved"] = True
                t["status"] = "done"
                if sink and job.download_files:
                    sink.pull_files()   # the long part: never raises, keeps its place in the index, and a rerun carries on
            except Cancelled:
                t["status"] = "skipped"
                break
            except ApiError as e:
                t["status"] = "failed"
                t["error"] = e.message
            except DbError as e:
                t["status"] = "failed"
                t["error"] = e.message
                job.error = e.message
                job.status = "error"
                break
            except AppError as e:   # for example a duplicate record while saving
                t["status"] = "failed"
                t["error"] = e.message
            except OSError as e:
                t["status"] = "failed"
                t["error"] = "Could not write the record file: %s" % scrub(e)
            finally:
                leftover = job.sinks.pop(t["table_id"], None)
                if leftover:
                    leftover.abort()
        for t in job.tables:
            if t["status"] in ("pending", "running"):
                t["status"] = "skipped"
        if job.status == "running":
            job.status = "cancelled" if job.cancel.is_set() else "done"
    except Exception as e:  # never let the thread die silently
        job.status = "error"
        job.error = "Unexpected error: %s" % scrub(e)
        for t in job.tables:
            if t["status"] in ("pending", "running"):
                t["status"] = "skipped"
        print(scrub(traceback.format_exc()), file=sys.stderr)
    finally:
        job.finished_at = utc_now()


def api_profile_status(_q=None):
    job = JOB["current"]
    if not job:
        return {"job": None}
    return {"job": {"id": job.id, "status": job.status, "error": job.error, "scope": job.scope, "cap": job.cap,
                    "started_at": job.started_at, "finished_at": job.finished_at, "api": job.api.as_dict(),
                    "save_records": job.save_records, "download_files": job.download_files, "tables": [dict(t) for t in job.tables]}}


def api_profile_cancel(_body=None):
    job = JOB["current"]
    if not job or job.status != "running":
        raise AppError("No profiling run is in progress.")
    job.cancel.set()
    return {"cancelling": True}


def api_profile_results(q):
    base = (q.get("base_id") or [""])[0]
    table = (q.get("table_id") or [""])[0]
    with db() as conn:
        has_len = _has_max_length(conn)
    sql = ("SELECT f.base_id, f.table_id, f.table_name, f.field_id, f.field_name, f.data_type, f.row_count, "
           "f.null_count, f.cardinality, f.cardinality_is_capped, f.result_type, %s AS max_length, %s AS stale FROM airtable_fields f WHERE 1=1"
           % ("f.max_length" if has_len else "NULL", STALE_SQL))
    args = []
    if base:
        sql += " AND f.base_id=?"
        args.append(base)
    if table:
        sql += " AND f.table_id=?"
        args.append(table)
    sql += " ORDER BY f.base_id, lower(f.table_name), f.table_id, lower(f.field_name), f.field_id"
    with db() as conn:
        rows = conn.execute(sql, args).fetchall()
    out = []
    for r in rows:
        rc = r["row_count"] or 0
        capped = bool(r["cardinality_is_capped"])
        out.append({"base_id": r["base_id"], "table_id": r["table_id"], "table_name": r["table_name"],
                    "field_id": r["field_id"], "field_name": r["field_name"], "data_type": r["data_type"],
                    "row_count": rc, "null_count": r["null_count"] or 0,
                    "null_pct": round(100.0 * (r["null_count"] or 0) / rc, 1) if rc else None,
                    "cardinality": r["cardinality"], "cardinality_capped": capped,
                    "max_length": r["max_length"], "length_hint": fieldlength.hint(r["field_name"], r["field_id"], r["data_type"], r["result_type"], r["max_length"]),
                    "stale": bool(r["stale"])})
    return {"rows": out}


# --------------------------------------------------------------------------
# Optional record capture: while profiling reads every page, it can also write every record, every field, into
# temporary JSON files (a toggle on the profiling run, so there is one pass over the data, not two).
# Record values go ONLY to these files: never to SQLite, the API call log, runbook entries, error messages or the
# browser. The browser sees counts, sizes and checksums, never values.
# --------------------------------------------------------------------------
ID_SAFE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_manifest_lock = threading.Lock()
EXTRACT_FORMAT = "airtable-table-extract/1"


def extract_dir():
    d = (load_config()[0].get("extract_dir") or "data_extract")
    return os.path.abspath(d if os.path.isabs(d) else os.path.join(BASE_DIR, d))


def _extract_path(base_id, table_id):
    if not ID_SAFE_RE.match(base_id or "") or not ID_SAFE_RE.match(table_id or ""):
        raise AppError("A base or table ID contains characters that are not allowed in a file name.")
    return os.path.join(extract_dir(), base_id, table_id + ".json")


def _manifest_path():
    return os.path.join(extract_dir(), "manifest.json")


def _read_manifest():
    try:
        with open(_manifest_path(), encoding="utf-8") as f:
            m = json.load(f)
        return m if isinstance(m, dict) and isinstance(m.get("tables"), list) else {"tables": []}
    except (OSError, ValueError):
        return {"tables": []}


def _write_manifest(m):
    path = _manifest_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(m, f, indent=1)
    os.replace(tmp, path)


def _file_digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _private(path, is_dir=False):
    try:
        os.chmod(path, 0o700 if is_dir else 0o600)   # best effort; Windows ignores most of this
    except OSError:
        pass


class RecordSink:
    """Streams one table's records into <extract_dir>/<base>/<table>.json while profiling reads the pages.
    The file is written to a .tmp name and only replaces the previous file in finish(), so a table that fails
    partway leaves its earlier file untouched."""

    def __init__(self, job, t):
        self.path = _extract_path(t["base_id"], t["table_id"])
        self.tmp = self.path + ".tmp"
        self.t, self.n, self.seen = t, 0, set()
        self.job = job
        self.att_fields = [fid for fid, ftype in job.fields[t["table_id"]] if ftype == "multipleAttachments"] \
            if job.download_files else []
        self.att_index = []    # one entry per (record, field, attachment); status pending until its file is saved
        self.refreshed_at = {}   # record -> when this run last asked Airtable for its links (never again within ATT_LINK_GAP)
        self.urls, self.link_time = {}, {}   # IN MEMORY ONLY (a link is never written anywhere): (record, field, attachment) -> link; record -> when its links were fetched
        self.prior = _read_prior_att_index(t) if self.att_fields else {}   # attachment id -> entry from the last run
        self.captured = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.fields_meta = [{"field_id": fid, "field_name": job.names.get(fid, fid), "data_type": ftype}
                            for fid, ftype in job.fields[t["table_id"]]]
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        _private(extract_dir(), True)
        _private(os.path.dirname(self.path), True)
        self.f = open(self.tmp, "w", encoding="utf-8")
        _private(self.tmp)
        self.f.write('{"format":%s,"base_id":%s,"table_id":%s,"table_name":%s,"captured_at":%s,"fields":%s,"records":['
                     % tuple(json.dumps(x, ensure_ascii=False) for x in
                             (EXTRACT_FORMAT, t["base_id"], t["table_id"], t["table_name"], self.captured,
                              self.fields_meta)))

    def add(self, rec):
        rid = rec.get("id")
        if not rid or rid in self.seen:
            raise AppError("Airtable returned a record twice (or without an ID) while paging %s, which can happen "
                           "when the table is edited during the run. Run it again." % self.t["table_name"])
        self.seen.add(rid)
        self.f.write(("," if self.n else "") + json.dumps(rec, ensure_ascii=False, separators=(",", ":")))
        self.n += 1
        if self.att_fields:
            self._attachments(rec)

    def _attachments(self, rec):
        """List this record's attachments in the index and remember its links in memory. The files are pulled after every
        record is saved (pull_files), so no page cursor sits idle during a long download."""
        for fid in self.att_fields:
            for a in (rec.get("fields") or {}).get(fid) or []:
                if not isinstance(a, dict):
                    continue
                aid = a.get("id")
                e = {"record_id": rec.get("id"), "field_id": fid, "attachment_id": aid, "filename": a.get("filename"),
                     "type": a.get("type"), "size": a.get("size"), "file": None, "bytes": None, "sha256": None,
                     "status": "pending", "error": None}
                if not isinstance(aid, str) or not ID_SAFE_RE.match(aid):
                    e.update(status="failed", error="attachment has no usable ID")
                else:
                    have = existing_attachment(self.t["base_id"], e, self.prior, hash_new=False)
                    if have:
                        e.update(have)
                    elif isinstance(a.get("url"), str):
                        self.urls[(e["record_id"], fid, aid)] = a["url"]
                        self.link_time[e["record_id"]] = time.monotonic()
                self.att_index.append(e)

    def _save_log(self):
        """Save the index after one file. A save that fails (a file lock, a full disk) does not stop the pull at once: the next file saves everything again.
        Five failures in a row do stop it, because without the log a stop could not be resumed."""
        try:
            self._write_att_index()
            self.save_fails = 0
        except OSError:
            self.save_fails = getattr(self, "save_fails", 0) + 1
            if self.save_fails >= 5:
                raise

    def _count_att(self):
        done = {e["attachment_id"]: e for e in self.att_index if e["status"] in ("downloaded", "existing")}
        t = self.t
        t["files"], t["file_bytes"] = len(done), sum(e["bytes"] or 0 for e in done.values())
        t["file_failed"] = sum(1 for e in self.att_index if e["status"] == "failed")
        t["files_pending"] = sum(1 for e in self.att_index if e["status"] == "pending")

    def _refresh_links(self, rids):
        """ONE call for up to ATT_REFRESH_BATCH records (a list filtered by record ID): stores their new links and returns the set Airtable did not return."""
        t = self.t
        formula = "OR(%s)" % ",".join('RECORD_ID()="%s"' % r for r in rids)
        body = api_call(purpose="attachment_links", path="/v0/%s/%s" % (quote(t["base_id"], safe=""), quote(t["table_id"], safe="")),
                        query={"filterByFormula": formula, "pageSize": 100, "returnFieldsByFieldId": "true"},
                        base_id=t["base_id"], table_id=t["table_id"], stats=self.job.api, cancel=self.job.cancel)
        now, seen = time.monotonic(), set()
        for rec in body.get("records") or []:
            rid = rec.get("id")
            seen.add(rid)
            for fid in self.att_fields:
                for a in (rec.get("fields") or {}).get(fid) or []:
                    if isinstance(a, dict) and isinstance(a.get("id"), str) and isinstance(a.get("url"), str):
                        self.urls[(rid, fid, a["id"])] = a["url"]
            self.link_time[rid] = self.refreshed_at[rid] = now
        return set(rids) - seen

    def pull_files(self):
        """Phase 2: download every pending attachment with the links read in phase 1, record by record. Never raises.
        A link is used as it is (no Airtable call) until fewer than ATT_LINK_MARGIN seconds of its ATT_LINK_LIFETIME remain; then
        ONE call refreshes a batch of ATT_REFRESH_BATCH records, so a long pull costs a handful of calls per window, never one per file.
        The index is saved to disk after EVERY file (once it is downloaded and hashed), so a stop (Cancel, an outage, a bad token, a full disk) loses
        nothing: run it again and files already on disk are kept and only the rest is fetched."""
        t, job = self.t, self.job
        groups = {}
        for e in self.att_index:
            if e["status"] == "pending":
                groups.setdefault(e["record_id"], []).append(e)
        order = list(groups)
        self._count_att()
        stop, since, last, dl_fails, api_fails = None, 0, time.monotonic(), 0, 0
        gone = set()

        def refresh(pos, older_than):
            """Refresh record order[pos] and the next records whose links are older than `older_than` seconds. Returns a stop message or None; raises ApiError."""
            nonlocal api_fails
            now = time.monotonic()
            batch = [order[pos]] + [r for r in order[pos + 1:] if any(x["status"] == "pending" for x in groups[r]) and now - self.link_time.get(r, -1e9) > older_than and now - self.refreshed_at.get(r, -1e9) > ATT_LINK_GAP]
            batch = [r for r in batch if isinstance(r, str) and ID_SAFE_RE.match(r)][:ATT_REFRESH_BATCH]
            if order[pos] not in batch:
                return None
            gone.update(self._refresh_links(batch))
            api_fails = 0
            return None

        try:
            for pos, rid in enumerate(order):
                if job.cancel.is_set():
                    raise Cancelled()
                entries = groups[rid]
                need = []
                for e in entries:
                    have = existing_attachment(t["base_id"], e, self.prior)
                    if have:
                        e.update(have)
                        if (self.prior.get(e["attachment_id"]) or {}).get("sha256") != have["sha256"]:
                            self._save_log()            # a file found on disk and just hashed: log it now
                    else:
                        need.append(e)
                if need and not (isinstance(rid, str) and ID_SAFE_RE.match(rid)):
                    for e in need:
                        e.update(status="failed", error="the record has no usable ID")
                    need = []
                if need and time.monotonic() - self.link_time.get(rid, -1e9) > ATT_LINK_LIFETIME - ATT_LINK_MARGIN and time.monotonic() - self.refreshed_at.get(rid, -1e9) > ATT_LINK_GAP:
                    try:
                        refresh(pos, ATT_LINK_LIFETIME - ATT_LINK_MARGIN)
                    except ApiError as ex:
                        code = ex.http_status
                        api_fails += 1
                        if code in (401, 403):
                            stop = "Airtable refused the token (HTTP %d). Fix the token or its access, then run it again." % code
                            break
                        why = "could not get a fresh link for the record (%s)" % (("HTTP %d" % code) if code else "no answer from Airtable")
                        for e in need:
                            e.update(status="failed", error=why)
                        need = []
                        if api_fails >= 5:
                            stop = "Airtable would not give a fresh link five times in a row (last: %s). It may be down or limiting this token." % why
                            break
                for e in need:
                    key = (rid, e["field_id"], e["attachment_id"])
                    if rid in gone:
                        e.update(status="failed", error="the record is no longer in Airtable")
                        continue
                    if key not in self.urls:
                        e.update(status="failed", error="the attachment is no longer on the record")
                        continue
                    meta = {"id": e["attachment_id"], "url": self.urls[key], "filename": e["filename"], "type": e["type"], "size": e["size"]}
                    res = download_attachment(t["base_id"], meta, job.cancel)
                    if res["status"] == "failed" and str(res.get("error", "")).startswith("link expired") and time.monotonic() - self.link_time.get(rid, 0) > ATT_LINK_GAP:
                        # a link died earlier than the clock says (or the window is shorter than assumed): one batch refresh, one retry. A link
                        # refreshed less than ATT_LINK_GAP ago is never refreshed again for a failure, so a file that is simply gone costs no call.
                        try:
                            refresh(pos, ATT_LINK_GAP)
                            if rid in gone:
                                e.update(status="failed", error="the record is no longer in Airtable")
                                continue
                            if key in self.urls:
                                meta["url"] = self.urls[key]
                                res = download_attachment(t["base_id"], meta, job.cancel)
                        except ApiError as ex:
                            if ex.http_status in (401, 403):
                                stop = "Airtable refused the token (HTTP %d). Fix the token or its access, then run it again." % ex.http_status
                                break
                    e.update({k: res.get(k) for k in ("file", "bytes", "sha256")}, status=res["status"], error=res.get("error"))
                    self._save_log()                    # logged the moment the file is saved and hashed, so a crash loses nothing
                    dl_fails = dl_fails + 1 if res["status"] == "failed" else 0
                    if dl_fails >= 10:
                        stop = "Ten files in a row could not be downloaded (last: %s). The file host may be down, or the disk may be full." % res.get("error")
                        break
                self._count_att()
                since += len(entries)
                if since >= 25 or time.monotonic() - last > 60:
                    self._checkpoint()     # the index itself is saved per file; this also refreshes the manifest's totals
                    since, last = 0, time.monotonic()
                if stop:
                    break
        except Cancelled:
            stop = "Stopped by Cancel."
        except OSError as ex:     # the log cannot be written: without it a stop cannot be resumed safely
            stop = "The attachment index could not be saved (%s), so the pull stopped." % scrub(ex)
        except Exception as ex:   # the records are already saved: report it, keep the index, never lose the place
            stop = "Unexpected error while pulling files: %s" % scrub(ex)
        finally:
            self._count_att()
            try:
                self._checkpoint(final=True)
            except OSError as ex:
                stop = (stop + " " if stop else "") + "The attachment index could not be saved (%s)." % scrub(ex)
        left = t["files_pending"]
        t["files_note"] = stop or ("%d file(s) are still not downloaded: run it again to try them." % t["file_failed"] if t["file_failed"] else None)
        if stop and not job.cancel.is_set():
            write_runbook("attachment_files:%s" % t["table_id"],
                          "The file pull for %s stopped with %d file(s) not yet downloaded. %s" % (nr.ref(t["table_name"], t["table_id"]), left, stop),
                          root_cause=stop,
                          mitigation="Nothing was lost: the records are saved and so is the index. Run Stage 1 again with the download box ticked; files already on disk are kept and only the rest is fetched.",
                          preventative="Check the attachment download report (Stage 1) for what is still missing.")

    def _checkpoint(self, final=False):
        """Save the index and bring the manifest's totals for this table up to date."""
        att = self._write_att_index()
        with _manifest_lock:
            m = _read_manifest()
            for x in m["tables"]:
                if x.get("table_id") == self.t["table_id"]:
                    x["attachments"] = att
            _write_manifest(m)

    def finish(self):
        t = self.t
        self.f.write('],"record_count":%d}' % self.n)
        self.f.close()
        os.replace(self.tmp, self.path)
        att = None
        if self.job.download_files:
            att = self._write_att_index()
        entry = {"base_id": t["base_id"], "table_id": t["table_id"], "table_name": t["table_name"],
                 "file": "%s/%s.json" % (t["base_id"], t["table_id"]), "record_count": self.n,
                 "bytes": os.path.getsize(self.path), "sha256": _file_digest(self.path),
                 "captured_at": self.captured, "fields": len(self.fields_meta)}
        if att:
            entry["attachments"] = att
        with _manifest_lock:
            m = _read_manifest()
            m["tables"] = [x for x in m["tables"] if x.get("table_id") != t["table_id"]] + [entry]
            m["tables"].sort(key=lambda x: (x["base_id"], x["table_name"].lower(), x["table_id"]))
            m["note"] = ("Temporary working copy of Airtable record data. Contains record values; keep it out of "
                         "source control and delete it when the migration no longer needs it. This manifest holds "
                         "counts and checksums only.")
            _write_manifest(m)

    def _write_att_index(self):
        t = self.t
        ipath = os.path.join(os.path.dirname(self.path), t["table_id"] + ".attachments.json")
        tmp = ipath + ".tmp"
        failed = [e for e in self.att_index if e["status"] == "failed"]
        pending = sum(1 for e in self.att_index if e["status"] == "pending")
        doc = {"format": "airtable-attachment-index/1", "base_id": t["base_id"], "table_id": t["table_id"],
               "captured_at": self.captured, "folder": "attachments", "complete": pending == 0, "attachments": self.att_index}
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())    # on disk before it replaces the old index, so a crash leaves either the old or the new one whole
        _private(tmp)
        for attempt in range(5):
            try:
                os.replace(tmp, ipath)
                break
            except PermissionError:      # Windows: another program (a virus scan, an open viewer) holds the file for a moment
                if attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
        uniq = {e["attachment_id"]: e for e in self.att_index if e["status"] in ("downloaded", "existing")}
        return {"files": len(uniq), "bytes": sum(e["bytes"] or 0 for e in uniq.values()), "failed": len(failed), "pending": pending,
                "index": "%s/%s.attachments.json" % (t["base_id"], t["table_id"])}

    def abort(self):
        try:
            self.f.close()
        except OSError:
            pass
        try:
            os.remove(self.tmp)
        except OSError:
            pass


# --------------------------------------------------------------------------
# Attachment files. Airtable's attachment links are signed and expire after a few hours, so the files are
# downloaded in the same pass that reads the records. The links are NOT secret-free: they are never logged,
# never put in an error message and never sent to the browser, and the Airtable token is never sent to them.
# --------------------------------------------------------------------------
ATT_HOST_SUFFIXES = ("airtableusercontent.com", "airtable.com")
ATT_CHUNK = 256 * 1024
ATT_TRIES = 3
# Airtable's file links last about two hours (observed by the owner, December 2026: PROVISIONAL). A link is used as it is until
# fewer than LINK_MARGIN seconds remain; only then is a whole batch of records asked for fresh links in ONE call. Overridable for tests.
ATT_LINK_LIFETIME = float(os.environ.get("AT_LINK_LIFETIME", "7200"))
ATT_LINK_MARGIN = float(os.environ.get("AT_LINK_MARGIN", "600"))
ATT_LINK_GAP = float(os.environ.get("AT_LINK_GAP", "60"))   # a record's links are never fetched again within this many seconds of the last time (no call storms)
ATT_REFRESH_BATCH = 50                                       # records per refresh call (the formula and URL stay short)
ATT_GONE = (401, 403, 404, 410, 422)   # the link has expired or the file is gone: retrying cannot help, so fail at once


def existing_attachment(base_id, meta, prior=None, hash_new=True):
    """The result of a file already saved correctly (right name, and the size Airtable reported), or None. The SHA-256 is
    taken from the last run's index when it still describes the same file, so a rerun does not read every file again.
    With hash_new False a file the last index does not vouch for is not read (None): the page loop must stay fast."""
    aid = meta.get("attachment_id")
    if not isinstance(aid, str) or not ID_SAFE_RE.match(aid):
        return None
    rel = "attachments/%s.%s" % (aid, attachment_ext(meta.get("filename"), meta.get("type")))
    path = os.path.join(extract_dir(), base_id, rel)
    want = meta.get("size") if isinstance(meta.get("size"), int) else None
    try:
        if not os.path.isfile(path):
            return None
        size = os.path.getsize(path)
        if want is not None and size != want:
            return None
        p = (prior or {}).get(aid) or {}
        if p.get("file") == rel and p.get("bytes") == size and isinstance(p.get("sha256"), str):
            digest = p["sha256"]
        elif hash_new:
            digest = _file_digest(path)
        else:
            return None
    except OSError:
        return None
    return {"status": "existing", "file": rel, "bytes": size, "sha256": digest, "error": None}


def _read_prior_att_index(t):
    """attachment id -> entry from the table's last attachment index (empty when there is none or it cannot be read)."""
    try:
        with open(os.path.join(extract_dir(), t["base_id"], t["table_id"] + ".attachments.json"), encoding="utf-8") as f:
            doc = json.load(f)
        return {e["attachment_id"]: e for e in doc["attachments"] if isinstance(e, dict) and isinstance(e.get("attachment_id"), str)}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def attachment_ext(filename, mime):
    """Extension for the saved file: the one in the original filename if it is plain, else one from the MIME type."""
    ext = os.path.splitext(str(filename or ""))[1].lstrip(".").lower()
    if re.match(r"^[a-z0-9]{1,10}$", ext):
        return ext
    guess = (mimetypes.guess_extension(str(mime or "").split(";")[0].strip()) or "").lstrip(".").lower()
    if guess == "jpe":
        guess = "jpg"
    return guess if re.match(r"^[a-z0-9]{1,10}$", guess) else "bin"


def _attachment_url_ok(url):
    if not isinstance(url, str):
        return False
    if AIRTABLE_API_BASE != "https://api.airtable.com" and url.startswith(AIRTABLE_API_BASE + "/"):
        return True   # the mock-server test plan serves files from the mock
    u = urlparse(url)
    h = (u.hostname or "").lower()
    return u.scheme == "https" and any(h == x or h.endswith("." + x) for x in ATT_HOST_SUFFIXES)


def download_attachment(base_id, a, cancel):
    """Download one attachment to <extract_dir>/<base>/attachments/<attachment id>.<ext>. Never raises for a bad
    file (the result says failed and why, without the link); raises Cancelled if the run is cancelled."""
    aid = a.get("id")
    if not isinstance(aid, str) or not ID_SAFE_RE.match(aid):
        return {"status": "failed", "error": "attachment has no usable ID"}
    if not _attachment_url_ok(a.get("url")):
        return {"status": "failed", "error": "attachment link is not an Airtable file link"}
    ext = attachment_ext(a.get("filename"), a.get("type"))
    rel = "attachments/%s.%s" % (aid, ext)
    d = os.path.join(extract_dir(), base_id, "attachments")
    path, part = os.path.join(d, "%s.%s" % (aid, ext)), os.path.join(d, "%s.%s.part" % (aid, ext))
    want = a.get("size") if isinstance(a.get("size"), int) else None
    os.makedirs(d, exist_ok=True)
    _private(extract_dir(), True)
    _private(os.path.dirname(d), True)
    _private(d, True)
    if os.path.isfile(path) and (want is None or os.path.getsize(path) == want):   # already have it: keep it
        return {"status": "existing", "file": rel, "bytes": os.path.getsize(path), "sha256": _file_digest(path)}
    err = "download failed"
    for attempt in range(ATT_TRIES):
        if cancel.is_set():
            raise Cancelled()
        h, n = hashlib.sha256(), 0
        try:
            # No Authorization header: the link is already signed, and the token must never leave for another host.
            req = urllib.request.Request(a["url"], method="GET", headers={"User-Agent": "airtable-migration-control"})
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp, open(part, "wb") as out:
                _private(part)
                while True:
                    if cancel.is_set():
                        raise Cancelled()
                    chunk = resp.read(ATT_CHUNK)
                    if not chunk:
                        break
                    out.write(chunk)
                    h.update(chunk)
                    n += len(chunk)
            if want is not None and n != want:
                err = "downloaded %d bytes but Airtable reported %d" % (n, want)
                continue
            os.replace(part, path)
            return {"status": "downloaded", "file": rel, "bytes": n, "sha256": h.hexdigest()}
        except Cancelled:
            _rm(part)
            raise
        except urllib.error.HTTPError as e:
            if e.code in ATT_GONE:
                _rm(part)
                return {"status": "failed", "error": "link expired or file no longer available (HTTP %d)" % e.code}
            err = "HTTP %d" % e.code
        except (urllib.error.URLError, http.client.HTTPException, socket.timeout, TimeoutError, ConnectionError) as e:
            err = "network error (%s)" % type(e).__name__    # the exception text can contain the link, so it is not kept
        except OSError as e:
            _rm(part)
            return {"status": "failed", "error": "could not write the file (%s)" % type(e).__name__}
        time.sleep(min(2.0 ** attempt, 8.0) * (0.2 if AIRTABLE_API_BASE != "https://api.airtable.com" else 1.0))
    _rm(part)
    return {"status": "failed", "error": err}


def _rm(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _profile_row_counts():
    with db() as conn:
        return {r[0]: r[1] for r in conn.execute(
            "SELECT f.table_id, MAX(f.row_count) FROM airtable_fields f WHERE NOT %s GROUP BY f.table_id" % STALE_SQL)}


def api_extract_files(_q=None):
    """What is on disk, from the manifest: counts, sizes, checksums and a count check against the profile. No values."""
    counts = _profile_row_counts()
    out = []
    with _manifest_lock:
        m = _read_manifest()
    for e in m["tables"]:
        try:
            path = _extract_path(e["base_id"], e["table_id"])
            if not os.path.isfile(path):
                continue
            size = os.path.getsize(path)
        except (AppError, OSError):
            continue
        prof = counts.get(e["table_id"]) or 0
        check = "no profile" if not prof and e["record_count"] else ("matches profile" if prof == e["record_count"] else "differs from profile (%s)" % prof)
        out.append(dict(e, bytes=size, check=check))
    return {"folder": extract_dir(), "files": out,
            "total_records": sum(x["record_count"] for x in out), "total_bytes": sum(x["bytes"] for x in out),
            "total_attachment_files": sum((x.get("attachments") or {}).get("files", 0) for x in out),
            "total_attachment_bytes": sum((x.get("attachments") or {}).get("bytes", 0) for x in out),
            "total_attachment_failed": sum((x.get("attachments") or {}).get("failed", 0) for x in out)}


def _download_report(q):
    verify = (q.get("verify") or [""])[0] == "1"
    with _manifest_lock:
        m = _read_manifest()
    return attachreport.build(extract_dir(), m["tables"], verify)


def api_attachment_download_report(q):
    """Which saved attachment files are missing, short or changed (so must be downloaded again). Counts, IDs and reasons only. verify=1 also re-hashes every file."""
    r = _download_report(q)
    return {"totals": r["totals"], "tables": r["tables"], "leftover_part_files": r["leftovers"], "problems": r["rows"][:2000], "problems_total": len(r["rows"])}


def api_export_attachment_download_report(q):
    r = _download_report(q)
    body = _csv_bytes(attachreport.COLUMNS, [[row[c] for c in attachreport.COLUMNS] for row in r["rows"]])
    return (body, "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="attachment_download_report_%s.csv"' % _stamp()})


def api_extract_delete(body):
    """Delete the extracted files (all, or one base) and their manifest entries. The database is not touched."""
    raw = (body or {}).get("base_id")
    only = check_base_id(raw) if raw else None
    root, removed = extract_dir(), 0
    try:
        subdirs = sorted(d for d in os.listdir(root) if BASE_ID_RE.match(d) and os.path.isdir(os.path.join(root, d)))
    except OSError:
        subdirs = []
    for d in subdirs:
        if only and d != only:
            continue
        p = os.path.join(root, d)
        for fn in os.listdir(p):
            if fn == "attachments" and os.path.isdir(os.path.join(p, fn)):
                ad = os.path.join(p, fn)
                for af in os.listdir(ad):
                    if re.match(r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9]{1,10}){1,2}$", af):
                        try:
                            os.remove(os.path.join(ad, af))
                            removed += 1
                        except OSError as e:
                            raise AppError("Could not delete %s/attachments/%s: %s" % (d, af, scrub(e)))
                try:
                    os.rmdir(ad)
                except OSError:
                    pass
            elif re.match(r"^[A-Za-z0-9_-]+(\.attachments)?\.json(\.tmp)?$", fn):
                try:
                    os.remove(os.path.join(p, fn))
                    removed += 1
                except OSError as e:
                    raise AppError("Could not delete %s/%s: %s" % (d, fn, scrub(e)))
        try:
            os.rmdir(p)
        except OSError:
            pass
    with _manifest_lock:
        m = _read_manifest()
        m["tables"] = [x for x in m["tables"] if only and x.get("base_id") != only]
        try:
            if m["tables"]:
                _write_manifest(m)
            elif os.path.exists(_manifest_path()):
                os.remove(_manifest_path())
        except OSError as e:
            raise AppError("Could not update the manifest: %s" % scrub(e))
    try:
        os.rmdir(root)
    except OSError:
        pass
    return {"removed": removed}


# --------------------------------------------------------------------------
# Call log + runbook panels
# --------------------------------------------------------------------------
def api_calllog(q):
    def one(name):
        return (q.get(name) or [""])[0]
    where, args = [], []
    if one("failures") in ("1", "true"):
        where.append("success=0")
    if one("table_id"):
        where.append("table_id=?")
        args.append(one("table_id"))
    if one("purpose"):
        where.append("purpose=?")
        args.append(one("purpose"))
    try:
        limit = max(1, min(int(one("limit") or 100), 500))
    except ValueError:
        limit = 100
    w = (" WHERE " + " AND ".join(where)) if where else ""
    with db() as conn:
        rows = conn.execute("SELECT * FROM api_call_log%s ORDER BY call_id DESC LIMIT ?" % w, args + [limit]).fetchall()
        tot = conn.execute("SELECT COUNT(*), COALESCE(SUM(success),0) FROM api_call_log%s" % w, args).fetchone()
        purposes = [r[0] for r in conn.execute("SELECT DISTINCT purpose FROM api_call_log ORDER BY purpose")]
        tables = [r[0] for r in conn.execute("SELECT DISTINCT table_id FROM api_call_log WHERE table_id IS NOT NULL ORDER BY table_id")]
    return {"rows": [dict(r) for r in rows],
            "summary": {"total": tot[0], "success": tot[1], "failure": tot[0] - tot[1]},
            "purposes": purposes, "table_ids": tables}


def api_runbook(q):
    status = (q.get("status") or ["OPEN"])[0]
    with db() as conn:
        if status == "ALL":
            rows = conn.execute("SELECT * FROM runbook_logs ORDER BY error_id DESC LIMIT 100").fetchall()
        else:
            rows = conn.execute("SELECT * FROM runbook_logs WHERE status=? ORDER BY error_id DESC LIMIT 100",
                                (status,)).fetchall()
    return {"rows": [dict(r) for r in rows]}


# --------------------------------------------------------------------------
# Load order report (self-contained HTML, also packaged as MHTML)
# Generated from the database only. Contains schema metadata, never record data. No LLM involved.
# --------------------------------------------------------------------------
def esc(x):
    return _html.escape("" if x is None else str(x), quote=True)


def _ts(ts):
    return (str(ts)[:19] + " UTC") if ts else "unknown"


def _code(x):
    return "<code>%s</code>" % esc(x)


REPORT_CSS = """
body{font:14px/1.5 -apple-system,"Segoe UI",Roboto,Arial,sans-serif;color:#1d2330;margin:0;background:#fff}
main{max-width:1180px;margin:0 auto;padding:24px 28px 48px}
h1{font-size:24px;margin:0 0 4px}
h2{font-size:18px;margin:34px 0 8px;padding-bottom:4px;border-bottom:2px solid #1f5fd1}
h3{font-size:15px;margin:20px 0 6px}
.meta{color:#5d667a;font-size:13px}
table{border-collapse:collapse;width:100%;margin:8px 0 14px;font-size:12.5px}
th,td{border:1px solid #d5d9e2;padding:4px 7px;text-align:left;vertical-align:top}
th{background:#eef1f7}
td.n,th.n{text-align:right}
code{background:#eef0f4;padding:0 4px;border-radius:3px;font-size:12px;white-space:nowrap}
.rep{color:#a0a8b8}
tr.second td{background:#fff6e5}
.box{border:1px solid #d5d9e2;border-radius:6px;padding:10px 14px;margin:10px 0;background:#f8f9fc}
.box.warn{background:#fff3df;border-color:#f0cf9a}
.box.err{background:#fdeceb;border-color:#f0b8b3}
.tag{display:inline-block;font-size:11px;padding:0 6px;border-radius:8px;background:#e9ecf3;margin-left:4px}
.tag.warn{background:#ffe5b8}
.graph{overflow:auto;border:1px solid #d5d9e2;border-radius:6px;padding:6px;background:#fcfcfd}
li{margin:3px 0}
.sign td{height:34px}
@media print{main{max-width:none;padding:0}h2{break-after:avoid}tr{break-inside:avoid}.graph{overflow:visible}}
"""

MODE_TEXT = {
    "literal": ("Literal",
                "Every link field is a dependency: a table that links to another table is the child, and the "
                "linked table is its parent. Self-links are ignored for ordering."),
    "collapse": ("Resolve two-way link pairs",
                 "As Literal, except that a link field and its inverse (a two-way pair) are resolved with "
                 "Airtable's single-record-link hint. If exactly one side is a single-record link, that side's "
                 "table is the child and only that field orders the load. Otherwise the pair adds no ordering "
                 "and its links are set in a second pass."),
    "confirmed": ("Confirmed link directions",
                  "Each link pair follows the direction a person confirmed in Stage 1, step 4 (Link directions). "
                  "A pair that is still undecided keeps its literal edges, so the order is provisional until every "
                  "pair is decided. Automatic pairs never bind the order: they are settled by the other decisions, "
                  "or flagged when the tool had to choose."),
}


def svg_graph(nodes, edges, self_tables):
    """Dependency graph as inline SVG. Parents on the left, children on the right."""
    if not nodes:
        return ""
    W, H, GX, GY, PAD = 210, 30, 90, 16, 20
    cols = {}
    for n in nodes:
        cols.setdefault(n["dependency_depth"], []).append(n)
    depths = sorted(cols)
    pos, max_rows = {}, 0
    for ci, d in enumerate(depths):
        cols[d].sort(key=lambda n: n["load_order_sequence"])
        max_rows = max(max_rows, len(cols[d]))
        for ri, n in enumerate(cols[d]):
            pos[n["table_id"]] = (PAD + ci * (W + GX), PAD + ri * (H + GY))
    width = PAD * 2 + len(depths) * W + (len(depths) - 1) * GX + 40
    height = PAD * 2 + max_rows * H + (max_rows - 1) * GY
    cyc = {n["table_id"] for n in nodes if n["in_cycle"]}
    names = {n["table_id"]: n["table_name"] for n in nodes}
    o = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" role="img" '
         'aria-label="Table dependency graph" style="max-width:100%%;height:auto;font:12px sans-serif">'
         % (width, height, width, height)]
    for mid, color in (("arr", "#8a93a6"), ("arrc", "#b3261e")):
        o.append('<defs><marker id="%s" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
                 'orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="%s"/></marker></defs>' % (mid, color))
    for e in edges:
        p, c = pos.get(e["parent"]), pos.get(e["child"])
        if not p or not c:
            continue
        in_cyc = e["parent"] in cyc and e["child"] in cyc
        if p[0] == c[0]:
            x1, y1, y2 = p[0] + W, p[1] + H / 2, c[1] + H / 2
            d = "M%g,%g C%g,%g %g,%g %g,%g" % (x1, y1, x1 + 45, y1, x1 + 45, y2, x1, y2)
        else:
            x1, y1, x2, y2 = p[0] + W, p[1] + H / 2, c[0], c[1] + H / 2
            mx = (x1 + x2) / 2
            d = "M%g,%g C%g,%g %g,%g %g,%g" % (x1, y1, mx, y1, mx, y2, x2, y2)
        o.append('<path d="%s" fill="none" stroke="%s" stroke-width="1.3" marker-end="url(#%s)"><title>%s</title></path>'
                 % (d, "#b3261e" if in_cyc else "#8a93a6", "arrc" if in_cyc else "arr",
                    esc("%s → %s: %s" % (names.get(e["parent"]), names.get(e["child"]), ", ".join(e["fields"])))))
    for n in nodes:
        x, y = pos[n["table_id"]]
        label = "%d. %s" % (n["load_order_sequence"], n["table_name"])
        if len(label) > 30:
            label = label[:29] + "…"
        o.append('<g><rect x="%d" y="%d" width="%d" height="%d" rx="5" fill="%s" stroke="%s" stroke-width="%s"/>'
                 '<text x="%d" y="%d" fill="#1d2330">%s</text>%s<title>%s</title></g>'
                 % (x, y, W, H, "#fff6f5" if n["in_cycle"] else "#fff", "#b3261e" if n["in_cycle"] else "#7b8498",
                    "2" if n["in_cycle"] else "1.2", x + 8, y + H // 2 + 4, esc(label),
                    ('<text x="%d" y="%d" fill="#1d2330">↻</text>' % (x + W - 18, y + H // 2 + 4))
                    if n["table_id"] in self_tables else "",
                    esc("%s (%s)" % (n["table_name"], n["table_id"]))))
    o.append("</svg>")
    return "".join(o)


def human_bytes(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024


def _tr(cells, cls=""):
    return "<tr%s>%s</tr>" % ((' class="%s"' % cls) if cls else "", "".join(cells))


def _td(html_text, cls=""):
    return "<td%s>%s</td>" % ((' class="%s"' % cls) if cls else "", html_text)


def _th(labels):
    return "<tr>%s</tr>" % "".join("<th%s>%s</th>" % (' class="n"' if l.endswith("#") or l == "Depth" else "", l)
                                   for l in labels)


def build_report(mode):
    if mode not in MODE_TEXT:
        raise AppError("Unknown link-handling mode.")
    with db() as conn:
        g = compute_graph(conn, mode)
        frows = conn.execute("SELECT f.*, %s AS stale FROM airtable_fields f ORDER BY f.base_id, "
                             "lower(f.table_name), f.table_id, lower(f.field_name), f.field_id" % STALE_SQL).fetchall()
        saved = [{"table_id": r["table_id"], "table_name": r["table_name"],
                  "parent_table_ids": json.loads(r["parent_table_ids"] or "[]"),
                  "load_order_sequence": r["load_order_sequence"], "dependency_depth": r["dependency_depth"]}
                 for r in conn.execute("SELECT * FROM dependency_matrix ORDER BY load_order_sequence")]
        audits = [dict(r) for r in conn.execute(
            "SELECT error_id, timestamp, failing_component, error_message, root_cause_summary FROM runbook_logs "
            "WHERE failing_component LIKE 'schema_ingest:%' ORDER BY error_id")]
        db_name = os.path.basename(STATE["db_path"] or "")
    if not frows:
        raise AppError("There is no schema in the database yet. Ingest a schema (step 3) first.")
    fresh = [{k: m[k] for k in ("table_id", "table_name", "parent_table_ids", "load_order_sequence",
                                "dependency_depth")} for m in g["matrix"]]
    in_sync = fresh == saved
    tname = {r["table_id"]: r["table_name"] for r in frows}
    bases = {}
    for r in frows:
        b = bases.setdefault(r["base_id"], {"tables": set(), "fields": 0, "stale": 0, "last": ""})
        b["tables"].add(r["table_id"])
        b["fields"] += 1
        b["stale"] += 1 if r["stale"] else 0
        b["last"] = max(b["last"], r["updated_at"] or "")

    def source_for(base):
        a = next((x for x in reversed(audits)
                  if x["failing_component"] == "schema_ingest:" + base and x["timestamp"] == bases[base]["last"]), None)
        if a and a["root_cause_summary"]:
            return a["root_cause_summary"].replace("Source: ", "", 1)
        return "Not recorded (this schema was ingested before audit entries were added)"

    mode_name, mode_desc = MODE_TEXT[mode]
    self_tables = {s["table_id"] for s in g["self_links"]}
    second = [l for l in g["link_fields"] if l["second_pass"]]
    h = []
    h.append("<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
             "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
             "<title>Airtable Load Order Report</title><style>%s%s</style></head><body><main>" % (REPORT_CSS, nr.CSS))
    h.append("<h1>Airtable schema and load order report</h1>")
    h.append("<p class=\"meta\">Generated %s by the Airtable &rarr; Workfront Planning migration control plane "
             "(stage 1) from database file %s. Link handling: <strong>%s</strong>.</p>"
             % (esc(_ts(utc_now())), _code(db_name), esc(mode_name)))

    # 1. About
    h.append("<h2>1. About this report</h2>")
    h.append("<div class=\"box\"><p><strong>Where the data came from.</strong> Everything here comes from the "
             "<em>schema</em> (table, field and link definitions) of the Airtable bases listed in section 2, as "
             "captured in the database file named above. It does not contain any Airtable records, and none were "
             "stored to produce it. The load order is computed from the link fields in that schema.</p>"
             "<p><strong>For auditors:</strong> section 2 records the source and date of each schema, section 3 lists "
             "every table and field exactly as captured, and section 7 explains how the order is derived and how "
             "to re-check it. The computation is deterministic and uses no AI: the same schema always gives the "
             "same report content.</p>"
             "<p><strong>For whoever runs the next stage:</strong> section 4 is the order in which to load "
             "tables, section 5 lists the link fields that must wait for a second pass, and section 6 is the "
             "dependency graph. The next stage maps these fields to Workfront Planning fields and loads records "
             "in batches of 100.</p></div>")
    if not in_sync:
        h.append("<div class=\"box warn\"><strong>Note:</strong> the load order saved in the database "
                 "(<code>dependency_matrix</code>) differs from the order computed here for the current schema and "
                 "link handling. This report shows the freshly computed order. Click \"Recompute load order\" in "
                 "the app, with the same link handling, to save it.</div>")

    # 2. Provenance
    h.append("<h2>2. Schema source and date</h2><table>")
    h.append(_th(["Base", "Schema source", "Captured (UTC)", "Tables", "Fields", "Fields no longer in source"]))
    for base in sorted(bases):
        b = bases[base]
        h.append(_tr([_td(_code(base)), _td(esc(source_for(base))), _td(esc(_ts(b["last"]))),
                      _td(str(len(b["tables"])), "n"), _td(str(b["fields"]), "n"), _td(str(b["stale"]), "n")]))
    h.append("</table><p class=\"meta\">\"Captured\" is the moment the schema was pulled from Airtable or the file "
             "was provided to the app. If a base was ingested more than once, the latest ingest is shown above and "
             "every ingest appears in the history below. \"No longer in source\" fields were in an earlier ingest "
             "but absent from the latest one; they are kept for reference and excluded from the load order.</p>")
    if audits:
        h.append("<h3>Ingest history</h3><table>")
        h.append(_th(["Time (UTC)", "Base", "Source", "Event"]))
        for a in audits:
            h.append(_tr([_td(esc(_ts(a["timestamp"]))), _td(_code(a["failing_component"].split(":", 1)[1])),
                          _td(esc((a["root_cause_summary"] or "").replace("Source: ", "", 1))),
                          _td(esc(a["error_message"]))]))
        h.append("</table>")
    n_link = len(g["link_fields"])
    h.append("<h3>Summary</h3><ul>"
             "<li>%d base(s), %d table(s), %d field(s) captured (%d link fields).</li>"
             "<li>%d dependency cycle(s); %d self-link field(s); %d two-way link pair(s); %d unresolved link(s).</li>"
             "<li>%d of %d link fields must be set in a second pass (section 5).</li></ul>"
             % (len(bases), len(tname), len(frows), n_link, len(g["cycles"]), len(g["self_links"]),
                len(g["inverse_pairs"]), len(g["unresolved_links"]), len(second), n_link))

    # 3. Inventory
    h.append("<h2>3. Schema inventory: bases, tables and fields</h2>"
             "<p class=\"meta\">One row per field, as captured. Repeated base and table values are shown in grey so "
             "the grid can be filtered or copied into a spreadsheet. The Settings column summarizes the options that define "
             "each field (choices, formulas, precision, formats); the full options are stored in the database.</p><table>")
    h.append(_th(["Base", "Table ID", "Table", "Field ID", "Field", "Type", "Settings"]))
    prev_base = prev_table = None
    for r in frows:
        same_base, same_table = r["base_id"] == prev_base, r["table_id"] == prev_table
        typ = esc(r["data_type"])
        if r["linked_table_id"]:
            typ += " &rarr; %s (%s)" % (esc(tname.get(r["linked_table_id"], r["linked_table_id"])),
                                         _code(r["linked_table_id"]))
            if r["prefers_single_record_link"] == 1:
                typ += " &middot; single-record link"
            elif r["prefers_single_record_link"] == 0:
                typ += " &middot; multiple records"
            if r["inverse_link_field_id"]:
                typ += " &middot; inverse field " + _code(r["inverse_link_field_id"])
        if r["stale"]:
            typ += " <span class=\"tag warn\">no longer in source</span>"
        h.append(_tr([_td(_code(r["base_id"]), "rep" if same_base else ""),
                      _td(_code(r["table_id"]), "rep" if same_table else ""),
                      _td(esc(r["table_name"]), "rep" if same_table else ""),
                      _td(_code(r["field_id"])), _td(esc(r["field_name"])), _td(typ),
                      _td(esc(settings_summary(r)))]))
        prev_base, prev_table = r["base_id"], r["table_id"]
    h.append("</table>")

    # 3b. Tables and views
    with db() as conn2:
        tinfo, vmap = load_tables_and_views(conn2)
    fnames = {r["field_id"]: r["field_name"] for r in frows}
    h.append("<h3>3b. Tables and views</h3><p class=\"meta\">Table descriptions, primary fields and every view the "
             "schema reported. A view's visible fields are Airtable field IDs; use section 3 to look up their names. "
             "Filters, sorts, grouping and form layouts are not part of the schema response and are not captured.</p>"
             "<table>")
    h.append(_th(["Base", "Table", "Description", "Primary field", "View", "Type", "Visible fields"]))
    seen_t = set()
    for tid in [t for t in dict.fromkeys(r["table_id"] for r in frows)]:
        trow = next(r for r in frows if r["table_id"] == tid)
        info = tinfo.get(tid) or {}
        prim = info.get("primary_field_id")
        prim_txt = esc(fnames.get(prim, prim)) if prim else "Not recorded"
        vs = [v for v in vmap.get(tid, []) if not v["stale"]]
        if not vs:
            h.append(_tr([_td(_code(trow["base_id"])), _td(esc(trow["table_name"])),
                          _td(esc(info.get("table_description") or "")), _td(prim_txt),
                          _td("No views recorded"), _td(""), _td("")]))
            continue
        for k, v in enumerate(vs):
            ids = view_field_ids(v)
            vis = "Not reported" if ids is None else ("%d: %s" % (len(ids), ", ".join(esc(fnames.get(i, i)) for i in ids)) if ids else "None")
            h.append(_tr([_td(_code(trow["base_id"]), "rep" if k else ""), _td(esc(trow["table_name"]), "rep" if k else ""),
                          _td(esc(info.get("table_description") or ""), "rep" if k else ""),
                          _td(prim_txt, "rep" if k else ""),
                          _td(esc(v["view_name"]) + " " + _code(v["view_id"])), _td(esc(v["view_type"])), _td(vis)]))

    # 4. Load order
    # 3c. Attachments (sizes and types seen while profiling)
    with db() as conn3:
        astats = load_attachment_stats(conn3)
    h.append("<h3>3c. Attachments: how many, how large, what types</h3><p class=\"meta\">Counted from the attachment "
             "details Airtable returns with each record while profiling (step 5). No files are downloaded and no "
             "filenames or links are stored. 1 MB = 1,048,576 bytes. Run profiling to fill this in.</p>")
    if not astats:
        h.append("<p class=\"meta\">No attachment statistics yet (profiling has not found attachments, or has not run).</p>")
    else:
        tot, by_type, by_table = summarize_attachment_stats(astats)
        h.append("<p><strong>%s files, %s</strong> in total; largest single file %s%s.</p>" % (
            "{:,}".format(tot["files"]), human_bytes(tot["bytes"]), human_bytes(tot["max_bytes"]),
            "; %d with no size reported" % tot["unknown_size"] if tot["unknown_size"] else ""))
        lab = ["under 1 MB", "1-10 MB", "10-100 MB", "100 MB-1 GB", "1 GB or more"]
        h.append("<table>" + _th(["Size band", "Files"]) + "".join(
            _tr([_td(l), _td("{:,}".format(n))]) for l, n in zip(lab, tot["buckets"])) + "</table>")
        h.append("<h4>By file type</h4><table>" + _th(["Extension", "Files", "Total size", "Largest"]) + "".join(
            _tr([_td(esc(k)), _td("{:,}".format(v["files"])), _td(human_bytes(v["bytes"])), _td(human_bytes(v["max_bytes"]))])
            for k, v in sorted(by_type.items(), key=lambda kv: -kv[1]["bytes"])) + "</table>")
        h.append("<h4>By table</h4><table>" + _th(["Base", "Table", "Files", "Total size", "Largest"]) + "".join(
            _tr([_td(_code(k[0])), _td(esc(k[2])), _td("{:,}".format(v["files"])), _td(human_bytes(v["bytes"])),
                 _td(human_bytes(v["max_bytes"]))]) for k, v in sorted(by_table.items(), key=lambda kv: (kv[0][0], kv[0][2].lower()))) + "</table>")

    h.append("<h2>4. Load order</h2><div class=\"box\"><p><strong>How to read this.</strong> Load tables in "
             "ascending <em>Load #</em>. A table's parents always have a lower number. Tables with the same "
             "<em>Depth</em> do not depend on each other. Tables flagged <em>In a cycle</em> depend on each other: "
             "load their records first, then set their link fields in a second pass. Tables flagged <em>Self-link</em> "
             "link to themselves: set those links after the table's records exist.</p>"
             "<p><strong>Link handling: %s.</strong> %s</p></div><table>" % (esc(mode_name), esc(mode_desc)))
    h.append(_th(["Load #", "Base", "Table ID", "Table", "Depth", "Parent tables (must load first)", "Flags"]))
    for m in g["matrix"]:
        flags = [f for f, on in (("In a cycle", m["in_cycle"]), ("Self-link", m["table_id"] in self_tables)) if on]
        parents = "<br>".join("%s (%s)" % (esc(tname.get(p, p)), _code(p)) for p in m["parent_table_ids"]) or "none"
        h.append(_tr([_td(str(m["load_order_sequence"]), "n"), _td(_code(m["base_id"])), _td(_code(m["table_id"])),
                      _td("<strong>%s</strong>" % esc(m["table_name"])), _td(str(m["dependency_depth"]), "n"),
                      _td(parents), _td(esc(", ".join(flags)))]))
    h.append("</table>")
    for c in g["cycles"]:
        h.append("<div class=\"box err\"><strong>Cycle:</strong> %s<ul>%s</ul>Load these tables' records first, "
                 "then set the links in a second pass.</div>"
                 % (esc(" ↔ ".join(c["tables"])),
                    "".join("<li>%s links to %s via %s</li>" % (esc(e["child"]), esc(e["parent"]), esc(", ".join(e["fields"])))
                            for e in c["edges"])))
    if g["inverse_pairs"]:
        h.append("<h3>Two-way link pairs</h3><ul>%s</ul>" % "".join(
            "<li>%s.%s ⇄ %s.%s: %s</li>" % (
                esc(p["table_a"]), esc(p["field_a"]), esc(p["table_b"]), esc(p["field_b"]),
                esc("%s is the child of %s (single-record link)" % (p["child_table"], p["parent_table"])
                    if p["child_table"] else "direction unknown (many-to-many, or the hint was not reported): the two tables load together as a cycle"))
            for p in g["inverse_pairs"]))
        if mode == "literal":
            h.append("<p class=\"meta\">In Literal mode each pair counts as a two-table cycle. Regenerate with "
                     "\"Resolve two-way link pairs\" to order them using the single-link hint.</p>")
    dr = g.get("directions") or {}
    if dr.get("available") and dr.get("undecided"):
        h.append("<div class=\"box warn\"><strong>This load order is provisional:</strong> %d of %d link relationship(s) have no confirmed direction, so their links are "
                 "still counted both ways. Confirm each in Stage 1, step 4 (Link directions); the schema build stays blocked until then.</div>" % (dr["undecided"], dr["pairs"]))
    if dr.get("automatic_chosen"):
        h.append("<div class=\"box warn\"><strong>Automatic pairs the tool had to order:</strong> nothing else settles these, so the table that sorts first was "
                 "loaded first. A person should confirm each.<ul>%s</ul></div>" % "".join("<li>%s</li>" % nr.html(x["table"]) for x in dr["automatic_chosen"]))
    if dr.get("automatic_loops"):
        h.append("<div class=\"box warn\"><strong>Automatic pairs that form a loop:</strong> a person must choose a direction on one of them.<ul>%s</ul></div>" % "".join(
            "<li>%s</li>" % nr.html(" / ".join(x["fields"])) for x in dr["automatic_loops"]))
    if g.get("out_of_scope_links"):
        h.append("<div class=\"box warn\"><strong>Links to out-of-scope tables:</strong> these fields link to tables marked out of scope, so the link has "
                 "nowhere to point. A person decides: bring the table in, or drop the field.<ul>%s</ul></div>" % "".join(
                     "<li>%s</li>" % nr.html("%s in %s links to %s" % (nr.ref(o["field_name"], o.get("field_id")), nr.ref(o["table_name"], o.get("table_id")), nr.ref(o["linked_table_name"], o.get("linked_table_id")))) for o in g["out_of_scope_links"]))
    if g["unresolved_links"]:
        h.append("<div class=\"box warn\"><strong>Unresolved links:</strong> these fields link to tables that are not "
                 "in the database (ingest the other base, then recompute).<ul>%s</ul></div>" % "".join(
                     "<li>%s &rarr; %s</li>" % (nr.html("%s in %s" % (nr.ref(u["field_name"], u.get("field_id")), nr.ref(u["table_name"], u.get("table_id")))), _code(u["linked_table_id"]))
                     for u in g["unresolved_links"]))

    # 5. Link fields
    h.append("<h2>5. Link fields and second-pass loading</h2><p class=\"meta\">Every link field and how it is "
             "treated. Highlighted rows must be set in a second pass, after the records of both tables exist.</p><table>")
    h.append(_th(["Table", "Field ID", "Field", "Links to", "Treatment", "Second pass?", "What to do"]))
    for l in g["link_fields"]:
        h.append(_tr([_td(esc(l["table_name"])), _td(_code(l["field_id"])), _td(esc(l["field_name"])),
                      _td("%s (%s)" % (esc(l["linked_table_name"]), _code(l["linked_table_id"]))),
                      _td(esc(l["treatment"])), _td("<strong>Yes</strong>" if l["second_pass"] else "No"),
                      _td(esc(l["explanation"]))], "second" if l["second_pass"] else ""))
    if not g["link_fields"]:
        h.append(_tr(["<td colspan=\"7\">This schema has no link fields.</td>"]))
    h.append("</table>")

    # 6. Graph
    h.append("<h2>6. Dependency graph</h2><p class=\"meta\">Parents are on the left and children on the right; arrows "
             "point from parent to child. Numbers are the load order. A red outline means the table is in a cycle; "
             "↻ marks a self-link. The same information is in the table in section 4.</p>")
    h.append("<div class=\"graph\">%s</div>" % svg_graph(g["matrix"], g["edges"], self_tables))

    # 7. Method
    h.append("<h2>7. How the order is derived, and how to verify it</h2><h3>Method</h3><ol>"
             "<li>Each link field in the captured schema says which table it points to. A table that links to "
             "another table is the child; the linked table is its parent. Self-links are ignored.</li>"
             "<li>Tables that depend on each other in a loop are found with Tarjan's strongly-connected-components "
             "algorithm and treated as a single step.</li>"
             "<li>Steps are ordered parent-first (a topological order). Ties are broken by table name, then table "
             "ID, so the result is always the same for the same schema. Depth is the longest chain of parents above "
             "a table.</li>"
             "<li>Nothing here is estimated or generated by a language model, and no Airtable record data is read "
             "to produce this report.</li></ol><h3>Suggested checks for auditors</h3><ol>"
             "<li>Compare the capture date in section 2 with the date the Airtable base was last changed. If the "
             "base changed after that date, re-ingest and regenerate.</li>"
             "<li>Spot-check table and field counts against the Airtable base.</li>"
             "<li>Pick a few tables in section 4 and confirm in Airtable that every table they link to has a lower "
             "Load #, except those flagged as cycles or self-links.</li>"
             "<li>Regenerate the report from the same database: the load order, flags and tables must be identical "
             "(only the generated time changes).</li></ol><h3>Review sign-off</h3>"
             "<table class=\"sign\"><tr><th>Prepared by</th><th>Date</th><th>Reviewed by</th><th>Date</th>"
             "<th>Notes</th></tr><tr><td></td><td></td><td></td><td></td><td></td></tr></table>")
    h.append("</main></body></html>")
    return "".join(h)


def to_mhtml(html_text, title):
    """Wrap one HTML document as an MHTML (MIME multipart/related) archive."""
    raw = html_text.encode("utf-8")
    body = quopri.encodestring(raw).replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    boundary = "----=_MigrationReport_" + hashlib.sha256(raw).hexdigest()[:24]
    head = ("From: <Saved by Airtable Migration Control Plane>\r\nSubject: %s\r\nDate: %s\r\nMIME-Version: 1.0\r\n"
            "Content-Type: multipart/related; type=\"text/html\"; boundary=\"%s\"\r\n\r\n"
            "--%s\r\nContent-Type: text/html; charset=\"utf-8\"\r\nContent-Transfer-Encoding: quoted-printable\r\n"
            "Content-Location: file:///load-order-report.html\r\n\r\n"
            % (title, formatdate(usegmt=True), boundary, boundary))
    return head.encode("ascii") + body + ("\r\n--%s--\r\n" % boundary).encode("ascii")


def _report_text(q):
    mode = (q.get("mode") or ["literal"])[0]
    return scrub(build_report(mode))


def _stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")


def api_report_html(q):
    headers = {}
    text = _report_text(q)
    if (q.get("download") or [""])[0]:
        headers["Content-Disposition"] = 'attachment; filename="load-order-report_%s.html"' % _stamp()
    return (text.encode("utf-8"), "text/html; charset=utf-8", headers)


def api_report_mhtml(q):
    text = _report_text(q)
    return (to_mhtml(text, "Airtable Load Order Report"), "application/x-mimearchive",
            {"Content-Disposition": 'attachment; filename="load-order-report_%s.mhtml"' % _stamp()})


# --------------------------------------------------------------------------
# CSV exports (metadata only): load order and profile, for checking against an answer key
# --------------------------------------------------------------------------
def _csv_bytes(header, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


def api_export_load_order(q):
    mode = (q.get("mode") or ["literal"])[0]
    base = (q.get("base_id") or [""])[0]
    with db() as conn:
        g = compute_graph(conn, mode)
    names = {m["table_id"]: m["table_name"] for m in g["matrix"]}
    rows, counter = [], {}
    for m in g["matrix"]:
        if base and m["base_id"] != base:
            continue
        counter[m["base_id"]] = counter.get(m["base_id"], 0) + 1
        rows.append([m["base_id"], m["table_name"], m["table_id"], counter[m["base_id"]], m["dependency_depth"],
                     "; ".join(sorted(names.get(p, p) for p in m["parent_table_ids"])),
                     "yes" if m["in_cycle"] else "no"])
    body = _csv_bytes(["base_id", "table", "table_id", "load_no", "depth", "parent_tables", "in_cycle"], rows)
    return (body, "text/csv; charset=utf-8",
            {"Content-Disposition": 'attachment; filename="load-order_%s_%s.csv"' % (mode, _stamp())})


def api_export_profile(q):
    data = api_profile_results(q)["rows"]
    rows = [[r["base_id"], r["table_name"], r["field_name"], r["data_type"], r["row_count"], r["null_count"],
             "" if r["cardinality"] is None else r["cardinality"], "yes" if r["cardinality_capped"] else "no",
             "" if r["max_length"] is None else r["max_length"], (r["length_hint"] or {}).get("kind", "")]
            for r in data if not r["stale"]]
    body = _csv_bytes(["base_id", "table", "field", "field_type", "row_count", "null_count", "cardinality",
                       "cardinality_capped", "max_length", "length_suggestion"], rows)
    def part(key, plural):   # the ID the user chose, or "Bases" / "Tables" for all
        v = (q.get(key) or [""])[0]
        return v if ID_SAFE_RE.match(v) else plural
    name = "%s_%s_Profile_%s.csv" % (part("base_id", "Bases"), part("table_id", "Tables"), _stamp())
    return (body, "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="%s"' % name})


ATT_SUMMARY_SQL = ("SELECT s.base_id, s.table_id, COALESCE(t.table_name, s.table_id) AS table_name, s.field_id, "
                   "COALESCE(f.field_name, s.field_id) AS field_name, s.file_extension, s.mime_type, s.file_count, "
                   "s.total_bytes, s.min_bytes, s.max_bytes, s.unknown_size_count, s.size_lt_1mb, s.size_1_10mb, "
                   "s.size_10_100mb, s.size_100mb_1gb, s.size_ge_1gb FROM airtable_attachment_stats s "
                   "LEFT JOIN airtable_tables t ON t.table_id = s.table_id "
                   "LEFT JOIN airtable_fields f ON f.field_id = s.field_id WHERE 1=1")


def load_attachment_stats(conn, base="", table=""):
    sql, args = ATT_SUMMARY_SQL, []
    if base:
        sql += " AND s.base_id=?"
        args.append(base)
    if table:
        sql += " AND s.table_id=?"
        args.append(table)
    sql += (" ORDER BY s.base_id, lower(COALESCE(t.table_name, s.table_id)), s.table_id, "
            "lower(COALESCE(f.field_name, s.field_id)), s.field_id, s.total_bytes DESC, s.file_extension")
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def summarize_attachment_stats(rows):
    def blank():
        return {"files": 0, "bytes": 0, "max_bytes": 0, "unknown_size": 0, "buckets": [0] * 5}
    tot, by_type, by_table = blank(), {}, {}
    keys = ("size_lt_1mb", "size_1_10mb", "size_10_100mb", "size_100mb_1gb", "size_ge_1gb")
    for r in rows:
        for agg in (tot, by_type.setdefault(r["file_extension"], blank()),
                    by_table.setdefault((r["base_id"], r["table_id"], r["table_name"]), blank())):
            agg["files"] += r["file_count"]
            agg["bytes"] += r["total_bytes"]
            agg["max_bytes"] = max(agg["max_bytes"], r["max_bytes"] or 0)
            agg["unknown_size"] += r["unknown_size_count"]
            for i, k in enumerate(keys):
                agg["buckets"][i] += r[k]
    return tot, by_type, by_table


def api_attachment_stats(q):
    """Counts, bytes and file types of the attachments seen while profiling. No filenames, no links."""
    base = (q.get("base_id") or [""])[0]
    table = (q.get("table_id") or [""])[0]
    with db() as conn:
        rows = load_attachment_stats(conn, base, table)
    tot, by_type, by_table = summarize_attachment_stats(rows)
    return {"total": tot, "rows": rows,
            "by_type": [dict(extension=k, **v) for k, v in sorted(by_type.items(), key=lambda kv: -kv[1]["bytes"])],
            "by_table": [dict(base_id=k[0], table_id=k[1], table_name=k[2], **v)
                         for k, v in sorted(by_table.items(), key=lambda kv: (kv[0][0], kv[0][2].lower()))]}


def api_export_attachment_stats(q):
    base = (q.get("base_id") or [""])[0]
    table = (q.get("table_id") or [""])[0]
    with db() as conn:
        rows = load_attachment_stats(conn, base, table)
    cols = ["base_id", "table_id", "table_name", "field_id", "field_name", "file_extension", "mime_type", "file_count",
            "total_bytes", "min_bytes", "max_bytes", "unknown_size_count", "size_lt_1mb", "size_1_10mb",
            "size_10_100mb", "size_100mb_1gb", "size_ge_1gb"]
    body = _csv_bytes(cols, [["" if r[c] is None else r[c] for c in cols] for r in rows])
    return (body, "text/csv; charset=utf-8",
            {"Content-Disposition": 'attachment; filename="attachment_stats_%s.csv"' % _stamp()})


def api_export_views(q):
    base = (q.get("base_id") or [""])[0]
    with db() as conn:
        tinfo, vmap = load_tables_and_views(conn)
        trows = conn.execute("SELECT table_id, base_id, table_name FROM airtable_tables" +
                             (" WHERE base_id=?" if base else "") + " ORDER BY base_id, lower(table_name), table_id",
                             (base,) if base else ()).fetchall()
    out = []
    for t in trows:
        for v in vmap.get(t["table_id"], []):
            if v["stale"]:
                continue
            out.append([t["base_id"], t["table_id"], t["table_name"], v["view_id"], v["view_name"], v["view_type"],
                        v["view_position"], v["visible_field_ids"] or ""])
    body = _csv_bytes(["base_id", "table_id", "table_name", "view_id", "view_name", "view_type", "view_position",
                       "visible_field_ids"], out)
    return (body, "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="views_%s.csv"' % _stamp()})


def api_export_tables(q):
    base = (q.get("base_id") or [""])[0]
    with db() as conn:
        trows = conn.execute("SELECT * FROM airtable_tables" + (" WHERE base_id=?" if base else "") +
                             " ORDER BY base_id, lower(table_name), table_id", (base,) if base else ()).fetchall()
        scope = {r["table_id"]: r for r in conn.execute("SELECT table_id, decision, decided_by, decided_at, reason FROM table_scope")}

    def disc(t):
        sc = scope.get(t["table_id"])
        if sc and sc["decision"] == "out":
            return ["discarded", sc["reason"] or "", sc["decided_by"] or "", sc["decided_at"] or ""]
        return ["kept", "", "", ""]
    body = _csv_bytes(["base_id", "table_id", "table_name", "table_description", "primary_field_id", "status", "discard_note",
                       "discarded_by", "discarded_at"],
                      [[t["base_id"], t["table_id"], t["table_name"], t["table_description"] or "",
                        t["primary_field_id"] or ""] + disc(t) for t in trows])
    return (body, "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="tables_%s.csv"' % _stamp()})


FIELD_CSV_COLUMNS = ["base_id", "table_id", "table_name", "field_id", "field_name", "data_type", "linked_table_id",
                     "inverse_link_field_id", "prefers_single_record_link"] + OPTION_COLUMNS


def api_export_field_options(q):
    base = (q.get("base_id") or [""])[0]
    sql = ("SELECT f.*, %s AS stale FROM airtable_fields f" % STALE_SQL) + (" WHERE f.base_id=?" if base else "")
    sql += " ORDER BY f.base_id, lower(f.table_name), f.table_id, lower(f.field_name), f.field_id"
    with db() as conn:
        rows = [r for r in conn.execute(sql, (base,) if base else ()) if not r["stale"]]
    body = _csv_bytes(FIELD_CSV_COLUMNS, [[r[c] for c in FIELD_CSV_COLUMNS] for r in rows])
    return (body, "text/csv; charset=utf-8",
            {"Content-Disposition": 'attachment; filename="field-options_%s.csv"' % _stamp()})


# --------------------------------------------------------------------------
# Stage 2: form recorder. A form is recorded by hand (Airtable's API does not return form layout or logic) as one
# JSON spec per saved version. The spec is the audit record; form_items, form_logic and form_links are rebuilt from it
# on every save so fields, logic and links can be queried. Text is Markdown (bold, italic, links, lists), parsed here
# once so the editor preview, the stored spec, the link list and the reports all agree.
# --------------------------------------------------------------------------
SPEC_FORMAT = "form-spec/1"
ITEM_TYPES = ("section", "field", "hidden_field", "heading", "help_text", "text_block")
LOGIC_OPERATORS = {"equals": "is exactly", "notEquals": "is not", "contains": "contains",
                   "doesNotContain": "does not contain", "isEmpty": "is empty", "isNotEmpty": "is not empty"}
NO_VALUE_OPERATORS = ("isEmpty", "isNotEmpty")
LINK_OK = re.compile(r"^(https?://|mailto:|tel:)[^\s<>\"']+$", re.I)
FORM_KEY_OK = re.compile(r"^[A-Za-z0-9_.\- ]{1,100}$")
ITEM_ID_OK = re.compile(r"^[A-Za-z0-9_\-]{1,40}$")
MAX_TEXT = 20000
MAX_ITEMS = 5000
BULLET = re.compile(r"^\s*[-*+]\s+(.*)$")
ORDERED = re.compile(r"^\s*\d+[.)]\s+(.*)$")


def _merge_runs(runs):
    out = []
    for r in runs:
        if not r["t"]:
            continue
        if out and out[-1]["b"] == r["b"] and out[-1]["i"] == r["i"] and out[-1]["href"] == r["href"]:
            out[-1]["t"] += r["t"]
        else:
            out.append(dict(r))
    return out


def _find_closing_paren(s, start):
    """Index of the ')' that closes a link address starting at s[start], allowing balanced () inside it
    (Wikipedia links such as .../Foo_(bar) need that). -1 if none."""
    depth = 0
    for k in range(start, len(s)):
        c = s[k]
        if c.isspace():
            return -1
        if c == "(":
            depth += 1
        elif c == ")":
            if depth == 0:
                return k
            depth -= 1
    return -1


def parse_inline(s, bold=False, italic=False, href=None, warnings=None):
    """Markdown subset -> runs [{"t","b","i","href"}]. Supports **bold**, *italic*, [text](address), backslash escapes."""
    runs, buf, i, n = [], [], 0, len(s)

    def flush():
        if buf:
            runs.append({"t": "".join(buf), "b": bold, "i": italic, "href": href})
            del buf[:]
    while i < n:
        c = s[i]
        if c == "\\" and i + 1 < n and s[i + 1] in "\\*[]()_":
            buf.append(s[i + 1])
            i += 2
            continue
        if c == "*" and s.startswith("**", i):
            j = s.find("**", i + 2)
            if j > i + 2:
                flush()
                runs.extend(parse_inline(s[i + 2:j], True, italic, href, warnings))
                i = j + 2
                continue
        elif c == "*":
            j = i + 1
            while j < n and not (s[j] == "*" and s[j - 1] != "\\" and not s.startswith("**", j) and s[j - 1] != "*"):
                j += 1
            if j < n and j > i + 1:
                flush()
                runs.extend(parse_inline(s[i + 1:j], bold, True, href, warnings))
                i = j + 1
                continue
        elif c == "[" and href is None:
            depth, j = 0, i
            while j < n:
                if s[j] == "\\":
                    j += 2
                    continue
                if s[j] == "[":
                    depth += 1
                elif s[j] == "]":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            if j < n and s.startswith("](", j):
                close = _find_closing_paren(s, j + 2)
                if close > 0:
                    url = s[j + 2:close].strip()
                    inner = s[i + 1:j]
                    flush()
                    if LINK_OK.match(url):
                        runs.extend(parse_inline(inner, bold, italic, url, warnings))
                    else:
                        if warnings is not None:
                            warnings.append("unsupported link address: %s" % _short(url, 60))
                        runs.extend(parse_inline(inner, bold, italic, None, None))
                    i = close + 1
                    continue
        buf.append(c)
        i += 1
    flush()
    return _merge_runs(runs)


def parse_rich(md, warnings=None):
    """Markdown text -> blocks [{"type": "p", "runs"} | {"type": "ul"|"ol", "items": [runs, ...]}]."""
    md = (md or "").replace("\r\n", "\n").replace("\r", "\n")
    blocks, para = [], []

    def end_para():
        if para:
            blocks.append({"type": "p", "runs": parse_inline("\n".join(para), warnings=warnings)})
            del para[:]
    for line in md.split("\n"):
        if not line.strip():
            end_para()
            continue
        m_b, m_o = BULLET.match(line), ORDERED.match(line)
        if m_b or m_o:
            end_para()
            kind = "ul" if m_b else "ol"
            runs = parse_inline((m_b or m_o).group(1), warnings=warnings)
            if blocks and blocks[-1]["type"] == kind:
                blocks[-1]["items"].append(runs)
            else:
                blocks.append({"type": kind, "items": [runs]})
        else:
            para.append(line.rstrip())
    end_para()
    return blocks


def blocks_links(blocks):
    """[(visible text, address)] in order. Neighbouring runs with one address (for example bold inside a link) are one link."""
    links = []

    def scan(runs):
        cur = None
        for r in runs:
            if r["href"]:
                if cur and cur[1] == r["href"]:
                    cur[0] += r["t"]
                else:
                    cur = [r["t"], r["href"]]
                    links.append(cur)
            else:
                cur = None
    for b in blocks:
        if b["type"] == "p":
            scan(b["runs"])
        else:
            for it in b["items"]:
                scan(it)
    return [(t, u) for t, u in links]


def runs_html(runs):
    out = []
    for r in runs:
        text = esc(r["t"]).replace("\n", "<br>")
        if r["b"]:
            text = "<strong>%s</strong>" % text
        if r["i"]:
            text = "<em>%s</em>" % text
        if r["href"]:
            text = '<a href="%s" rel="noopener noreferrer">%s</a>' % (esc(r["href"]), text)
        out.append(text)
    return "".join(out)


def _runs_with_urls(runs):
    """Report HTML for runs: a link shows its visible text and, beside it, the real address."""
    parts, i = [], 0
    while i < len(runs):
        r = runs[i]
        if r["href"]:
            j = i
            while j + 1 < len(runs) and runs[j + 1]["href"] == r["href"]:
                j += 1
            parts.append(runs_html(runs[i:j + 1]) + ' <span class="url">(%s)</span>' % esc(r["href"]))
            i = j + 1
        else:
            parts.append(runs_html([r]))
            i += 1
    return "".join(parts)


def blocks_html(blocks):
    out = []
    for b in blocks:
        if b["type"] == "p":
            out.append("<p>%s</p>" % _runs_with_urls(b["runs"]))
        else:
            out.append("<%s>%s</%s>" % (b["type"], "".join("<li>%s</li>" % _runs_with_urls(it) for it in b["items"]), b["type"]))
    return "".join(out)


def api_forms_preview(body):
    texts = body.get("texts")
    if not isinstance(texts, list) or len(texts) > 50:
        raise AppError("Send 'texts' as a list of up to 50 strings.")
    out = []
    for t in texts:
        w = []
        blocks = parse_rich(str(t)[:MAX_TEXT], w)
        out.append({"blocks": blocks, "warnings": list(dict.fromkeys(w)), "links": [{"text": a, "url": b} for a, b in blocks_links(blocks)]})
    return {"previews": out}


# ---------- validation and normalisation of a submitted spec ----------
def _logic_clean(raw, kind):
    raw = raw if isinstance(raw, dict) else {}
    on = bool(raw.get("enabled"))
    out = {"enabled": on, "junction": "OR" if raw.get("junction") == "OR" else "AND", "conditions": []}
    if kind == "skip":
        out["skip_to"] = ""
    if not on:
        return out
    for c in raw.get("conditions") or []:
        c = c if isinstance(c, dict) else {}
        op = c.get("operator")
        out["conditions"].append({"field_id": str(c.get("field_id") or ""), "operator": op if op in LOGIC_OPERATORS else "",
                                  "value": "" if op in NO_VALUE_OPERATORS else str(c.get("value") or "")[:2000]})
    if kind == "skip":
        out["skip_to"] = str(raw.get("skip_to") or "")
    return out


def normalize_form(conn, body):
    """Validate a submitted form. Returns (meta, spec, flat items). Raises AppError listing the problems (up to 12)."""
    problems = []

    def bad(msg):
        if len(problems) < 12:
            problems.append(msg)
    form = body.get("form") if isinstance(body.get("form"), dict) else {}
    form_id = str(form.get("form_id") or "").strip()
    form_name = str(form.get("form_name") or "").strip()
    if not FORM_KEY_OK.match(form_id):
        bad("The form key must be 1 to 100 letters, digits, spaces, dots, dashes or underscores.")
    if not form_name or len(form_name) > 200:
        bad("Give the form a name (up to 200 characters).")
    view_id = str(form.get("view_id") or "").strip()
    base_id = str(form.get("base_id") or "").strip()
    table_id = str(form.get("table_id") or "").strip()
    if view_id:
        v = conn.execute("SELECT base_id, table_id FROM airtable_views WHERE view_id=?", (view_id,)).fetchone()
        if not v:
            bad("The Airtable view %s is not in the database. Ingest that base's schema first, or clear the view." % view_id)
        else:
            base_id, table_id = v["base_id"], v["table_id"]
    if not base_id:
        bad("Choose the base this form belongs to.")
    fields = {}
    if base_id:
        for r in conn.execute("SELECT field_id, table_id, table_name, field_name FROM airtable_fields WHERE base_id=?", (base_id,)):
            fields[r["field_id"]] = r
        if not fields:
            bad("Base %s has no fields in the database. Ingest its schema in Stage 1 first." % base_id)
        elif table_id and not any(f["table_id"] == table_id for f in fields.values()):
            bad("Table %s is not in base %s." % (table_id, base_id))
    prior = conn.execute("SELECT base_id FROM form_specs WHERE form_id=? ORDER BY version_no DESC LIMIT 1", (form_id,)).fetchone()
    if prior and prior["base_id"] and base_id and prior["base_id"] != base_id:
        bad("The form key %s is already used by a form in base %s. Choose another key." % (form_id, prior["base_id"]))

    def text(raw, limit, label, where):
        s = "" if raw is None else str(raw)
        if len(s) > limit:
            bad("%s: %s is too long (limit %d characters)." % (where, label, limit))
        return s[:limit]

    def rich(raw, label, where):
        md = text(raw, MAX_TEXT, label, where)
        w = []
        blocks = parse_rich(md, w)
        for m in dict.fromkeys(w):
            bad("%s: %s has an %s. Links must start with http://, https://, mailto: or tel:." % (where, label, m))
        return md, blocks

    flat, seen_ids, placed = [], set(), {}

    def walk(raw_items, parent_id, parent_path):
        out = []
        for idx, it in enumerate(raw_items if isinstance(raw_items, list) else []):
            if len(flat) >= MAX_ITEMS:
                bad("A form can have at most %d items." % MAX_ITEMS)
                return out
            it = it if isinstance(it, dict) else {}
            path = (parent_path + "." if parent_path else "") + str(idx + 1)
            where = "Item %s" % path
            typ = it.get("type")
            iid = str(it.get("id") or "")
            if typ not in ITEM_TYPES:
                bad("%s has an unknown type." % where)
                continue
            if not ITEM_ID_OK.match(iid) or iid in seen_ids:
                bad("%s has a missing or repeated id (reload the page and try again)." % where)
                continue
            seen_ids.add(iid)
            n = {"id": iid, "type": typ}
            rec = {"item": n, "path": path, "parent": parent_id, "order": len(flat)}
            flat.append(rec)
            if typ == "section":
                n["title"] = text(it.get("title"), 300, "the title", where).strip()
                if not n["title"]:
                    bad("%s is a section with no title." % where)
                n["description_md"], n["description_blocks"] = rich(it.get("description_md"), "the description", where)
                n["display_logic"] = _logic_clean(it.get("display_logic"), "display")
                n["skip_logic"] = _logic_clean(it.get("skip_logic"), "skip")
                n["items"] = walk(it.get("items"), iid, path)
            elif typ in ("field", "hidden_field"):
                fid = str(it.get("field_id") or "")
                n["field_id"] = fid
                f = fields.get(fid)
                if not f:
                    bad("%s uses a field that is not in base %s (%s)." % (where, base_id, fid or "none chosen"))
                elif table_id and f["table_id"] != table_id:
                    bad("%s: field %s is in table %s, but this form's table is %s." % (where, nr.ref(f["field_name"], fid), nr.ref(f["table_name"], f["table_id"]),
                                                                                       nr.ref(next((x["table_name"] for x in fields.values() if x["table_id"] == table_id), table_id), table_id)))
                if fid in placed:
                    bad("%s: field %s already appears at item %s. A field can be placed once." % (where, nr.ref(f["field_name"], fid) if f else nr.ref(fid), placed[fid]))
                elif fid:
                    placed[fid] = path
                if typ == "field":
                    n["label"] = text(it.get("label"), 300, "the label", where).strip()
                    n["required"] = bool(it.get("required"))
                    n["help_md"], n["help_blocks"] = rich(it.get("help_md"), "the help text", where)
                    n["display_logic"] = _logic_clean(it.get("display_logic"), "display")
                else:
                    n["preset_value"] = text(it.get("preset_value"), 2000, "the preset value", where)
                    n["preset_source"] = text(it.get("preset_source"), 300, "the value source", where).strip()
                    n["note"] = text(it.get("note"), 2000, "the note", where)
            elif typ == "heading":
                n["text"] = text(it.get("text"), 300, "the heading", where).strip()
                if not n["text"]:
                    bad("%s is a heading with no text." % where)
                n["display_logic"] = _logic_clean(it.get("display_logic"), "display")
            else:
                n["content_md"], n["content_blocks"] = rich(it.get("content_md"), "the text", where)
                if not n["content_md"].strip():
                    bad("%s is %s with no text." % (where, "help text" if typ == "help_text" else "a text block"))
                n["display_logic"] = _logic_clean(it.get("display_logic"), "display")
            out.append(n)
        return out
    items = walk(body.get("items"), None, "")
    d_md, d_blocks = rich(form.get("description_md"), "the form description", "Form")
    # logic: controlling fields must be fields or hidden fields placed EARLIER in the form
    order_of = {r["item"]["id"]: r["order"] for r in flat}
    field_item_order = {r["item"]["field_id"]: r["order"] for r in flat if r["item"]["type"] in ("field", "hidden_field")}

    def last_order(n):
        o = order_of[n["id"]]
        for c in n.get("items", []):
            o = max(o, last_order(c))
        return o
    section_end = {r["item"]["id"]: last_order(r["item"]) for r in flat if r["item"]["type"] == "section"}
    for r in flat:
        n = r["item"]
        for kind, key in (("display", "display_logic"), ("skip", "skip_logic")):
            lg = n.get(key)
            if not lg or not lg["enabled"]:
                continue
            where = "%s on item %s" % ("Display logic" if kind == "display" else "Skip logic", r["path"])
            if not lg["conditions"]:
                bad("%s has no conditions. Add one or switch it off." % where)
            for c in lg["conditions"]:
                if not c["operator"]:
                    bad("%s has a condition with no operator." % where)
                fo = field_item_order.get(c["field_id"])
                if fo is None:
                    bad("%s: a condition uses a field that is not placed on this form (visible or hidden)." % where)
                elif fo >= r["order"]:
                    nm = fields[c["field_id"]]["field_name"] if c["field_id"] in fields else c["field_id"]
                    bad("%s: field %s does not appear before it. Logic can only use earlier fields." % (where, nm))
            if kind == "skip":
                st = lg.get("skip_to") or ""
                if st and st != "END" and (st not in section_end or order_of[st] <= section_end[n["id"]]):
                    bad("%s: 'skip to' must be a later section or the end of the form." % where)
    if problems:
        raise AppError(" ".join(problems), extra={"problems": problems})
    meta = {"form_id": form_id, "form_name": form_name, "base_id": base_id, "table_id": table_id or None, "view_id": view_id or None}
    spec = {"format": SPEC_FORMAT, "form": dict(meta, description_md=d_md, description_blocks=d_blocks), "items": items}
    return meta, spec, flat


def _canon_spec(spec):
    return json.dumps(spec, sort_keys=True, separators=(",", ":"))


def api_forms_save(body):
    note = str(body.get("note") or "").strip()[:500]
    with db() as conn:
        meta, spec, flat = normalize_form(conn, body)
        last = conn.execute("SELECT spec_id, version_no, spec_json FROM form_specs WHERE form_id=? ORDER BY version_no DESC LIMIT 1",
                            (meta["form_id"],)).fetchone()
        if last and _canon_spec(json.loads(last["spec_json"])) == _canon_spec(spec):
            return {"unchanged": True, "version_no": last["version_no"], "form_id": meta["form_id"]}
        ver = (last["version_no"] if last else 0) + 1
        with conn:
            cur = conn.execute("""INSERT INTO form_specs(form_id, version_no, form_name, base_id, table_id, view_id, version_note, spec_json, created_at)
                                  VALUES (?,?,?,?,?,?,?,?,?)""",
                               (meta["form_id"], ver, meta["form_name"], meta["base_id"], meta["table_id"], meta["view_id"], note,
                                json.dumps(spec), utc_now()[:19]))
            sid = cur.lastrowid
            for r in flat:
                n = r["item"]
                title = n.get("title") or n.get("text") or n.get("label") or None
                content = n.get("description_md") or n.get("help_md") or n.get("content_md") or None
                conn.execute("""INSERT INTO form_items(spec_id, item_id, parent_item_id, item_order, path, item_type, title, content_md,
                                airtable_field_id, is_required, preset_value, preset_source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                             (sid, n["id"], r["parent"], r["order"], r["path"], n["type"], title, content, n.get("field_id"),
                              1 if n.get("required") else 0, n.get("preset_value"), n.get("preset_source")))
                for kind, key in (("display", "display_logic"), ("skip", "skip_logic")):
                    lg = n.get(key)
                    if lg and lg["enabled"]:
                        for k, c in enumerate(lg["conditions"]):
                            conn.execute("""INSERT INTO form_logic(spec_id, owner_item_id, logic_kind, junction, cond_order, controlling_field_id,
                                            operator, value, skip_to_item_id) VALUES (?,?,?,?,?,?,?,?,?)""",
                                         (sid, n["id"], kind, lg["junction"], k, c["field_id"], c["operator"], c["value"],
                                          (lg.get("skip_to") or None) if kind == "skip" else None))
                for role, key in (("description", "description_blocks"), ("help", "help_blocks"), ("content", "content_blocks")):
                    for k, (t, u) in enumerate(blocks_links(n.get(key) or [])):
                        conn.execute("INSERT INTO form_links(spec_id, item_id, text_role, ordinal, link_text, url) VALUES (?,?,?,?,?,?)",
                                     (sid, n["id"], role, k, t, u))
            for k, (t, u) in enumerate(blocks_links(spec["form"]["description_blocks"])):
                conn.execute("INSERT INTO form_links(spec_id, item_id, text_role, ordinal, link_text, url) VALUES (?,'form','description',?,?,?)",
                             (sid, k, t, u))
    return {"unchanged": False, "version_no": ver, "form_id": meta["form_id"], "items": len(flat)}


def api_forms_list(_q=None):
    with db() as conn:
        rows = conn.execute("""SELECT s.form_id, s.form_name, s.base_id, s.table_id, s.view_id, s.version_no AS latest_version,
                                      s.created_at, (SELECT COUNT(*) FROM form_specs x WHERE x.form_id = s.form_id) AS versions
                               FROM form_specs s WHERE s.version_no = (SELECT MAX(version_no) FROM form_specs WHERE form_id = s.form_id)
                               ORDER BY lower(s.form_name), s.form_id""").fetchall()
    return {"forms": [dict(r) for r in rows]}


def _load_spec(conn, q):
    form_id = (q.get("form_id") or [""])[0]
    ver = (q.get("version") or [""])[0]
    if ver:
        try:
            ver = int(ver)
        except ValueError:
            raise AppError("version must be a number.")
        row = conn.execute("SELECT * FROM form_specs WHERE form_id=? AND version_no=?", (form_id, ver)).fetchone()
    else:
        row = conn.execute("SELECT * FROM form_specs WHERE form_id=? ORDER BY version_no DESC LIMIT 1", (form_id,)).fetchone()
    if not row:
        raise AppError("That form or version was not found.", 404)
    return row


def api_forms_spec(q):
    with db() as conn:
        row = _load_spec(conn, q)
        versions = conn.execute("SELECT version_no, version_note, created_at FROM form_specs WHERE form_id=? ORDER BY version_no DESC",
                                (row["form_id"],)).fetchall()
    return {"form_id": row["form_id"], "version_no": row["version_no"], "created_at": row["created_at"],
            "version_note": row["version_note"], "spec": json.loads(row["spec_json"]), "versions": [dict(v) for v in versions]}


# ---------- field usage across forms ----------
USAGE_COLUMNS = ["base_id", "form_id", "form_name", "version_no", "field_id", "field_name", "table_name", "data_type", "role",
                 "item_path", "detail", "workfront_dev_field_id", "workfront_prod_field_id"]
ROLE_LABELS = {"placed": "placed on the form", "required": "required", "hidden_preset": "hidden / preset",
               "display_logic": "controls display logic", "skip_logic": "controls skip logic"}


def form_usage_rows(conn, q):
    all_versions = (q.get("all_versions") or [""])[0] == "1"
    field_id = (q.get("field_id") or [""])[0]
    text_q = (q.get("q") or [""])[0].strip().lower()
    form_id = (q.get("form_id") or [""])[0]
    base_id = (q.get("base_id") or [""])[0]
    role_f = (q.get("role") or [""])[0]
    cur = "" if all_versions else " AND s.version_no = (SELECT MAX(version_no) FROM form_specs WHERE form_id = s.form_id)"
    cw = {}
    for r in conn.execute("SELECT airtable_field_id, workfront_dev_field_id, workfront_prod_field_id FROM field_crosswalk ORDER BY crosswalk_id DESC"):
        cw[r["airtable_field_id"]] = r
    finfo = {r["field_id"]: r for r in conn.execute("SELECT field_id, field_name, table_name, data_type FROM airtable_fields")}
    items = {}
    for r in conn.execute("""SELECT i.*, s.form_id, s.form_name, s.version_no, s.base_id FROM form_items i JOIN form_specs s USING (spec_id)
                             WHERE 1=1 %s""" % cur):
        items[(r["spec_id"], r["item_id"])] = r
    raw = []   # (item row, field id, role, detail)
    for r in items.values():
        if r["airtable_field_id"]:
            if r["item_type"] == "hidden_field":
                raw.append((r, r["airtable_field_id"], "hidden_preset",
                            "value: %s%s" % (r["preset_value"] or "(empty)", " (%s)" % r["preset_source"] if r["preset_source"] else "")))
            else:
                raw.append((r, r["airtable_field_id"], "placed", ("label: %s" % r["title"]) if r["title"] else ""))
                if r["is_required"]:
                    raw.append((r, r["airtable_field_id"], "required", ""))
    for lg in conn.execute("SELECT * FROM form_logic ORDER BY spec_id, owner_item_id, logic_kind, cond_order"):
        owner = items.get((lg["spec_id"], lg["owner_item_id"]))
        if not owner:
            continue
        what = "%s %s" % ("section" if owner["item_type"] == "section" else owner["item_type"].replace("_", " "), owner["title"] or owner["path"])
        raw.append((owner, lg["controlling_field_id"], lg["logic_kind"] + "_logic",
                    "%s %s %s" % (what, LOGIC_OPERATORS.get(lg["operator"], lg["operator"]),
                                  '"%s"' % lg["value"] if lg["operator"] not in NO_VALUE_OPERATORS else "")))
    out = []
    for it, fid, role, detail in raw:
        f = finfo.get(fid)
        name = f["field_name"] if f else fid
        if (field_id and fid != field_id) or (form_id and it["form_id"] != form_id) or (base_id and it["base_id"] != base_id) \
                or (role_f and role != role_f):
            continue
        if text_q and text_q not in name.lower() and text_q not in fid.lower():
            continue
        c = cw.get(fid)
        out.append({"base_id": it["base_id"], "form_id": it["form_id"], "form_name": it["form_name"], "version_no": it["version_no"],
                    "field_id": fid, "field_name": name, "table_name": f["table_name"] if f else "", "data_type": f["data_type"] if f else "",
                    "role": role, "item_path": it["path"], "detail": detail.strip(),
                    "workfront_dev_field_id": (c["workfront_dev_field_id"] or "") if c else "",
                    "workfront_prod_field_id": (c["workfront_prod_field_id"] or "") if c else ""})
    out.sort(key=lambda r: (r["field_name"].lower(), r["field_id"], r["form_name"].lower(), r["form_id"], -r["version_no"], r["role"], r["item_path"]))
    return out


def api_forms_usage(q):
    with db() as conn:
        rows = form_usage_rows(conn, q)
    return {"rows": rows[:2000], "total": len(rows), "truncated": len(rows) > 2000, "roles": ROLE_LABELS}


def api_export_form_usage(q):
    with db() as conn:
        rows = form_usage_rows(conn, q)
    return (_csv_bytes(USAGE_COLUMNS, [[r[c] for c in USAGE_COLUMNS] for r in rows]), "text/csv; charset=utf-8",
            {"Content-Disposition": 'attachment; filename="form_field_usage_%s.csv"' % _stamp()})


def api_export_form_links(q):
    form_id = (q.get("form_id") or [""])[0]
    all_versions = (q.get("all_versions") or [""])[0] == "1"
    cur = "" if all_versions else " AND s.version_no = (SELECT MAX(version_no) FROM form_specs WHERE form_id = s.form_id)"
    sql = """SELECT s.base_id, s.form_id, s.form_name, s.version_no, COALESCE(i.path, 'form') AS path, l.text_role, l.ordinal, l.link_text, l.url
             FROM form_links l JOIN form_specs s USING (spec_id) LEFT JOIN form_items i ON i.spec_id = l.spec_id AND i.item_id = l.item_id
             WHERE 1=1 %s %s ORDER BY lower(s.form_name), s.form_id, s.version_no, COALESCE(i.item_order, -1), l.text_role, l.ordinal"""
    with db() as conn:
        rows = conn.execute(sql % (cur, " AND s.form_id = ?" if form_id else ""), (form_id,) if form_id else ()).fetchall()
    cols = ["base_id", "form_id", "form_name", "version_no", "path", "text_role", "ordinal", "link_text", "url"]
    return (_csv_bytes(cols, [[r[c] for c in cols] for r in rows]), "text/csv; charset=utf-8",
            {"Content-Disposition": 'attachment; filename="form_links_%s.csv"' % _stamp()})


# ---------- form report (source = Airtable fields, or target = Workfront Planning fields via the crosswalk) ----------
FORM_REPORT_CSS = REPORT_CSS + """
.item{border:1px solid #d5d9e2;border-radius:6px;padding:7px 11px;margin:6px 0;background:#fff}
.item.sec{background:#f4f6fb;border-color:#b9c3dc}
.item.hid{background:#fff9ec;border-color:#ecd2a6}
.item.unm{background:#fdeceb;border-color:#f0b8b3}
.num{font-weight:700;color:#1f5fd1;margin-right:6px}
.kind{display:inline-block;font-size:11px;text-transform:uppercase;letter-spacing:.04em;padding:0 7px;border-radius:8px;background:#e9ecf3;margin-right:6px}
.src{color:#7b8498;font-size:12px}
.url{color:#5d667a;font-size:12px;word-break:break-all}
.logic{margin:6px 0 2px;padding:5px 9px;border-left:3px solid #1f5fd1;background:#eef2fb;font-size:12.5px}
.logic.skip{border-left-color:#c0392b;background:#fdf0ee}
.logic ul{margin:2px 0 2px 18px;padding:0}
.kids{margin-left:18px}
.item p{margin:4px 0}.item ul,.item ol{margin:4px 0 4px 22px}
"""


def form_target_lookup(conn, env):
    """airtable field id -> target field info for 'DEV' or 'PROD' (fields with no crosswalk entry are absent)."""
    col = "workfront_dev_field_id" if env == "DEV" else "workfront_prod_field_id"
    wf = {r["field_id"]: r for r in conn.execute("SELECT * FROM workfront_fields WHERE environment=?", (env,))}
    out = {}
    for r in conn.execute("SELECT airtable_field_id, %s AS wid FROM field_crosswalk ORDER BY crosswalk_id DESC" % col):
        if r["wid"]:
            w = wf.get(r["wid"])
            out[r["airtable_field_id"]] = {"id": r["wid"], "name": w["field_name"] if w else "", "type": w["data_type"] if w else "",
                                           "known": bool(w), "where": ("%s / %s" % (w["workspace_name"], w["record_type"])) if w else ""}
    return out


def build_form_report(form_id, version, env):
    q = {"form_id": [form_id], "version": [str(version)] if version else []}
    with db() as conn:
        row = _load_spec(conn, q)
        versions = conn.execute("SELECT version_no, version_note, created_at FROM form_specs WHERE form_id=? ORDER BY version_no",
                                (row["form_id"],)).fetchall()
        finfo = {r["field_id"]: r for r in conn.execute("SELECT field_id, field_name, table_name, data_type FROM airtable_fields")}
        tmap = form_target_lookup(conn, env) if env else {}
        view = conn.execute("SELECT view_name FROM airtable_views WHERE view_id=?", (row["view_id"],)).fetchone() if row["view_id"] else None
    spec = json.loads(row["spec_json"])
    flat = []

    def walk(items, path):
        for i, n in enumerate(items):
            p = (path + "." if path else "") + str(i + 1)
            flat.append((p, n))
            walk(n.get("items", []), p)
    walk(spec["items"], "")
    paths = {n["id"]: p for p, n in flat}
    titles = {n["id"]: n.get("title", "") for p, n in flat if n["type"] == "section"}
    hidden_ids = {n["field_id"] for p, n in flat if n["type"] == "hidden_field"}
    unmapped = []

    def fref(fid):
        """(display name, id to show, type, extra html, mapped ok)"""
        f = finfo.get(fid)
        src_name = f["field_name"] if f else "(unknown field)"
        if not env:
            return src_name, fid, f["data_type"] if f else "", "", True
        extra = '<div class="src">Source: Airtable field %s %s</div>' % (esc(src_name), _code(fid))
        t = tmap.get(fid)
        if not t:
            return "UNMAPPED: " + src_name, "", "", extra, False
        if not t["known"]:
            return "%s (name not in workfront_fields)" % t["id"], t["id"], "", extra, False
        return t["name"], t["id"], t["type"], extra, True

    def logic_html(lg, kind):
        if not lg or not lg.get("enabled") or not lg.get("conditions"):
            return ""
        mode = "ALL" if lg["junction"] == "AND" else "ANY"
        lis = []
        for c in lg["conditions"]:
            nm, ident, _t, _x, _ok = fref(c["field_id"])
            lis.append("<li><b>%s</b>%s%s %s%s</li>" % (
                esc(nm), " " + _code(ident) if ident else "", " <i>(hidden field)</i>" if c["field_id"] in hidden_ids else "",
                LOGIC_OPERATORS.get(c["operator"], esc(c["operator"])),
                "" if c["operator"] in NO_VALUE_OPERATORS else " <b>&ldquo;%s&rdquo;</b>" % esc(c["value"])))
        if kind == "display":
            return '<div class="logic">Show this only when <b>%s</b> of these are true:<ul>%s</ul></div>' % (mode, "".join(lis))
        st = lg.get("skip_to") or ""
        if st and st != "END":
            dest = "then skip to <b>Section %s: %s</b>" % (esc(paths.get(st, "?")), esc(titles.get(st, "")))
        elif st == "END":
            dest = "then skip to <b>the end of the form</b>"
        else:
            dest = "then skip <b>this section</b>"
        return '<div class="logic skip">Skip rule: when <b>%s</b> of these are true, %s:<ul>%s</ul></div>' % (mode, dest, "".join(lis))

    def tag(txt, cls=""):
        return ' <span class="tag%s">%s</span>' % (" " + cls if cls else "", esc(txt)) if txt else ""

    def render(items, path, depth):
        out = []
        for i, n in enumerate(items):
            p = (path + "." if path else "") + str(i + 1)
            t = n["type"]
            num = '<span class="num">%s</span>' % p
            if t == "section":
                out.append('<div class="item sec"><h3 style="margin:2px 0">%s<span class="kind">%s</span>%s</h3>%s%s%s<div class="kids">%s</div></div>' % (
                    num, "Section" if depth == 0 else "Subsection", esc(n["title"]), blocks_html(n.get("description_blocks") or []),
                    logic_html(n.get("display_logic"), "display"), logic_html(n.get("skip_logic"), "skip"), render(n["items"], p, depth + 1)))
            elif t == "field":
                nm, ident, typ, extra, ok = fref(n["field_id"])
                if not ok:
                    unmapped.append((p, n["field_id"], nm))
                label = '<div class="src">Shown to respondents as: <b>%s</b></div>' % esc(n["label"]) if n.get("label") else ""
                out.append('<div class="item%s">%s<span class="kind">Field</span><b>%s</b>%s%s%s%s%s%s%s</div>' % (
                    "" if ok else " unm", num, esc(nm), " " + _code(ident) if ident else "", tag(typ),
                    tag("Required", "warn") if n.get("required") else "", label, extra,
                    blocks_html(n.get("help_blocks") or []), logic_html(n.get("display_logic"), "display")))
            elif t == "hidden_field":
                nm, ident, typ, extra, ok = fref(n["field_id"])
                if not ok:
                    unmapped.append((p, n["field_id"], nm))
                out.append('<div class="item hid%s">%s<span class="kind">Hidden / preset field</span><b>%s</b>%s%s<div>Preset value: <b>%s</b>%s</div>%s%s</div>' % (
                    "" if ok else " unm", num, esc(nm), " " + _code(ident) if ident else "", tag(typ),
                    esc(n.get("preset_value") or "(empty)"), " &mdash; set by: %s" % esc(n["preset_source"]) if n.get("preset_source") else "",
                    "<div>%s</div>" % esc(n["note"]) if n.get("note") else "", extra))
            elif t == "heading":
                out.append('<div class="item">%s<span class="kind">Heading</span><b style="font-size:15px">%s</b>%s</div>' % (
                    num, esc(n["text"]), logic_html(n.get("display_logic"), "display")))
            else:
                out.append('<div class="item">%s<span class="kind">%s</span>%s%s</div>' % (
                    num, "Help text" if t == "help_text" else "Text block", blocks_html(n.get("content_blocks") or []),
                    logic_html(n.get("display_logic"), "display")))
        return "".join(out)
    body_html = render(spec["items"], "", 0)
    used = {}
    for p, n in flat:
        if n["type"] in ("field", "hidden_field"):
            used.setdefault(n["field_id"], {"roles": [], "logic": []})["roles"].append(
                ("Hidden / preset" if n["type"] == "hidden_field" else "Required" if n.get("required") else "Shown") + " (" + p + ")")
    for p, n in flat:
        for kind, key in (("display", "display_logic"), ("skip", "skip_logic")):
            lg = n.get(key)
            if lg and lg.get("enabled"):
                for c in lg["conditions"]:
                    used.setdefault(c["field_id"], {"roles": [], "logic": []})["logic"].append("%s logic of %s" % (kind, p))
    frows = []
    for fid, u in sorted(used.items(), key=lambda kv: (fref(kv[0])[0].lower(), kv[0])):
        nm, ident, typ, extra, ok = fref(fid)
        frows.append(_tr([_td(esc(nm) + extra), _td(_code(ident) if ident else "&mdash;"), _td(esc(typ)),
                          _td(esc("; ".join(u["roles"]) or "not placed")), _td(esc("; ".join(dict.fromkeys(u["logic"]))) or "&mdash;")],
                         "" if ok else "second"))
    link_rows = [("Form", "description", t, u) for t, u in blocks_links(spec["form"].get("description_blocks") or [])]
    for p, n in flat:
        for key, label in (("description_blocks", "description"), ("help_blocks", "help text"), ("content_blocks", "text")):
            link_rows += [(p, label, t, u) for t, u in blocks_links(n.get(key) or [])]
    env_label = {"DEV": "Workfront Planning (DEV)", "PROD": "Workfront Planning (PROD)"}.get(env, "Airtable (source)")
    verdict = ""
    if env:
        verdict = ('<div class="box err"><b>Not ready to copy.</b> %d field(s) have no usable target mapping (items %s). '
                   'Fill the field crosswalk and the Workfront field list, then regenerate this report.</div>'
                   % (len(unmapped), esc(", ".join(u[0] for u in unmapped)))) if unmapped else \
            '<div class="box"><b>Every field on this form is mapped to a %s field.</b></div>' % esc(env_label)
    scope = ["Base " + _code(row["base_id"] or "")]
    if row["table_id"]:
        scope.append("table " + _code(row["table_id"]))
    if row["view_id"]:
        scope.append("Airtable view %s%s" % (esc(view["view_name"]) + " " if view else "", _code(row["view_id"])))
    desc = blocks_html(spec["form"].get("description_blocks") or [])
    link_table = ("<table><thead>%s</thead><tbody>%s</tbody></table>" % (
        _th(["Item", "Where", "Visible text", "Address"]),
        "".join(_tr([_td(esc(a)), _td(esc(b)), _td(esc(c)), _td('<span class="url">%s</span>' % esc(d))]) for a, b, c, d in link_rows))
        if link_rows else "<p>The form contains no links.</p>")
    ver_rows = "".join(_tr([_td(str(v["version_no"]) + (" (this report)" if v["version_no"] == row["version_no"] else "")),
                            _td(_ts(v["created_at"])), _td(esc(v["version_note"] or ""))]) for v in versions)
    parts = [
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>%s</title><style>%s</style></head><body><main>" % (
            esc("Form specification: %s (version %d)" % (row["form_name"], row["version_no"])), FORM_REPORT_CSS),
        "<h1>%s</h1>" % esc(row["form_name"]),
        '<div class="meta">Form key %s &middot; Version %d &middot; Saved %s &middot; Fields shown for: <b>%s</b> &middot; Generated %s</div>' % (
            _code(row["form_id"]), row["version_no"], _ts(row["created_at"]), esc(env_label), _ts(utc_now())),
        '<div class="meta">%s</div>' % " &middot; ".join(scope), verdict,
        "<h2>1. About this document</h2>",
        "<p>A structural record of the form, captured by hand because Airtable does not expose form layout or logic. "
        "Items are listed in the order they appear, so the form can be rebuilt one-to-one. Text and links are copied verbatim, and "
        "each link prints its real address beside the visible text. Logic values are the values used in the source form: "
        "if a choice is renamed in the target, change the value there too. Hidden / preset fields are not seen by respondents but can drive logic.</p>",
        "<h2>2. Version history</h2>", "<table><thead>%s</thead><tbody>%s</tbody></table>" % (_th(["Version", "Saved (UTC)", "Note"]), ver_rows),
        "<h2>3. Form structure</h2>", ('<div class="item"><span class="kind">Form description</span>%s</div>' % desc) if desc else "",
        body_html or "<p>The form has no items.</p>",
        "<h2>4. Fields used</h2>", "<table><thead>%s</thead><tbody>%s</tbody></table>" % (
            _th(["Target field" if env else "Airtable field", "Field ID", "Type", "Placed as", "Used in logic of"]), "".join(frows)),
        "<h2>5. Links</h2>", link_table,
        "<h2>6. Review</h2><table class=\"sign\"><thead>%s</thead><tbody><tr><td></td><td></td><td></td><td></td></tr>"
        "<tr><td></td><td></td><td></td><td></td></tr></tbody></table>" % _th(["Reviewer", "Role", "Date", "Comment"]),
        "</main></body></html>"]
    return "".join(parts), row, len(unmapped)


def _form_report_args(q):
    env = (q.get("target") or [""])[0].upper()
    if env not in ("", "DEV", "PROD"):
        raise AppError("target must be DEV, PROD or empty.")
    return (q.get("form_id") or [""])[0], (q.get("version") or [""])[0], env


def _form_report_name(row, env, ext):
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", row["form_id"]).strip("_")[:60] or "form"
    return "Form_%s_v%d_%s_%s.%s" % (safe, row["version_no"], env or "Airtable", _stamp(), ext)


def api_form_report_html(q):
    fid, ver, env = _form_report_args(q)
    text, row, _n = build_form_report(fid, ver, env)
    headers = {}
    if (q.get("download") or [""])[0]:
        headers["Content-Disposition"] = 'attachment; filename="%s"' % _form_report_name(row, env, "html")
    return (scrub(text).encode("utf-8"), "text/html; charset=utf-8", headers)


def api_form_report_mhtml(q):
    fid, ver, env = _form_report_args(q)
    text, row, _n = build_form_report(fid, ver, env)
    return (to_mhtml(scrub(text), "Form specification: %s" % row["form_name"]), "application/x-mimearchive",
            {"Content-Disposition": 'attachment; filename="%s"' % _form_report_name(row, env, "mhtml")})


def api_form_report_status(q):
    """Counts only, for the page: how many fields still lack a target mapping for DEV and PROD."""
    fid, ver, _env = _form_report_args(q)
    out = {}
    row = None
    for env in ("DEV", "PROD"):
        _t, row, n = build_form_report(fid, ver, env)
        out[env.lower()] = n
    return {"unmapped": out, "version_no": row["version_no"]}


# --------------------------------------------------------------------------
# Stage 3: automation recorder. Like Stage 2, an automation is recorded by hand because Airtable's API does not return
# automations. The record is a trigger plus an ordered tree of steps (actions, if/else-if/else blocks, repeating groups).
# Conditions are nested AND/OR groups. One immutable JSON spec per saved version is the audit record; automation_items,
# automation_logic, automation_field_refs and automation_links are rebuilt from it on every save for querying.
# Text uses the same Markdown subset (and parser) as Stage 2.
# --------------------------------------------------------------------------
AUTO_FORMAT = "automation-spec/1"
TRIGGER_TYPES = {"record_created": "When a record is created", "record_updated": "When a record is updated",
                 "record_matches": "When a record matches conditions", "record_enters_view": "When a record enters a view",
                 "form_submitted": "When a form is submitted", "button_clicked": "When a button is clicked",
                 "scheduled": "At a scheduled time", "webhook": "When a webhook is received", "other": "Other trigger"}
ACTION_TYPES = {"create_record": "Create record", "update_record": "Update record", "find_records": "Find records",
                "send_email": "Send email", "send_message": "Send message", "run_script": "Run script",
                "send_request": "Send request (webhook / API call)", "delay": "Wait / delay", "other": "Other action"}
STEP_KINDS = ("action", "conditional", "repeat")
AUTO_OPERATORS = {"equals": "is exactly", "notEquals": "is not", "contains": "contains", "doesNotContain": "does not contain",
                  "isEmpty": "is empty", "isNotEmpty": "is not empty", "greaterThan": "is greater than",
                  "greaterOrEqual": "is greater than or equal to", "lessThan": "is less than",
                  "lessOrEqual": "is less than or equal to", "isAnyOf": "is any of", "isNoneOf": "is none of",
                  "isBefore": "is before", "isAfter": "is after"}
PRODUCING_TYPES = ("create_record", "update_record", "find_records", "repeat")   # steps whose record later steps can read
FIELD_ROLES = ("set", "read", "use")
MAX_STEPS = 2000
MAX_DEPTH = 8
MAX_COND_NODES = 800


def _auto_group_clean(raw, bad, where, depth=0, counter=None):
    """A nested condition group {"type":"group","junction","items":[condition | group]}. Structure only."""
    counter = counter if counter is not None else [0]
    raw = raw if isinstance(raw, dict) else {}
    g = {"type": "group", "junction": "OR" if raw.get("junction") == "OR" else "AND", "items": []}
    for it in raw.get("items") or []:
        counter[0] += 1
        if counter[0] > MAX_COND_NODES:
            bad("%s has too many conditions (limit %d)." % (where, MAX_COND_NODES))
            break
        it = it if isinstance(it, dict) else {}
        if it.get("type") == "group":
            if depth >= MAX_DEPTH:
                bad("%s nests condition groups too deeply (limit %d)." % (where, MAX_DEPTH))
                continue
            g["items"].append(_auto_group_clean(it, bad, where, depth + 1, counter))
        else:
            left = it.get("left") if isinstance(it.get("left"), dict) else {}
            op = it.get("operator")
            if op not in AUTO_OPERATORS:
                bad("%s has a condition with no operator." % where)
                op = ""
            if left.get("kind") == "text":
                lf = {"kind": "text", "text": str(left.get("text") or "")[:300].strip()}
                if not lf["text"]:
                    bad("%s has a condition with nothing to test (empty text)." % where)
            else:
                lf = {"kind": "field", "field_id": str(left.get("field_id") or ""), "source": str(left.get("source") or "")}
            g["items"].append({"type": "condition", "left": lf, "operator": op,
                               "value": "" if op in NO_VALUE_OPERATORS else str(it.get("value") or "")[:2000]})
    return g


def _group_leaves(g):
    for it in g["items"]:
        if it["type"] == "group":
            yield from _group_leaves(it)
        else:
            yield it


def walk_automation(spec):
    """Document-order records: {"item","kind","path","parent","order"}. The trigger is order 0, path '0'."""
    out = [{"item": spec["trigger"], "kind": "trigger", "path": "0", "parent": None, "order": 0}]

    def steps(items, prefix, parent):
        for i, st in enumerate(items):
            path = (prefix + "." if prefix else "") + str(i + 1)
            out.append({"item": st, "kind": "step", "path": path, "parent": parent, "order": len(out)})
            if st["type"] == "conditional":
                for j, br in enumerate(st["branches"]):
                    bp = path + "." + str(j + 1)
                    out.append({"item": br, "kind": "branch", "path": bp, "parent": st["id"], "order": len(out)})
                    steps(br["steps"], bp, br["id"])
            elif st["type"] == "repeat":
                steps(st["steps"], path, st["id"])
    steps(spec["steps"], "", None)
    return out


def _item_groups(it):
    """The condition groups an item owns: [(label, group)]."""
    gs = []
    if it.get("conditions"):
        gs.append(("conditions", it["conditions"]))
    return gs


def normalize_automation(conn, body):
    """Validate a submitted automation. Returns (meta, spec). Raises AppError listing the problems (up to 12)."""
    problems = []

    def bad(msg):
        if len(problems) < 12:
            problems.append(msg)
    a = body.get("automation") if isinstance(body.get("automation"), dict) else {}
    auto_id = str(a.get("automation_id") or "").strip()
    name = str(a.get("automation_name") or "").strip()
    base_id = str(a.get("base_id") or "").strip()
    if not FORM_KEY_OK.match(auto_id):
        bad("The automation key must be 1 to 100 letters, digits, spaces, dots, dashes or underscores.")
    if not name or len(name) > 200:
        bad("Give the automation a name (up to 200 characters).")
    fields, tables = {}, {}
    if not base_id:
        bad("Choose the base this automation belongs to.")
    else:
        for r in conn.execute("SELECT field_id, table_id, table_name, field_name FROM airtable_fields WHERE base_id=?", (base_id,)):
            fields[r["field_id"]] = r
            tables[r["table_id"]] = r["table_name"]
        if not fields:
            bad("Base %s has no fields in the database. Ingest its schema in Stage 1 first." % base_id)
    prior = conn.execute("SELECT base_id FROM automation_specs WHERE automation_id=? ORDER BY version_no DESC LIMIT 1", (auto_id,)).fetchone()
    if prior and prior["base_id"] and base_id and prior["base_id"] != base_id:
        bad("The automation key %s is already used by an automation in base %s. Choose another key." % (auto_id, prior["base_id"]))

    def text(raw, limit, label, where):
        s = "" if raw is None else str(raw)
        if len(s) > limit:
            bad("%s: %s is too long (limit %d characters)." % (where, label, limit))
        return s[:limit]

    def rich(raw, label, where):
        md = text(raw, MAX_TEXT, label, where)
        w = []
        blocks = parse_rich(md, w)
        for m in dict.fromkeys(w):
            bad("%s: %s has an %s. Links must start with http://, https://, mailto: or tel:." % (where, label, m))
        return md, blocks

    seen_ids = {"trigger"}
    count = [0]

    def new_id(raw, where):
        iid = str(raw or "")
        if not ITEM_ID_OK.match(iid) or iid in seen_ids:
            bad("%s has a missing or repeated id (reload the page and try again)." % where)
            return None
        seen_ids.add(iid)
        return iid

    def clean_settings(raw, where):
        out = []
        for s in (raw if isinstance(raw, list) else [])[:40]:
            s = s if isinstance(s, dict) else {}
            nm = text(s.get("name"), 100, "a setting name", where).strip()
            if not nm:
                continue
            fmt = "plain" if s.get("format") == "plain" else "rich"
            item = {"name": nm, "format": fmt}
            if fmt == "rich":
                item["value_md"], item["value_blocks"] = rich(s.get("value_md"), "the setting '%s'" % nm, where)
            else:
                item["value"] = text(s.get("value"), 100000, "the setting '%s'" % nm, where)
            out.append(item)
        return out

    def clean_field_refs(raw, where, table_id):
        out = []
        for r in (raw if isinstance(raw, list) else [])[:200]:
            r = r if isinstance(r, dict) else {}
            fid = str(r.get("field_id") or "")
            role = r.get("role") if r.get("role") in FIELD_ROLES else "use"
            f = fields.get(fid)
            if not f:
                bad("%s uses a field that is not in base %s (%s)." % (where, base_id, fid or "none chosen"))
            elif table_id and role in ("set", "read") and f["table_id"] != table_id:
                bad("%s: field %s is in table %s, not the step's table %s." % (where, nr.ref(f["field_name"], fid), nr.ref(f["table_name"], f["table_id"]), nr.ref(tables.get(table_id, table_id), table_id)))
            out.append({"field_id": fid, "role": role, "value": text(r.get("value"), 2000, "a field value", where)})
        return out

    def check_table(tid, where, required=False):
        tid = str(tid or "").strip()
        if tid and tid not in tables:
            bad("%s uses table %s, which is not in base %s." % (where, tid, base_id))
        if required and not tid:
            bad("%s needs a table." % where)
        return tid

    def clean_steps(raw_steps, prefix, depth):
        out = []
        for i, st in enumerate(raw_steps if isinstance(raw_steps, list) else []):
            count[0] += 1
            if count[0] > MAX_STEPS:
                bad("An automation can have at most %d steps." % MAX_STEPS)
                return out
            st = st if isinstance(st, dict) else {}
            path = (prefix + "." if prefix else "") + str(i + 1)
            where = "Step %s" % path
            kind = st.get("type")
            if kind not in STEP_KINDS:
                bad("%s has an unknown type." % where)
                continue
            if depth > MAX_DEPTH:
                bad("%s is nested too deeply (limit %d levels)." % (where, MAX_DEPTH))
                continue
            sid = new_id(st.get("id"), where)
            if sid is None:
                continue
            n = {"id": sid, "type": kind, "title": text(st.get("title"), 200, "the title", where).strip()}
            if not n["title"]:
                bad("%s has no title." % where)
            n["description_md"], n["description_blocks"] = rich(st.get("description_md"), "the description", where)
            if kind == "action":
                at = st.get("action_type")
                if at not in ACTION_TYPES:
                    bad("%s has an unknown action type." % where)
                    at = "other"
                n["action_type"] = at
                n["table_id"] = check_table(st.get("table_id"), where, required=at in ("create_record", "update_record", "find_records"))
                n["field_refs"] = clean_field_refs(st.get("field_refs"), where, n["table_id"])
                n["settings"] = clean_settings(st.get("settings"), where)
                if at == "update_record":
                    n["record_source"] = str(st.get("record_source") or "")
                if at == "find_records":
                    n["conditions"] = _auto_group_clean(st.get("conditions"), bad, where)
            elif kind == "repeat":
                n["over_text"] = text(st.get("over_text"), 300, "what it repeats over", where).strip()
                n["over_source"] = str(st.get("over_source") or "")
                n["table_id"] = check_table(st.get("table_id"), where)
                n["steps"] = clean_steps(st.get("steps"), path, depth + 1)
            else:
                n["branches"] = []
                raw_br = st.get("branches") if isinstance(st.get("branches"), list) else []
                if not raw_br:
                    bad("%s is a conditional with no branches." % where)
                for j, br in enumerate(raw_br):
                    br = br if isinstance(br, dict) else {}
                    bpath = path + "." + str(j + 1)
                    bid = new_id(br.get("id"), "Branch %s" % bpath)
                    if bid is None:
                        continue
                    is_else = bool(br.get("is_else"))
                    b = {"id": bid, "type": "branch", "is_else": is_else, "label": text(br.get("label"), 200, "the branch label", "Branch " + bpath).strip()}
                    if is_else:
                        if j != len(raw_br) - 1:
                            bad("Branch %s: only the last branch can be the 'else' branch." % bpath)
                        if j == 0:
                            bad("Branch %s: a conditional needs an 'if' branch before 'else'." % bpath)
                    else:
                        b["conditions"] = _auto_group_clean(br.get("conditions"), bad, "Branch " + bpath)
                        if not list(_group_leaves(b["conditions"])):
                            bad("Branch %s has no conditions. Add one, or make it the 'else' branch." % bpath)
                    b["steps"] = clean_steps(br.get("steps"), bpath, depth + 1)
                    n["branches"].append(b)
            out.append(n)
        return out
    # trigger
    t = body.get("trigger") if isinstance(body.get("trigger"), dict) else {}
    ttype = t.get("trigger_type")
    if ttype not in TRIGGER_TYPES:
        bad("Choose the trigger type.")
        ttype = "other"
    trig = {"id": "trigger", "type": "trigger", "trigger_type": ttype, "table_id": check_table(t.get("table_id"), "The trigger"),
            "view_id": str(t.get("view_id") or "").strip(), "schedule_text": text(t.get("schedule_text"), 300, "the schedule", "The trigger").strip()}
    trig["description_md"], trig["description_blocks"] = rich(t.get("description_md"), "the description", "The trigger")
    if trig["view_id"]:
        v = conn.execute("SELECT base_id, table_id FROM airtable_views WHERE view_id=?", (trig["view_id"],)).fetchone()
        if not v or v["base_id"] != base_id:
            bad("The trigger's view %s is not in base %s." % (trig["view_id"], base_id))
    if ttype in ("record_created", "record_updated", "record_matches", "record_enters_view", "form_submitted", "button_clicked") and not trig["table_id"]:
        bad("The trigger needs a table.")
    watched = []
    for fid in (t.get("watched_field_ids") if isinstance(t.get("watched_field_ids"), list) else [])[:200]:
        fid = str(fid)
        f = fields.get(fid)
        if not f:
            bad("The trigger watches a field that is not in base %s (%s)." % (base_id, fid))
        elif trig["table_id"] and f["table_id"] != trig["table_id"]:
            bad("The trigger watches %s, which is not in the trigger's table." % nr.ref(f["field_name"], fid))
        watched.append(fid)
    trig["watched_field_ids"] = list(dict.fromkeys(watched))
    if ttype == "record_matches":
        trig["conditions"] = _auto_group_clean(t.get("conditions"), bad, "The trigger")
        if not list(_group_leaves(trig["conditions"])):
            bad("The trigger 'record matches conditions' needs at least one condition.")
    steps = clean_steps(body.get("steps"), "", 0)
    d_md, d_blocks = rich(a.get("description_md"), "the automation description", "Automation")
    meta = {"automation_id": auto_id, "automation_name": name, "base_id": base_id, "trigger_type": ttype,
            "target_scenario_name": text(a.get("target_scenario_name"), 200, "the target scenario name", "Automation").strip()}
    spec = {"format": AUTO_FORMAT, "automation": dict(meta, description_md=d_md, description_blocks=d_blocks, enabled_in_source=bool(a.get("enabled_in_source", True))),
            "trigger": trig, "steps": steps}
    # phase 2: things that depend on document order
    recs = walk_automation(spec)
    order_of = {r["item"]["id"]: r["order"] for r in recs}
    kind_of = {r["item"]["id"]: (r["item"].get("action_type") or r["item"]["type"]) for r in recs}
    producing = {i for i, k in kind_of.items() if k in PRODUCING_TYPES}
    tbl_of = {r["item"]["id"]: r["item"].get("table_id") for r in recs}
    for r in recs:
        it, where = r["item"], ("The trigger" if r["kind"] == "trigger" else "%s %s" % ("Branch" if r["kind"] == "branch" else "Step", r["path"]))

        def source_ok(src, what):
            if not src:
                return
            if src not in producing or order_of[src] >= r["order"]:
                bad("%s: %s must be an earlier step that creates, updates or finds records." % (where, what))
        for label, g in _item_groups(it):
            for leaf in _group_leaves(g):
                lf = leaf["left"]
                if lf["kind"] != "field":
                    continue
                f = fields.get(lf["field_id"])
                if not f:
                    bad("%s: a condition uses a field that is not in base %s (%s)." % (where, base_id, lf["field_id"] or "none chosen"))
                    continue
                if r["kind"] == "trigger" and lf["source"]:
                    bad("%s: trigger conditions can only read the trigger record." % where)
                if it.get("action_type") == "find_records":
                    if lf["source"]:
                        bad("%s: the conditions of a 'find records' step test the records being searched, so they take no record source." % where)
                    src_tbl = it.get("table_id")   # the candidate records are in the step's own table
                else:
                    source_ok(lf["source"], "a condition's record source")
                    src_tbl = tbl_of.get(lf["source"]) if lf["source"] else trig["table_id"]
                if src_tbl and f["table_id"] != src_tbl:
                    bad("%s: field %s is in table %s, but the record it is read from is in table %s." % (where, nr.ref(f["field_name"], f["field_id"]), nr.ref(f["table_name"], f["table_id"]),
                                                                                                  nr.ref(tables.get(src_tbl, src_tbl), src_tbl)))
        if it.get("type") == "action" and it.get("action_type") == "update_record":
            source_ok(it.get("record_source"), "the record to update")
        if it.get("type") == "repeat" and it.get("over_source"):
            if it["over_source"] not in producing or order_of[it["over_source"]] >= r["order"] or kind_of.get(it["over_source"]) != "find_records":
                bad("%s: 'repeat over' must be an earlier 'find records' step." % where)
    if problems:
        raise AppError(" ".join(problems), extra={"problems": problems})
    return meta, spec


def _auto_index_rows(spec):
    """Everything the index tables hold, derived from the spec: (items, logic, refs, links)."""
    recs = walk_automation(spec)
    items, logic, refs, links = [], [], [], []

    def add_links(item_id, role, blocks):
        for k, (t, u) in enumerate(blocks_links(blocks or [])):
            links.append((item_id, role, k, t, u))

    def add_group(owner, g, path):
        logic.append((owner, path, "group", g["junction"], None, None, None, None, None))
        for k, it in enumerate(g["items"]):
            p = "%s.%d" % (path, k)
            if it["type"] == "group":
                add_group(owner, it, p)
            else:
                lf = it["left"]
                logic.append((owner, p, "condition", None, lf.get("field_id") if lf["kind"] == "field" else None,
                              (lf.get("source") or None) if lf["kind"] == "field" else None,
                              lf.get("text") if lf["kind"] == "text" else None, it["operator"], it["value"]))
    for r in recs:
        it = r["item"]
        iid = it["id"]
        stype = it.get("action_type") or it.get("trigger_type") or it["type"]
        if r["kind"] == "trigger":
            title = TRIGGER_TYPES.get(it.get("trigger_type"), "")
        elif r["kind"] == "branch":
            title = it.get("label") or ("Else" if it["is_else"] else "If")
        else:
            title = it.get("title") or ""
        items.append((iid, r["parent"], r["order"], r["path"], r["kind"], stype, title, it.get("description_md"),
                      it.get("table_id") or None, (it.get("record_source") or None) if it.get("action_type") == "update_record" else None))
        for label, g in _item_groups(it):
            add_group(iid, g, "0")
            for leaf in _group_leaves(g):
                if leaf["left"]["kind"] == "field":
                    refs.append((iid, "condition", leaf["left"]["field_id"], "%s %s" % (AUTO_OPERATORS.get(leaf["operator"], leaf["operator"]),
                                                                                        '"%s"' % leaf["value"] if leaf["operator"] not in NO_VALUE_OPERATORS else "")))
        for fid in it.get("watched_field_ids") or []:
            refs.append((iid, "watch", fid, "trigger watches this field"))
        for fr in it.get("field_refs") or []:
            refs.append((iid, fr["role"], fr["field_id"], fr.get("value") or ""))
        add_links(iid, "description", it.get("description_blocks"))
        for s in it.get("settings") or []:
            if s["format"] == "rich":
                add_links(iid, "setting:" + s["name"], s.get("value_blocks"))
    add_links("automation", "description", spec["automation"].get("description_blocks"))
    return items, logic, refs, links


def api_automations_save(body):
    note = str(body.get("note") or "").strip()[:500]
    with db() as conn:
        meta, spec = normalize_automation(conn, body)
        last = conn.execute("SELECT version_no, spec_json FROM automation_specs WHERE automation_id=? ORDER BY version_no DESC LIMIT 1",
                            (meta["automation_id"],)).fetchone()
        if last and _canon_spec(json.loads(last["spec_json"])) == _canon_spec(spec):
            return {"unchanged": True, "version_no": last["version_no"], "automation_id": meta["automation_id"]}
        ver = (last["version_no"] if last else 0) + 1
        items, logic, refs, links = _auto_index_rows(spec)
        with conn:
            cur = conn.execute("""INSERT INTO automation_specs(automation_id, version_no, automation_name, base_id, trigger_type, target_scenario_name,
                                  version_note, spec_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)""",
                               (meta["automation_id"], ver, meta["automation_name"], meta["base_id"], meta["trigger_type"],
                                meta["target_scenario_name"] or None, note, json.dumps(spec), utc_now()[:19]))
            sid = cur.lastrowid
            conn.executemany("""INSERT INTO automation_items(spec_id, item_id, parent_item_id, item_order, path, item_kind, step_type, title, content_md,
                                table_id, record_source) VALUES (?,?,?,?,?,?,?,?,?,?,?)""", [(sid,) + x for x in items])
            conn.executemany("""INSERT INTO automation_logic(spec_id, owner_item_id, node_path, node_kind, junction, controlling_field_id, source_item_id,
                                left_text, operator, value) VALUES (?,?,?,?,?,?,?,?,?,?)""", [(sid,) + x for x in logic])
            conn.executemany("INSERT INTO automation_field_refs(spec_id, item_id, ref_order, field_id, role, detail) VALUES (?,?,?,?,?,?)",
                             [(sid, x[0], k, x[2], x[1], x[3]) for k, x in enumerate(refs)])
            conn.executemany("INSERT INTO automation_links(spec_id, item_id, text_role, ordinal, link_text, url) VALUES (?,?,?,?,?,?)", [(sid,) + x for x in links])
    return {"unchanged": False, "version_no": ver, "automation_id": meta["automation_id"], "items": len(items)}


def api_automations_list(_q=None):
    with db() as conn:
        rows = conn.execute("""SELECT s.automation_id, s.automation_name, s.base_id, s.trigger_type, s.target_scenario_name, s.version_no AS latest_version,
                                      s.created_at, (SELECT COUNT(*) FROM automation_specs x WHERE x.automation_id = s.automation_id) AS versions
                               FROM automation_specs s WHERE s.version_no = (SELECT MAX(version_no) FROM automation_specs WHERE automation_id = s.automation_id)
                               ORDER BY lower(s.automation_name), s.automation_id""").fetchall()
    return {"automations": [dict(r) for r in rows]}


def _load_auto_spec(conn, q):
    aid = (q.get("automation_id") or [""])[0]
    ver = (q.get("version") or [""])[0]
    if ver:
        try:
            ver = int(ver)
        except ValueError:
            raise AppError("version must be a number.")
        row = conn.execute("SELECT * FROM automation_specs WHERE automation_id=? AND version_no=?", (aid, ver)).fetchone()
    else:
        row = conn.execute("SELECT * FROM automation_specs WHERE automation_id=? ORDER BY version_no DESC LIMIT 1", (aid,)).fetchone()
    if not row:
        raise AppError("That automation or version was not found.", 404)
    return row


def api_automations_spec(q):
    with db() as conn:
        row = _load_auto_spec(conn, q)
        versions = conn.execute("SELECT version_no, version_note, created_at FROM automation_specs WHERE automation_id=? ORDER BY version_no DESC",
                                (row["automation_id"],)).fetchall()
    return {"automation_id": row["automation_id"], "version_no": row["version_no"], "created_at": row["created_at"],
            "version_note": row["version_note"], "spec": json.loads(row["spec_json"]), "versions": [dict(v) for v in versions]}


# ---------- field usage across automations ----------
AUTO_USAGE_COLUMNS = ["base_id", "automation_id", "automation_name", "version_no", "field_id", "field_name", "table_name", "data_type", "role",
                      "item_path", "item_title", "detail", "workfront_dev_field_id", "workfront_prod_field_id"]
AUTO_ROLE_LABELS = {"condition": "tested in a condition", "set": "written (set)", "read": "read", "use": "used (e.g. in an email or request)",
                    "watch": "watched by the trigger"}


def automation_usage_rows(conn, q):
    all_versions = (q.get("all_versions") or [""])[0] == "1"
    field_id = (q.get("field_id") or [""])[0]
    text_q = (q.get("q") or [""])[0].strip().lower()
    aid = (q.get("automation_id") or [""])[0]
    base_id = (q.get("base_id") or [""])[0]
    role_f = (q.get("role") or [""])[0]
    cur = "" if all_versions else " AND s.version_no = (SELECT MAX(version_no) FROM automation_specs WHERE automation_id = s.automation_id)"
    cw = {}
    for r in conn.execute("SELECT airtable_field_id, workfront_dev_field_id, workfront_prod_field_id FROM field_crosswalk ORDER BY crosswalk_id DESC"):
        cw[r["airtable_field_id"]] = r
    finfo = {r["field_id"]: r for r in conn.execute("SELECT field_id, field_name, table_name, data_type FROM airtable_fields")}
    out = []
    for r in conn.execute("""SELECT f.field_id, f.role, f.detail, f.ref_order, i.path, i.title, i.item_kind, i.step_type, s.automation_id, s.automation_name,
                                    s.version_no, s.base_id
                             FROM automation_field_refs f JOIN automation_specs s USING (spec_id)
                             JOIN automation_items i ON i.spec_id = f.spec_id AND i.item_id = f.item_id WHERE 1=1 %s""" % cur):
        fi = finfo.get(r["field_id"])
        name = fi["field_name"] if fi else r["field_id"]
        if (field_id and r["field_id"] != field_id) or (aid and r["automation_id"] != aid) or (base_id and r["base_id"] != base_id) or (role_f and r["role"] != role_f):
            continue
        if text_q and text_q not in name.lower() and text_q not in r["field_id"].lower():
            continue
        c = cw.get(r["field_id"])
        out.append({"base_id": r["base_id"], "automation_id": r["automation_id"], "automation_name": r["automation_name"], "version_no": r["version_no"],
                    "field_id": r["field_id"], "field_name": name, "table_name": fi["table_name"] if fi else "", "data_type": fi["data_type"] if fi else "",
                    "role": r["role"], "item_path": r["path"] if r["item_kind"] != "trigger" else "Trigger", "item_title": r["title"] or "", "detail": (r["detail"] or "").strip(),
                    "workfront_dev_field_id": (c["workfront_dev_field_id"] or "") if c else "",
                    "workfront_prod_field_id": (c["workfront_prod_field_id"] or "") if c else "", "_order": r["ref_order"]})
    out.sort(key=lambda r: (r["field_name"].lower(), r["field_id"], r["automation_name"].lower(), r["automation_id"], -r["version_no"], r["role"], r["item_path"], r.pop("_order")))
    return out


def api_automations_usage(q):
    with db() as conn:
        rows = automation_usage_rows(conn, q)
    return {"rows": rows[:2000], "total": len(rows), "truncated": len(rows) > 2000, "roles": AUTO_ROLE_LABELS}


def api_export_automation_usage(q):
    with db() as conn:
        rows = automation_usage_rows(conn, q)
    return (_csv_bytes(AUTO_USAGE_COLUMNS, [[r[c] for c in AUTO_USAGE_COLUMNS] for r in rows]), "text/csv; charset=utf-8",
            {"Content-Disposition": 'attachment; filename="automation_field_usage_%s.csv"' % _stamp()})


def api_export_automation_links(q):
    aid = (q.get("automation_id") or [""])[0]
    all_versions = (q.get("all_versions") or [""])[0] == "1"
    cur = "" if all_versions else " AND s.version_no = (SELECT MAX(version_no) FROM automation_specs WHERE automation_id = s.automation_id)"
    sql = """SELECT s.base_id, s.automation_id, s.automation_name, s.version_no, COALESCE(i.path, 'automation') AS path, l.text_role, l.ordinal, l.link_text, l.url
             FROM automation_links l JOIN automation_specs s USING (spec_id) LEFT JOIN automation_items i ON i.spec_id = l.spec_id AND i.item_id = l.item_id
             WHERE 1=1 %s %s ORDER BY lower(s.automation_name), s.automation_id, s.version_no, COALESCE(i.item_order, -1), l.text_role, l.ordinal"""
    with db() as conn:
        rows = conn.execute(sql % (cur, " AND s.automation_id = ?" if aid else ""), (aid,) if aid else ()).fetchall()
    cols = ["base_id", "automation_id", "automation_name", "version_no", "path", "text_role", "ordinal", "link_text", "url"]
    return (_csv_bytes(cols, [[r[c] for c in cols] for r in rows]), "text/csv; charset=utf-8",
            {"Content-Disposition": 'attachment; filename="automation_links_%s.csv"' % _stamp()})


# ---------- automation report (source = Airtable, or target = Workfront Planning via the crosswalk) ----------
AUTO_REPORT_CSS = FORM_REPORT_CSS + """
.item.step{background:#fff}.item.cond{background:#f4f6fb;border-color:#b9c3dc}.item.rep{background:#f2f8f3;border-color:#b7d6bd}
.item.br{background:#fbfbfd;border-style:dashed}
.cg{margin:4px 0 4px 6px;padding:3px 0 3px 10px;border-left:3px solid #9fb2d9;font-size:12.5px}
.cg .cg{border-left-color:#c7a8d9}
.cg ul{margin:2px 0;padding-left:16px}
pre.code{background:#f3f4f7;border:1px solid #d5d9e2;border-radius:4px;padding:6px 8px;font-size:12px;white-space:pre-wrap;word-break:break-word;margin:4px 0}
.setting{margin:3px 0}.setting b{color:#3a4560}
"""


def build_automation_report(aid, version, env):
    q = {"automation_id": [aid], "version": [str(version)] if version else []}
    with db() as conn:
        row = _load_auto_spec(conn, q)
        versions = conn.execute("SELECT version_no, version_note, created_at FROM automation_specs WHERE automation_id=? ORDER BY version_no", (row["automation_id"],)).fetchall()
        finfo = {r["field_id"]: r for r in conn.execute("SELECT field_id, field_name, table_id, table_name, data_type FROM airtable_fields")}
        tnames = {r["table_id"]: r["table_name"] for r in conn.execute("SELECT table_id, table_name FROM airtable_tables")}
        vname = {r["view_id"]: r["view_name"] for r in conn.execute("SELECT view_id, view_name FROM airtable_views")}
        tmap = form_target_lookup(conn, env) if env else {}
    spec = json.loads(row["spec_json"])
    recs = walk_automation(spec)
    unmapped = {}
    titles = {r["item"]["id"]: ("Trigger" if r["kind"] == "trigger" else "Step %s: %s" % (r["path"], r["item"].get("title") or "")) for r in recs}

    for f in finfo.values():
        tnames.setdefault(f["table_id"], f["table_name"])

    def tname(tid):
        return tnames.get(tid, tid)

    def fref(fid, where=None):
        """(display name, id to show, type). Passing where records an unmapped field for the report's verdict."""
        f = finfo.get(fid)
        src = f["field_name"] if f else "(unknown field)"
        if not env:
            return src, fid, f["data_type"] if f else ""
        t = tmap.get(fid)
        if not t or not t["known"]:
            if where:
                unmapped.setdefault(fid, []).append(where)
            return "UNMAPPED: " + src, "", ""
        return t["name"], t["id"], t["type"]

    def fhtml(fid, where):
        nm, ident, typ = fref(fid, where)
        src = ""
        if env:
            f = finfo.get(fid)
            src = ' <span class="src">(Airtable: %s %s)</span>' % (esc(f["field_name"] if f else "?"), _code(fid))
        return "<b>%s</b>%s%s%s" % (esc(nm), " " + _code(ident) if ident else "", (' <span class="tag">%s</span>' % esc(typ)) if typ else "", src)

    def group_html(g, where):
        parts = []
        for it in g["items"]:
            if it["type"] == "group":
                parts.append("<li>%s</li>" % group_html(it, where))
            else:
                lf = it["left"]
                left = fhtml(lf["field_id"], where) if lf["kind"] == "field" else "<b>%s</b>" % esc(lf["text"])
                if lf["kind"] == "field" and lf.get("source"):
                    left += ' <span class="src">from %s</span>' % esc(titles.get(lf["source"], "?"))
                elif lf["kind"] == "field":
                    left += ' <span class="src">from the trigger record</span>'
                parts.append("<li>%s %s%s</li>" % (left, AUTO_OPERATORS.get(it["operator"], esc(it["operator"])),
                                                   "" if it["operator"] in NO_VALUE_OPERATORS else " <b>&ldquo;%s&rdquo;</b>" % esc(it["value"])))
        return '<div class="cg"><b>%s</b> of these are true:<ul>%s</ul></div>' % ("ALL" if g["junction"] == "AND" else "ANY", "".join(parts) or "<li><i>(no conditions)</i></li>")

    def settings_html(it):
        out = []
        for s in it.get("settings") or []:
            if s["format"] == "plain":
                out.append('<div class="setting"><b>%s:</b><pre class="code">%s</pre></div>' % (esc(s["name"]), esc(s.get("value") or "")))
            else:
                out.append('<div class="setting"><b>%s:</b> %s</div>' % (esc(s["name"]), blocks_html(s.get("value_blocks") or [])))
        return "".join(out)

    def refs_html(it, where):
        if not it.get("field_refs"):
            return ""
        lis = []
        for fr in it["field_refs"]:
            verb = {"set": "Set", "read": "Read", "use": "Uses"}[fr["role"]]
            lis.append("<li>%s %s%s</li>" % (verb, fhtml(fr["field_id"], where), (" to <b>%s</b>" % esc(fr["value"])) if fr.get("value") else ""))
        return "<div class=\"logic\">Fields:<ul>%s</ul></div>" % "".join(lis)

    def table_html(tid):
        if not tid:
            return ""
        extra = ""
        if env:
            where = {tmap[fid]["where"] for fid in tmap if finfo.get(fid) and finfo[fid]["table_id"] == tid and tmap[fid].get("where")}
            extra = " &rarr; Workfront: %s" % esc("; ".join(sorted(where))) if where else " &rarr; Workfront record type not yet known"
        return '<div class="src">Table: <b>%s</b> %s%s</div>' % (esc(tname(tid)), _code(tid), extra)

    def render_steps(steps, prefix):
        out = []
        for i, st in enumerate(steps):
            p = (prefix + "." if prefix else "") + str(i + 1)
            num = '<span class="num">%s</span>' % p
            where = "step %s" % p
            desc = blocks_html(st.get("description_blocks") or [])
            if st["type"] == "action":
                out.append('<div class="item step">%s<span class="kind">%s</span><b>%s</b>%s%s%s%s%s%s</div>' % (
                    num, esc(ACTION_TYPES.get(st["action_type"], st["action_type"])), esc(st["title"]), table_html(st.get("table_id")),
                    ('<div class="src">Updates the record from <b>%s</b></div>' % esc(titles.get(st["record_source"], "?")) if st.get("record_source")
                     else '<div class="src">Updates the trigger record</div>' if st["action_type"] == "update_record" else ""),
                    desc, ("<div class=\"logic\">Find records where:%s</div>" % group_html(st["conditions"], where)) if st.get("conditions") and st["conditions"]["items"] else "",
                    refs_html(st, where), settings_html(st)))
            elif st["type"] == "repeat":
                over = esc(st["over_text"]) if st.get("over_text") else ""
                over_src = ("records found in <b>%s</b>" % esc(titles.get(st["over_source"], "?"))) if st.get("over_source") else ""
                out.append('<div class="item rep">%s<span class="kind">Repeat for each</span><b>%s</b><div class="src">%s</div>%s<div class="kids">%s</div></div>' % (
                    num, esc(st["title"]), " &middot; ".join(x for x in (over_src, over) if x) or "(not described)", desc + table_html(st.get("table_id")),
                    render_steps(st["steps"], p)))
            else:
                brs = []
                for j, br in enumerate(st["branches"]):
                    bp = "%s.%d" % (p, j + 1)
                    label = ("Else" if br["is_else"] else ("If" if j == 0 else "Else if")) + ((": " + br["label"]) if br.get("label") else "")
                    cond = "" if br["is_else"] else group_html(br["conditions"], "branch %s" % bp)
                    brs.append('<div class="item br"><span class="num">%s</span><span class="kind">%s</span>%s<div class="kids">%s</div></div>' % (
                        bp, esc(label), cond or ("<div class=\"src\">Runs when no earlier branch matched.</div>"), render_steps(br["steps"], bp)))
                out.append('<div class="item cond">%s<span class="kind">Conditional</span><b>%s</b>%s%s</div>' % (num, esc(st["title"]), desc, "".join(brs)))
        return "".join(out)
    trig = spec["trigger"]
    tdesc = blocks_html(trig.get("description_blocks") or [])
    twatch = ""
    if trig.get("watched_field_ids"):
        twatch = '<div class="logic">Watches:<ul>%s</ul></div>' % "".join("<li>%s</li>" % fhtml(f, "trigger") for f in trig["watched_field_ids"])
    trig_html = '<div class="item"><span class="num">T</span><span class="kind">Trigger</span><b>%s</b>%s%s%s%s%s%s</div>' % (
        esc(TRIGGER_TYPES.get(trig["trigger_type"], trig["trigger_type"])), table_html(trig.get("table_id")),
        ('<div class="src">View: <b>%s</b> %s</div>' % (esc(vname.get(trig["view_id"], "")), _code(trig["view_id"]))) if trig.get("view_id") else "",
        ('<div class="src">Schedule: %s</div>' % esc(trig["schedule_text"])) if trig.get("schedule_text") else "", tdesc, twatch,
        ("<div class=\"logic\">Runs when:%s</div>" % group_html(trig["conditions"], "trigger")) if trig.get("conditions") else "")
    steps_html = render_steps(spec["steps"], "")
    # fields-used table from the same index the queries use
    items, logic, refs, links = _auto_index_rows(spec)
    path_of = {x[0]: x[3] for x in items}
    by_field = {}
    for iid, role, fid, detail in refs:
        by_field.setdefault(fid, []).append("%s (%s)" % (AUTO_ROLE_LABELS[role].split(" (")[0], "trigger" if iid == "trigger" else path_of.get(iid, "?")))
    frows = []
    for fid, uses in sorted(by_field.items(), key=lambda kv: (fref(kv[0])[0].lower(), kv[0])):
        nm, ident, typ = fref(fid)
        f = finfo.get(fid)
        frows.append(_tr([_td(esc(nm) + ((' <span class="src">(Airtable: %s)</span>' % esc(f["field_name"] if f else "?")) if env else "")),
                          _td(_code(ident) if ident else "&mdash;"), _td(esc(typ)), _td(esc(f["table_name"] if f else "")), _td(esc("; ".join(uses)))],
                         "" if (not env or ident) else "second"))
    unmapped_ids = unmapped
    link_rows = [("Automation", "description", t, u) for t, u in blocks_links(spec["automation"].get("description_blocks") or [])]
    for r in recs:
        it = r["item"]
        pth = "Trigger" if r["kind"] == "trigger" else r["path"]
        link_rows += [(pth, "description", t, u) for t, u in blocks_links(it.get("description_blocks") or [])]
        for s in it.get("settings") or []:
            if s["format"] == "rich":
                link_rows += [(pth, s["name"], t, u) for t, u in blocks_links(s.get("value_blocks") or [])]
    env_label = {"DEV": "Workfront Planning (DEV)", "PROD": "Workfront Planning (PROD)"}.get(env, "Airtable (source)")
    verdict = ""
    if env:
        if unmapped_ids:
            names = ", ".join(sorted((finfo.get(f) or {"field_name": f})["field_name"] for f in unmapped_ids))
            verdict = ('<div class="box err"><b>Not ready to rebuild.</b> %d field(s) have no usable target mapping: %s. Fill the field crosswalk and the '
                       'Workfront field list, then regenerate this report.</div>' % (len(unmapped_ids), esc(names)))
        else:
            verdict = '<div class="box"><b>Every field in this automation is mapped to a %s field.</b></div>' % esc(env_label)
    scenario = spec["automation"].get("target_scenario_name")
    link_table = ("<table><thead>%s</thead><tbody>%s</tbody></table>" % (
        _th(["Item", "Where", "Visible text", "Address"]),
        "".join(_tr([_td(esc(a)), _td(esc(b)), _td(esc(c)), _td('<span class="url">%s</span>' % esc(d))]) for a, b, c, d in link_rows))
        if link_rows else "<p>The automation contains no links.</p>")
    ver_rows = "".join(_tr([_td(str(v["version_no"]) + (" (this report)" if v["version_no"] == row["version_no"] else "")),
                            _td(_ts(v["created_at"])), _td(esc(v["version_note"] or ""))]) for v in versions)
    desc = blocks_html(spec["automation"].get("description_blocks") or [])
    parts = [
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>%s</title><style>%s</style></head><body><main>" % (
            esc("Automation specification: %s (version %d)" % (row["automation_name"], row["version_no"])), AUTO_REPORT_CSS),
        "<h1>%s</h1>" % esc(row["automation_name"]),
        '<div class="meta">Automation key %s &middot; Version %d &middot; Saved %s &middot; Fields shown for: <b>%s</b> &middot; Generated %s</div>' % (
            _code(row["automation_id"]), row["version_no"], _ts(row["created_at"]), esc(env_label), _ts(utc_now())),
        '<div class="meta">Base %s%s &middot; Status in Airtable: %s</div>' % (
            _code(row["base_id"] or ""), (" &middot; Target Workfront Fusion scenario: <b>%s</b>" % esc(scenario)) if scenario else "",
            "on" if spec["automation"].get("enabled_in_source", True) else "off"), verdict,
        "<h2>1. About this document</h2>",
        "<p>A structural record of the automation, captured by hand because Airtable does not expose automations through its API. The trigger comes first, "
        "then the steps in the order they run. Conditional blocks list their branches in order, and conditions are written out with their nesting "
        "(ALL / ANY). Text and links are copied verbatim, and each link prints its real address beside the visible text. Values in conditions and field "
        "assignments are those used in Airtable: if a choice is renamed in the target, change the value there too.</p>",
        ("<div class=\"item\"><span class=\"kind\">Description</span>%s</div>" % desc) if desc else "",
        "<h2>2. Version history</h2>", "<table><thead>%s</thead><tbody>%s</tbody></table>" % (_th(["Version", "Saved (UTC)", "Note"]), ver_rows),
        "<h2>3. Trigger and steps</h2>", trig_html, steps_html or "<p>The automation has no steps.</p>",
        "<h2>4. Fields used</h2>", "<table><thead>%s</thead><tbody>%s</tbody></table>" % (
            _th(["Target field" if env else "Airtable field", "Field ID", "Type", "Airtable table", "Used by"]), "".join(frows)),
        "<h2>5. Links</h2>", link_table,
        "<h2>6. Review</h2><table class=\"sign\"><thead>%s</thead><tbody><tr><td></td><td></td><td></td><td></td></tr>"
        "<tr><td></td><td></td><td></td><td></td></tr></tbody></table>" % _th(["Reviewer", "Role", "Date", "Comment"]),
        "</main></body></html>"]
    return "".join(parts), row, len(unmapped_ids)


def _auto_report_args(q):
    env = (q.get("target") or [""])[0].upper()
    if env not in ("", "DEV", "PROD"):
        raise AppError("target must be DEV, PROD or empty.")
    return (q.get("automation_id") or [""])[0], (q.get("version") or [""])[0], env


def _auto_report_name(row, env, ext):
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", row["automation_id"]).strip("_")[:60] or "automation"
    return "Automation_%s_v%d_%s_%s.%s" % (safe, row["version_no"], env or "Airtable", _stamp(), ext)


def api_auto_report_html(q):
    aid, ver, env = _auto_report_args(q)
    text, row, _n = build_automation_report(aid, ver, env)
    headers = {}
    if (q.get("download") or [""])[0]:
        headers["Content-Disposition"] = 'attachment; filename="%s"' % _auto_report_name(row, env, "html")
    return (scrub(text).encode("utf-8"), "text/html; charset=utf-8", headers)


def api_auto_report_mhtml(q):
    aid, ver, env = _auto_report_args(q)
    text, row, _n = build_automation_report(aid, ver, env)
    return (to_mhtml(scrub(text), "Automation specification: %s" % row["automation_name"]), "application/x-mimearchive",
            {"Content-Disposition": 'attachment; filename="%s"' % _auto_report_name(row, env, "mhtml")})


def api_auto_report_status(q):
    aid, ver, _env = _auto_report_args(q)
    out, row = {}, None
    for env in ("DEV", "PROD"):
        _t, row, n = build_automation_report(aid, ver, env)
        out[env.lower()] = n
    return {"unmapped": out, "version_no": row["version_no"]}


# ---------- field and table name review (the name validator; rules in fieldnames.py, saved decisions in fieldnames_store.py) ----------
NAMES_FILES = ("names_report.csv", "names_diff.csv", "names_duplicates.csv", "names_tables.csv", "names_import_problems.csv",
               "names_summary.txt", "FIELD_NAMING_RULES.md")


def _names(fn_, *a, **k):
    """Run a store function and turn its StoreError into the app's AppError (so the page shows the plain-language reason)."""
    try:
        return fn_(*a, **k)
    except names_store.StoreError as e:
        raise AppError(e.message, e.status, e.extra)


def _names_base(src):
    raw = src.get("base_id") if isinstance(src, dict) else None
    raw = raw[0] if isinstance(raw, list) else raw
    return check_base_id(raw)


def api_names_review(q):
    with db() as conn:
        return _names(names_store.review, conn, _names_base(q))


def api_datatypes_review(q):
    """The data type grid: every field's Planning type and Core dataType and displayType, the default mapping, and what each default would set."""
    with db() as conn:
        return _names(types_store.review, conn, _names_base(q))


def api_datatypes_apply(body):
    """Bulk or single update of the types, all or nothing, with who and why for the whole batch (mode: defaults, value, each, clear)."""
    with db() as conn:
        base = _names_base(body)
        r = _names(types_store.apply, conn, base, body.get("actor"), body.get("reason"), body.get("system"), body.get("mode"), selection=body.get("selection"),
                   value=body.get("value"), changes=body.get("changes"), overwrite=bool(body.get("overwrite")))
        return dict(r, review=_names(types_store.review, conn, base))


def api_datatypes_connection(body):
    """Set the connection type (single or multiple) of reference fields, with who and why. The reply carries the warnings for the fields set to single."""
    with db() as conn:
        base = _names_base(body)
        r = _names(types_store.set_connection, conn, base, body.get("actor"), body.get("reason"), body.get("changes"))
        return dict(r, review=_names(types_store.review, conn, base), warnings=_connection_warnings(conn, base))


def api_datatypes_connection_warnings(q):
    """For each reference field set to single: does a saved record hold a cell with more than one linked record? Counts only; nothing blocks a save."""
    base = _names_base(q)
    with db() as conn:
        return {"base_id": base, "warnings": _connection_warnings(conn, base)}


def _connection_warnings(conn, base):
    return _names(types_store.connection_warnings, conn, base, lambda table_id: recordload.read_extract(extract_dir(), base, table_id))


def api_datatypes_default(body):
    with db() as conn:
        base = _names_base(body)
        r = _names(types_store.set_default, conn, body.get("actor"), body.get("system"), body.get("airtable_type"), body.get("type"), body.get("display_type"), body.get("reason"))
        return dict(r, review=_names(types_store.review, conn, base))


def api_datatypes_clear_invalid(body):
    with db() as conn:
        base = _names_base(body)
        r = _names(types_store.clear_invalid, conn, base, body.get("actor"), body.get("reason"))
        return dict(r, review=_names(types_store.review, conn, base))


def api_lookups_review(q):
    """The select fields of the base with their option counts, the long ones flagged over the threshold, and the lookup lists a person has authorized."""
    with db() as conn:
        return _names(lookupstore.review, conn, _names_base(q), (q.get("threshold") or [None])[0])


def _lookups_reply(conn, body, result):
    return dict(result, review=_names(lookupstore.review, conn, _names_base(body), body.get("threshold")))


def api_lookups_assign(body):
    """Authorize select fields to be migrated as a lookup list (an existing list_id, or a list_name for a new one), with who and why."""
    with db() as conn:
        return _lookups_reply(conn, body, _names(lookupstore.assign, conn, _names_base(body), body.get("actor"), body.get("reason"), body.get("field_ids"),
                                                 list_id=body.get("list_id"), list_name=body.get("list_name")))


def api_lookups_unassign(body):
    with db() as conn:
        return _lookups_reply(conn, body, _names(lookupstore.unassign, conn, _names_base(body), body.get("actor"), body.get("reason"), body.get("field_ids")))


def api_lookups_rename(body):
    with db() as conn:
        return _lookups_reply(conn, body, _names(lookupstore.rename_list, conn, _names_base(body), body.get("actor"), body.get("reason"), body.get("list_id"), body.get("name")))


def api_lookups_delete(body):
    with db() as conn:
        return _lookups_reply(conn, body, _names(lookupstore.delete_list, conn, _names_base(body), body.get("actor"), body.get("reason"), body.get("list_id")))


def api_names_preview(body):
    """The review with settings other than the saved ones (nothing is saved): used to see what a toggle or preset does before committing to it."""
    with db() as conn:
        st = _names(names_store.settings_from_dict, body.get("settings") or {})
        return _names(names_store.review, conn, _names_base(body), st)


def api_names_settings(body):
    with db() as conn:
        _names(names_store.save_settings, conn, _names_base(body), body.get("settings") or {}, body.get("actor"), body.get("reason") or "")
        return _names(names_store.review, conn, _names_base(body))


def api_names_tables_approve(body):
    with db() as conn:
        base = _names_base(body)
        r = _names(names_store.approve_tables, conn, base, body.get("actor"), body.get("items"), body.get("mode"), body.get("reason") or "")
        return dict(r, review=_names(names_store.review, conn, base))


def api_names_tables_revoke(body):
    with db() as conn:
        base = _names_base(body)
        r = _names(names_store.revoke_tables, conn, base, body.get("actor"), body.get("table_ids") or [], body.get("reason") or "")
        return dict(r, review=_names(names_store.review, conn, base))


def api_names_tables_scope(body):
    """In or out of scope (and where an in-scope table lands): human decisions kept apart from the ingested table definitions."""
    with db() as conn:
        base = _names_base(body)
        r = _names(names_store.set_scope, conn, base, body.get("actor"), body.get("items") or [])
        return dict(r, review=_names(names_store.review, conn, base))


def api_names_descriptions(body):
    """Save hand-edited field descriptions (lineage syntax); empty text goes back to the generated description."""
    with db() as conn:
        base = _names_base(body)
        r = _names(names_store.save_descriptions, conn, base, body.get("actor"), body.get("items") or [], body.get("reason") or "")
        return dict(r, review=_names(names_store.review, conn, base))


def api_names_fields_approve(body):
    with db() as conn:
        base = _names_base(body)
        r = _names(names_store.approve_fields, conn, base, body.get("actor"), body.get("items"), body.get("mode"), body.get("targets"), body.get("reason") or "")
        return dict(r, review=_names(names_store.review, conn, base))


def api_names_fields_status(body):
    with db() as conn:
        base = _names_base(body)
        r = _names(names_store.set_field_status, conn, base, body.get("actor"), body.get("items") or [], body.get("status"), body.get("reason") or "")
        return dict(r, review=_names(names_store.review, conn, base))


def api_names_fields_abandon(body):
    with db() as conn:
        base = _names_base(body)
        r = _names(names_store.abandon, conn, base, body.get("actor"), str(body.get("field_id") or ""), body.get("reason"))
        return dict(r, review=_names(names_store.review, conn, base))


def api_names_fields_unabandon(body):
    with db() as conn:
        base = _names_base(body)
        r = _names(names_store.unabandon, conn, base, body.get("actor"), str(body.get("field_id") or ""), body.get("reason"))
        return dict(r, review=_names(names_store.review, conn, base))


COMPARE_MAX_BYTES = 300 * 1024 * 1024        # a saved record file is loaded whole, so refuse an absurdly large one


def _load_extract_doc(base, tid, tname):
    """The saved record file of one table, read whole into memory (the caller reduces it to counts and discards it). Plain-language errors."""
    path = _extract_path(base, tid)
    if not os.path.isfile(path):
        raise AppError("There is no saved record file for the table \"%s\". Run profiling for that table with \"Also save every record to JSON files\" ticked "
                       "(Stage 1, step 5), then try again." % tname, 404)
    if os.path.getsize(path) > COMPARE_MAX_BYTES:
        raise AppError("The saved record file for \"%s\" is too large to read here." % tname)
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        raise AppError("The saved record file for \"%s\" could not be read. Save it again by profiling the table." % tname)
    if not (isinstance(doc, dict) and doc.get("format") == "airtable-table-extract/1" and doc.get("table_id") == tid and isinstance(doc.get("records"), list)):
        raise AppError("The saved record file for \"%s\" is not in the expected format. Save it again by profiling the table." % tname)
    return doc


def field_writer_matrix(conn, base_id, with_decisions=True):
    entries = fieldwriters.build_matrix(*fieldwriters.load_inputs(conn, base_id))
    return fieldwriters.apply_decisions(entries, fieldwriters.read_decisions(conn, base_id)) if with_decisions else entries


def _field_writers_payload(conn, base):
    entries = field_writer_matrix(conn, base)
    cap = 5000
    return {"base_id": base, "entries": entries[:cap], "truncated": len(entries) > cap, "summary": fieldwriters.summary(entries), "decisions": {k: list(v) for k, v in fieldwriters.DECISIONS.items()},
            "decision_labels": fieldwriters.DECISION_LABEL, "marker_prefix": fieldwriters.MARKER_PREFIX, "decisions_available": fieldwriters.available(conn)}


def api_field_writers(q):
    """The field-writer matrix: who fills each field (user, form, automation, formula) and which fields carry the Fusion-driven marker. Metadata only."""
    base = _names_base(q)
    with db() as conn:
        return _field_writers_payload(conn, base)


VALIDATE_MAX_BYTES = 8 * 1024 * 1024
WRITER_FINDING_COLUMNS = ["system", "kind", "table_name", "field_name", "field_id", "detail"]


def api_field_writers_validate(body):
    """Check the field-writer matrix against descriptions pulled from Workfront Core and Planning (an uploaded CSV or JSON), in both directions. Nothing is
    stored and no description is sent back: the answer is counts and findings (field names and IDs and a plain sentence each)."""
    base = _names_base(body)
    raw = body.get("csv_base64")
    try:
        text = base64.b64decode(raw, validate=True).decode("utf-8-sig") if raw is not None else str(body.get("text") or "")
    except (ValueError, UnicodeDecodeError):
        raise AppError("The file could not be read as UTF-8 text.")
    if len(text.encode("utf-8")) > VALIDATE_MAX_BYTES:
        raise AppError("The file is too large (the limit is 8 MB).")
    try:
        rows = fieldwriters.parse_pull(text)
    except fieldwriters.PullError as e:
        raise AppError(str(e))
    with db() as conn:
        entries = field_writer_matrix(conn, base)
        live, core_tables = names_store.expected_fields(conn, base)
        owner = {e["field_id"]: e["table_id"] for e in entries}
        cands = {}
        for r in conn.execute("SELECT system, workfront_id, airtable_field_id FROM load_id_map WHERE base_id=? AND status='created' AND workfront_id IS NOT NULL AND airtable_field_id IS NOT NULL "
                              "ORDER BY system, workfront_id, airtable_field_id", (base,)):
            cands.setdefault((r["system"], r["workfront_id"]), set()).add(r["airtable_field_id"])
    id_map = {k: next(iter(v)) for k, v in cands.items() if len(v) == 1}          # an ID that maps to two fields is ambiguous: not guessed
    live &= set(owner)
    expected = {"planning": live, "core": {fid for fid in live if owner[fid] in core_tables}}
    pulled, stats = fieldwriters.build_pulled(rows, id_map)
    res = fieldwriters.validate(entries, pulled, expected)
    out_rows = [[names_store.fio._safe(x) for x in (f["system"], f["kind"], f["table_name"] or "", f["field_name"] or "", f["field_id"], f["detail"])] for f in res["findings"]]
    cap = 2000
    return {"base_id": base, "ok": res["ok"], "counts": res["counts"], "systems": res["systems"], "findings": res["findings"][:cap], "truncated": len(res["findings"]) > cap,
            "total_findings": len(res["findings"]), "rows_read": stats["rows"], "unresolved_rows": stats["unresolved"], "duplicate_rows": stats["duplicates"],
            "checked": {s: len(pulled.get(s, {})) for s in res["systems"]}, "expected": {s: len(expected[s]) for s in res["systems"]},
            "csv": _csv_bytes(WRITER_FINDING_COLUMNS, out_rows).decode("utf-8"), "marker_prefix": fieldwriters.MARKER_PREFIX}


def api_postman_guide(_q=None):
    """The Postman test guide: five DEV-Workspace tests to run by hand. Static text; no database, no token and no call to Workfront."""
    return postmantests.guide()


def api_sandbox_plan(_q=None):
    return sandboxplan.plan()


def api_postman_collection(_q=None):
    """The same requests as a Postman collection (v2.1) with variables and NO authorization: the person adds their own in Postman."""
    body = json.dumps(postmantests.collection(), indent=2, sort_keys=False).encode("utf-8")
    return (body, "application/json; charset=utf-8", {"Content-Disposition": 'attachment; filename="workfront_planning_v2_design_tests.postman_collection.json"'})


def api_field_writers_decide(body):
    """A person's decision about a formula-only or automation-only field (recompute | park; fusion_owned | go_stale | users_also_edit; or clear). Who, when and why are kept."""
    base = _names_base(body)
    items = body.get("items") or []
    if not items:
        raise AppError("Nothing to save.")
    with db() as conn:
        raw = {e["field_id"]: e for e in field_writer_matrix(conn, base, with_decisions=False)}
        results = []
        for it in items:
            e = raw.get(str(it.get("field_id") or ""))
            if e is None:
                raise AppError("That field is not in this base, or its table is out of scope.", 404)
            try:
                results.append(fieldwriters.decide(conn, body.get("actor"), base, e, it.get("decision"), body.get("reason") or ""))
            except fieldwriters.WriterError as err:
                raise AppError(err.message, err.status)
        return dict(_field_writers_payload(conn, base), saved=results)


WRITER_COLUMNS = ["table_name", "table_id", "field_name", "field_id", "data_type", "category", "fusion_driven", "forms", "automations", "scenarios", "marker", "decision", "decided_by", "notes"]


def api_export_field_writers(q):
    base = _names_base(q)
    with db() as conn:
        entries = field_writer_matrix(conn, base)
    rows = [[e["table_name"], e["table_id"], e["field_name"], e["field_id"], e["data_type"], e["category"], "yes" if e["fusion"] else "no", "; ".join(e["writers"]["form"]),
             "; ".join(a["automation_name"] for a in e["writers"]["automation"]), "; ".join(e["scenarios"]), e["marker"] or "",
             (e["decision"] or {}).get("decision", ""), (e["decision"] or {}).get("decided_by", ""), "; ".join(e["anomalies"])] for e in entries]
    return (_csv_bytes(WRITER_COLUMNS, rows), "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="field_writers_%s.csv"' % _stamp()})


def _record_map_call(fn_, *a):
    try:
        return fn_(*a)
    except recordmap.RecordMapError as e:
        raise AppError(e.message, e.status)


def api_records_register(body):
    """Register the Airtable record IDs found in the saved record files (record IDs only: no value is read into the database). Tables out of scope are
    skipped; a table with no usable saved file is listed as not registered. Safe to repeat: a registered record keeps its surrogate ID. Tables are taken
    in table ID order and records in record ID order, so the numbers are the same for the same files."""
    base = _names_base(body)
    only = [str(t) for t in (body.get("table_ids") or [])] or None
    with db() as conn:
        if not recordmap.available(conn):
            _record_map_call(recordmap._need, conn)
        tabs = [dict(r) for r in conn.execute("SELECT table_id, table_name FROM airtable_tables WHERE base_id=? ORDER BY table_id", (base,))]
        scope = {r["table_id"]: r["decision"] for r in conn.execute("SELECT table_id, decision FROM table_scope WHERE base_id=?", (base,))}
        if only:
            unknown = sorted(set(only) - {t["table_id"] for t in tabs})
            if unknown:
                raise AppError("Some of those tables are not in the database for this base.", 404)
        done, skipped = [], []
        for t in tabs:
            if (only and t["table_id"] not in only) or (not only and scope.get(t["table_id"]) == "out"):
                continue
            try:
                doc = _load_extract_doc(base, t["table_id"], t["table_name"])
            except AppError as e:
                skipped.append({"table_id": t["table_id"], "table_name": t["table_name"], "reason": str(e)})
                continue
            ids = [r.get("id") for r in doc["records"] if isinstance(r, dict)]
            res = _record_map_call(recordmap.register, conn, base, t["table_id"], ids)
            done.append(dict(res, table_id=t["table_id"], table_name=t["table_name"], captured_at=doc.get("captured_at")))
        summary = _record_map_call(recordmap.summary, conn, base)
    return {"base_id": base, "tables": done, "not_registered": skipped, "registered_total": summary["registered"],
            "totals": {"new": sum(d["new"] for d in done), "already": sum(d["already"] for d in done), "skipped_invalid": sum(d["skipped_invalid"] for d in done)}}


def api_records_registry(q):
    """Counts only. With an environment: how many records have each pass done, how many targets, and the attachment statuses."""
    base = _names_base(q)
    env = (q.get("environment") or [None])[0] or None
    system = (q.get("system") or ["core"])[0]
    ws = (q.get("workspace_key") or [""])[0]
    with db() as conn:
        return _record_map_call(recordmap.summary, conn, base, env, system, ws)


def _one(q, name, default=""):
    return (q.get(name) or [default])[0]


def api_records_view(q):
    """The record map screen: one row per registered record with its new Workfront ID and the passes done. Sorted and paged on the server. IDs only."""
    base = _names_base(q)
    env = _one(q, "environment", "dev")
    with db() as conn:
        return _record_map_call(lambda: recordmap.records_view(conn, base, env, _one(q, "system", "planning"), _one(q, "workspace_key"), _one(q, "table_id") or None, _one(q, "q") or None,
                                                              _one(q, "sort", "record_id"), _one(q, "dir") == "desc", _one(q, "limit", "100"), _one(q, "offset", "0")))


def api_records_attachments(q):
    """The attachment map screen: IDs, sizes, status and a short scrubbed error. Never a file name or a link."""
    base = _names_base(q)
    env = _one(q, "environment", "production")
    with db() as conn:
        return _record_map_call(lambda: recordmap.attachments_view(conn, base, env, _one(q, "status") or None, _one(q, "sort", "row"), _one(q, "dir") == "desc", _one(q, "limit", "100"), _one(q, "offset", "0")))


def _target_call(fn_, *a, **k):
    try:
        return fn_(*a, **k)
    except coretargets.TargetError as e:
        raise AppError(e.message, e.status)


def _core_targets_payload(conn, base):
    return {"base_id": base, "rows": coretargets.rows(conn, base), "object_types": [{"type": t, "code": c} for t, c in sorted(coretargets.OBJECT_CODE.items())],
            "parent_codes": {t: list(c) for t, c in coretargets.PARENT_CODES.items()}, "parent_optional": coretargets.PARENT_OPTIONAL, "parent_labels": coretargets.PARENT_LABEL,
            "history": coretargets.history(conn, base, limit=100)}


def api_core_targets(q):
    """Where each Planning-plus-Core table's Core objects go: the object type and the parent (object code and ID), with who, when and why, and the history."""
    base = _names_base(q)
    with db() as conn:
        return _target_call(_core_targets_payload, conn, base)


def api_core_object_type(body):
    """A person decides what a table becomes in Core (project, request, task) or clears the decision."""
    base = _names_base(body)
    with db() as conn:
        res = _target_call(coretargets.set_object_type, conn, base, str(body.get("table_id") or ""), str(body.get("object_type") or ""), body.get("actor"), body.get("reason") or "")
        return dict(_core_targets_payload(conn, base), result=res)


def api_core_parent(body):
    """A person decides where a table's Core objects go (parent object code and ID, or none for a project), or clears the decision."""
    base = _names_base(body)
    with db() as conn:
        clear = body.get("clear") is True
        code = None if body.get("none") is True or clear else (str(body.get("parent_code") or "") or None)
        pid = None if body.get("none") is True or clear else (str(body.get("parent_id") or "") or None)
        res = _target_call(coretargets.set_parent, conn, base, str(body.get("table_id") or ""), code, pid, body.get("actor"), body.get("reason") or "", clear=clear)
        return dict(_core_targets_payload(conn, base), result=res)


def api_select_values(body):
    """The select-value inventory: for every single or multiple select field of the base (or one table), the values that sit in the saved records
    compared with the options the schema declares. Counts, record IDs and declared option names only; an undeclared value's text is never returned.
    A table with no saved record file is listed as not checked, never guessed."""
    base = _names_base(body)
    only = str(body.get("table_id") or "") or None
    with db() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT f.table_id, f.table_name, f.field_id, f.field_name, f.data_type, f.choices_json, %s AS stale FROM airtable_fields f WHERE f.base_id=? "
            "ORDER BY lower(f.table_name), f.table_id, f.field_id" % STALE_SQL, (base,))]
        scope = {r["table_id"]: r["decision"] for r in conn.execute("SELECT table_id, decision FROM table_scope WHERE base_id=?", (base,))}
    rows = [r for r in rows if not r["stale"] and (only is None or r["table_id"] == only)]
    if only and not rows:
        raise AppError("That table is not in this base.", 404)
    tables = {}
    for r in rows:
        t = tables.setdefault(r["table_id"], {"table_id": r["table_id"], "table_name": r["table_name"], "fields": []})
        t["fields"].append(r)
    out, skipped = [], []
    for t in tables.values():
        if scope.get(t["table_id"]) == "out" and only is None:
            continue                                            # out-of-scope tables are not checked (scope is a human decision)
        sel = [f for f in t["fields"] if f["data_type"] in selectvalues.SELECT_TYPES]
        if not sel:
            continue
        choices = {}
        for f in sel:
            try:
                choices[f["field_id"]] = json.loads(f["choices_json"]) if f["choices_json"] else []
            except ValueError:
                choices[f["field_id"]] = []
        try:
            doc = _load_extract_doc(base, t["table_id"], t["table_name"])
        except AppError as e:
            skipped.append({"table_id": t["table_id"], "table_name": t["table_name"], "reason": str(e)})
            continue
        in_file = {f.get("field_id") for f in doc.get("fields") or [] if isinstance(f, dict)}
        fields = [{"field_id": f["field_id"], "field_name": f["field_name"], "data_type": f["data_type"]} for f in sel if not in_file or f["field_id"] in in_file]
        notes = ["\"%s\" is not in the saved file (added after it was captured), so it is not checked." % f["field_name"] for f in sel
                 if in_file and f["field_id"] not in in_file]
        res = selectvalues.table_report([r for r in doc["records"] if isinstance(r, dict)], fields, choices)
        out.append({"table_id": t["table_id"], "table_name": t["table_name"], "captured_at": doc.get("captured_at"), "record_count": len(doc["records"]),
                    "scope": scope.get(t["table_id"]) or "undecided", "notes": notes, "fields": res})
    totals = {"fields": sum(len(t["fields"]) for t in out), "fields_with_unmatched": sum(1 for t in out for f in t["fields"] if f["unmatched_values"]),
              "unmatched_values": sum(f["unmatched_values"] for t in out for f in t["fields"]),
              "unmatched_records": sum(f["unmatched_records"] for t in out for f in t["fields"]),
              "near_matches": sum(f["near_matches"] for t in out for f in t["fields"]),
              "tables_not_checked": len(skipped)}
    return {"base_id": base, "tables": out, "not_checked": skipped, "totals": totals}


def api_names_compare(body):
    """Compare the values of 2 to 8 fields of one table (duplicate-group members) from the saved record file. Returns counts and record IDs only:
    the file is read into memory, compared and discarded; no value reaches the response, the database or a log."""
    base = _names_base(body)
    ids = []
    for x in body.get("field_ids") if isinstance(body.get("field_ids"), list) else []:
        if str(x) not in ids:
            ids.append(str(x))
    if not 2 <= len(ids) <= names_compare.MAX_FIELDS:
        raise AppError("Choose between 2 and %d fields to compare." % names_compare.MAX_FIELDS)
    with db() as conn:
        rows = {r["field_id"]: dict(r) for r in conn.execute(
            "SELECT field_id, table_id, table_name, field_name, data_type, row_count FROM airtable_fields WHERE base_id=? AND field_id IN (%s)" % ",".join("?" * len(ids)), [base] + ids)}
    if len(rows) != len(ids):
        raise AppError("One of those fields is not in this base.", 404)
    tables = {r["table_id"] for r in rows.values()}
    if len(tables) != 1:
        raise AppError("Only fields of the same table can be compared.")
    tid = tables.pop()
    tname = rows[ids[0]]["table_name"]
    doc = _load_extract_doc(base, tid, tname)
    in_file = {f.get("field_id") for f in doc.get("fields") or [] if isinstance(f, dict)}
    fields = [{"field_id": i, "field_name": rows[i]["field_name"], "data_type": rows[i]["data_type"]} for i in ids]
    res = names_compare.compare_group([r for r in doc["records"] if isinstance(r, dict)], fields)
    notes = []
    pc = rows[ids[0]]["row_count"]
    if pc and pc != len(doc["records"]):
        notes.append("The saved file has %d records but the last profile counted %d, so the file may be out of date." % (len(doc["records"]), pc))
    for i in ids:
        if in_file and i not in in_file:
            notes.append("\"%s\" is not in the saved file (it may have been added after the file was captured), so it looks empty." % rows[i]["field_name"])
    out = {"table_id": tid, "table_name": tname, "captured_at": doc.get("captured_at"), "record_count": len(doc["records"]), "notes": notes}
    out.update(res)
    return out


def api_names_groups_create(body):
    """Consolidate several fields of one table into one (survivor, merged members, conflict rule, reason). Reversible."""
    with db() as conn:
        base = _names_base(body)
        r = _names(names_store.create_group, conn, base, body.get("actor"), body.get("survivor_id"), body.get("field_ids"), body.get("conflict_rule"), body.get("reason"))
        return dict(r, review=_names(names_store.review, conn, base))


def api_names_groups_dissolve(body):
    with db() as conn:
        base = _names_base(body)
        r = _names(names_store.dissolve_group, conn, base, body.get("actor"), body.get("group_id"), body.get("reason"))
        return dict(r, review=_names(names_store.review, conn, base))


def api_names_import_template(_q=None):
    """The import template: the header and one obvious dummy row (the importer skips it). No database is needed."""
    return (names_io.template_csv().encode("utf-8"), "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="field-names-and-types-template.csv"'})


def api_names_export(q):
    """The field names and data types already held, in the template's format, for repair in Excel and re-import."""
    base = _names_base(q)
    with db() as conn:
        rev = _names(names_store.review, conn, base, gate=False)   # the export must not be empty just because tables are not approved yet
    return (names_io.export_csv(rev["fields"]).encode("utf-8"), "text/csv; charset=utf-8",
            {"Content-Disposition": 'attachment; filename="field-names-and-types_%s_%s.csv"' % (base, _stamp())})


def api_names_import(body):
    with db() as conn:
        base = _names_base(body)
        r = _names(names_store.import_names, conn, base, body.get("actor"), csv_base64=body.get("csv_base64"))
        return dict(r, review=_names(names_store.review, conn, base))


def _names_base_label(base_id):
    for b in (load_config()[0].get("bases") or []):
        if b.get("baseId") == base_id and b.get("name"):
            return "%s - %s" % (b["name"], base_id)
    return base_id


def _names_report_text(q):
    base = _names_base(q)
    with db() as conn:
        return scrub(_names(names_store.report_html, conn, base, _names_base_label(base), REPORT_CSS + names_report.EXTRA_CSS)), base


def api_names_report_html(q):
    """The field and table name review as a self-contained HTML report (preview in the page, or download=1)."""
    text, base = _names_report_text(q)
    headers = {}
    if (q.get("download") or [""])[0]:
        headers["Content-Disposition"] = 'attachment; filename="field-name-review_%s_%s.html"' % (base, _stamp())
    return (text.encode("utf-8"), "text/html; charset=utf-8", headers)


def api_names_report_mhtml(q):
    text, base = _names_report_text(q)
    return (to_mhtml(text, "Field name review: %s" % base), "application/x-mimearchive",
            {"Content-Disposition": 'attachment; filename="field-name-review_%s_%s.mhtml"' % (base, _stamp())})


def api_names_report(q):
    """One CSV (or the summary or rules document) from the saved names, or all of them as a zip."""
    with db() as conn:
        files = _names(names_store.report_files, conn, _names_base(q))
    which = (q.get("file") or ["all"])[0]
    if which == "all":
        return (names_store.report_zip(files), "application/zip", {"Content-Disposition": 'attachment; filename="field_name_review_%s.zip"' % _stamp()})
    if which not in NAMES_FILES:
        raise AppError("Unknown report file.", 404)
    ctype = "text/csv; charset=utf-8" if which.endswith(".csv") else "text/plain; charset=utf-8"
    data = files[which].encode("utf-8-sig") if which.endswith(".csv") else files[which].encode("utf-8")
    return (data, ctype, {"Content-Disposition": 'attachment; filename="%s"' % which})


# --------------------------------------------------------------------------
# Load a table (Stage 4): ONE table into Workfront Planning, step by step. The steps are in tableload.py (the same code loader.py runs); this is only the HTTP and job layer.
# The Workfront settings are read from config.json on every call by loadconfig and never reach a response: every payload and message below passes through _lt_out(), which
# removes each configured secret from the text as a last line of defence. Record values are never read here: a result holds IDs, schema names, counts and scrubbed reasons.
# --------------------------------------------------------------------------
LT_GATE = {"structure": "can_structure", "records": "can_records", "links": "can_links", "reset": "can_reset"}


def _lt_secrets():
    try:
        return loadconfig.secret_values(loadconfig.read_config(CONFIG_PATH))
    except loadconfig.ConfigError:
        return set()


def _lt_out(payload):
    secrets = _lt_secrets()
    return json.loads(loadconfig.redact(json.dumps(payload), secrets)) if secrets else payload


def _lt_call(fn_, *a, **k):
    """Run a tableload function and turn its LoadError (or a reset refusal) into the app's AppError, with every secret removed from the message."""
    try:
        return fn_(*a, **k)
    except (tableload.LoadError, loadreset.ResetError, tablereset.TableResetError) as e:
        raise AppError(loadconfig.redact(getattr(e, "message", str(e)), _lt_secrets()), getattr(e, "status", 409))


def _lt_args(body):
    base = _names_base(body)
    table = str(body.get("table_id") or "").strip()
    if not ID_SAFE_RE.match(table):
        raise AppError("Choose a table first.")
    stage = loadconfig.planning_stage(body.get("stage") or "dev")
    return base, table, stage


def _planning_stage_menu(out, data):
    """Fill out["stages"] (the stages defined in config.json with a usable token and Workspace ID, in the order dev, uat, production), out["stage_info"] ({stage: {workspace_id,
    label}}, label = the name config.json uses, e.g. "test" for uat) and out["stage_problems"]. Only Workspace IDs and names: never a token."""
    labels = loadconfig.planning_labels(data)
    for st in loadconfig.planning_blocks(data):
        c = loadconfig.credentials(data, "planning", st)
        if c is not None and c.workspace_id:
            out["stages"].append(st)
            out["stage_info"][st] = {"workspace_id": c.workspace_id, "label": labels.get(st, st)}
    out["stage_problems"] = loadconfig.planning_problems(data)
    return out


NO_STAGE = ("No Planning stage is configured in config.json (section workfront.planning: one block each for dev, test (or uat) and prod (or production), with base_url, "
            "bearer_token and workspace_id).")


def api_loadtable_setup(q):
    """What the page needs before a table is chosen: whether Planning is configured (yes or no, never a secret), the Workspace ID to show, the stages, the typed reset phrases and
    the in-scope tables for the base."""
    out = {"configured": False, "problem": None, "stages": [], "stage_info": {}, "stage_problems": [], "phrases": {s: loadreset.phrase(s) for s in loadrun.PLANNING_STAGES}, "production_phrase": loadrun.PRODUCTION_PHRASE, "tables": []}
    try:                                      # the stages are the ones the user defined in config.json (workfront.planning); only their Workspace IDs are shown, never a token
        data = loadconfig.read_config(CONFIG_PATH)
        _planning_stage_menu(out, data)
        out["configured"] = bool(out["stages"])
        if not out["configured"]:
            out["problem"] = " ".join(out["stage_problems"] + [NO_STAGE])
    except loadconfig.ConfigError as e:
        out["problem"] = str(e)
    base = (q.get("base_id") or [""])[0]
    if base:
        try:
            with db() as conn:
                out["tables"] = _lt_call(tableload.table_choices, conn, _names_base(q))
        except AppError as e:                          # a base that is not in the database yet must not hide the Workspace ID and the settings
            out["tables_problem"] = e.message
    return _lt_out(out)


def api_loadtable_check(body):
    """Step 1, and the state and gate of every later step (read-only: nothing is sent, nothing is written)."""
    base, table, stage = _lt_args(body)
    ctx = _lt_call(tableload.planning_context, CONFIG_PATH, stage, False)
    with db() as conn:
        return _lt_out(_lt_call(tableload.check_table, conn, base, table, ctx, extract_dir()))


def api_loadtable_workspace(body):
    """Prove the chosen stage's token and Workspace ID with one read of the Workspace, and return its name. A failure says which value in config.json to change."""
    stage = loadconfig.planning_stage(body.get("stage") or "dev")
    ctx = _lt_call(tableload.planning_context, CONFIG_PATH, stage, False)
    tr = _lt_call(tableload.transport, ctx)
    return _lt_out(tableload.workspace_status(ctx, tr))


def api_loadtable_mapping(body):
    base, table, stage = _lt_args(body)
    ctx = _lt_call(tableload.planning_context, CONFIG_PATH, stage, False)
    with db() as conn:
        return _lt_out(_lt_call(tableload.mapping, conn, base, table, ctx))


def api_loadtable_verify(body):
    """Step 5: the record counts side by side. One read of Workfront (a single page, values dropped at once)."""
    base, table, stage = _lt_args(body)
    ctx = _lt_call(tableload.planning_context, CONFIG_PATH, stage, False)
    tr = _lt_call(tableload.transport, ctx)
    with db() as conn:
        return _lt_out(_lt_call(tableload.verify, conn, base, table, ctx, tr, extract_dir()))


class LoadJob:
    """One background step of the Load a table page (the same shape as the profiling Job: status, cancel flag, progress, result)."""
    def __init__(self, step, send, base, table_id, stage, ws, db_path):
        self.id = str(int(time.time() * 1000))
        self.step, self.send, self.base, self.table_id, self.stage, self.ws, self.db_path = step, send, base, table_id, stage, ws, db_path
        self.status, self.error, self.result, self.progress = "running", None, None, {}
        self.started_at, self.finished_at = utc_now(), None
        self.cancel = threading.Event()
        self.confirm = None

    def set_progress(self, p):
        self.progress = dict(p)


LOADJOB = {"current": None}
_loadjob_lock = threading.Lock()


def _run_load_job(job):
    secrets = _lt_secrets()
    try:
        ctx = tableload.planning_context(CONFIG_PATH, job.stage, job.send, job.confirm)
        tr = tableload.transport(ctx)
        stop = job.cancel.is_set
        with db(job.db_path) as conn:
            if job.step == "structure":
                res = tableload.step_structure(conn, job.base, job.table_id, ctx, tr, job.send, stop, job.set_progress)
            elif job.step == "records":
                res = tableload.step_records(conn, job.base, job.table_id, ctx, tr, job.send, extract_dir(), stop, job.set_progress)
            elif job.step == "links":
                res = tableload.step_links(conn, job.base, job.table_id, ctx, tr, job.send, extract_dir(), stop, job.set_progress)
            else:
                res = tableload.step_reset(conn, job.base, job.table_id, ctx, tr, job.send, stop, job.set_progress)
        job.result = _lt_out(res)
        job.status = "cancelled" if res.get("cancelled") else "done"
    except tableload.LoadError as e:
        job.status, job.error = "failed", loadconfig.redact(e.message, secrets)
    except Exception as e:
        job.status, job.error = "failed", "Unexpected error: " + loadconfig.redact(loadrun.scrub(e), secrets)
        print(loadconfig.redact(scrub(traceback.format_exc()), secrets), file=sys.stderr)
    finally:
        job.finished_at = utc_now()


def api_loadtable_start(body):
    """Start one step as a background job. Every step is refused unless the one before is done (read from the database). A real send also needs the confirmation the page
    collects: the table, the stage and the Workspace ID, exactly as shown; a reset needs the typed phrase too. Nothing runs without this call."""
    base, table, stage = _lt_args(body)
    step = str(body.get("step") or "")
    if step not in LT_GATE:
        raise AppError("Unknown step.")
    send = body.get("send") is True
    confirm = None
    if send and stage == "production":          # a real send to the production stage needs a typed phrase on top of the confirmation
        want = loadreset.phrase(stage) if step == "reset" else loadrun.PRODUCTION_PHRASE
        if body.get("phrase") != want:
            raise AppError("Sending to the production stage needs the exact phrase: %s" % want)
        confirm = loadrun.PRODUCTION_PHRASE
    ctx = _lt_call(tableload.planning_context, CONFIG_PATH, stage, send, confirm)
    with db() as conn:
        st = _lt_call(tableload.check_table, conn, base, table, ctx, extract_dir())
    _lt_call(tableload.need, st["gates"], LT_GATE[step], tableload.GATE_MESSAGE[LT_GATE[step]])
    if step in ("records",) and not st["steps"]["records"]["file_exists"]:
        raise AppError(st["steps"]["records"]["file_note"] or "There is no saved record file for this table.", 409)
    if send:
        conf = body.get("confirm")
        if not (isinstance(conf, dict) and conf.get("table_id") == table and conf.get("stage") == stage and str(conf.get("workspace_id")) == ctx.ws):
            raise AppError("Confirm the table, the stage and the Workspace ID exactly as shown before anything is sent.")
        if step == "reset" and body.get("phrase") != loadreset.phrase(stage):
            raise AppError("A reset deletes records and cannot be undone. Type the exact phrase: %s" % loadreset.phrase(stage))
    if send:
        _ra_refuse_if_running()
    with _loadjob_lock:
        cur = LOADJOB["current"]
        if cur and cur.status == "running":
            raise AppError("A load step is already running (%s, table %s). Wait for it to finish or cancel it." % (cur.step, cur.table_id), 409)
        job = LoadJob(step, send, base, table, stage, ctx.ws, STATE["db_path"])
        job.confirm = confirm
        LOADJOB["current"] = job
    threading.Thread(target=_run_load_job, args=(job,), daemon=True).start()
    return {"started": True, "job_id": job.id, "step": step, "send": send}


def api_loadtable_status(_q=None):
    job = LOADJOB["current"]
    if not job:
        return {"job": None}
    return _lt_out({"job": {"id": job.id, "step": job.step, "send": job.send, "base_id": job.base, "table_id": job.table_id, "stage": job.stage, "workspace_id": job.ws, "status": job.status,
                            "error": job.error, "started_at": job.started_at, "finished_at": job.finished_at, "progress": job.progress, "result": job.result}})


def api_loadtable_cancel(_body=None):
    job = LOADJOB["current"]
    if not job or job.status != "running":
        raise AppError("No load step is running.")
    job.cancel.set()
    return {"cancelling": True}


# --------------------------------------------------------------------------
# Emergency mode: ONE table into the Workspace of the chosen Planning stage of config.json in one click (src/emergency.py does the work; this is the HTTP and job layer). The Workspace comes from
# config.json only. A result holds field names, IDs, counts and short scrubbed reasons: never a record value and never a token. Two MHTML reports and a CSV are written to
# out/emergency/ and served back by name only.
# --------------------------------------------------------------------------
EMERGENCY_FILE_RE = re.compile(r"^[A-Za-z0-9_-]+\.(csv|mhtml)$")


def emergency_out_dir():
    return os.path.join(BASE_DIR, "out", "emergency")


def _em_stage(src):
    """The Planning stage a Git-R-Done or Re-key request names (field "stage" of a body or a query), as stored ("prod" -> "production"); dev when none is given."""
    v = src.get("stage")
    if isinstance(v, list):
        v = v[0] if v else ""
    return loadconfig.planning_stage(v or emergency.STAGE)


def _em_context(send, stage=emergency.STAGE, production_phrase=None, delete=False):
    """The settings of the chosen Planning stage. A real send to the production stage needs a typed phrase on top of the table and Workspace confirmation:
    CREATE IN PRODUCTION, or DELETE RECORDS IN PRODUCTION for a reset or forget (`delete`). Raises AppError with a plain message and no secret."""
    confirm = None
    if send and stage == "production":
        want = loadreset.phrase(stage) if delete else loadrun.PRODUCTION_PHRASE
        if production_phrase != want:
            raise AppError("Sending to the production stage needs the exact phrase: %s" % want)
        confirm = loadrun.PRODUCTION_PHRASE
    try:
        return tableload.planning_context(CONFIG_PATH, stage, send, confirm)
    except tableload.LoadError as e:
        raise AppError(loadconfig.redact(e.message, _lt_secrets()), e.status)


def _em_stage_setup(out, q):
    """The stage menu and the chosen stage (the one the query names, else dev, else the first defined) with its Workspace ID. Never a token."""
    out.update(configured=False, problem=None, stages=[], stage_info={}, stage_problems=[], stage=emergency.STAGE, workspace_id="", production_phrase=loadrun.PRODUCTION_PHRASE,
               reset_phrase=loadreset.phrase("production"))
    try:
        _planning_stage_menu(out, loadconfig.read_config(CONFIG_PATH))
    except loadconfig.ConfigError as e:
        out["problem"] = str(e)
        return out
    asked = (q.get("stage") or [""])[0]
    stage = loadconfig.planning_stage(asked) if asked else (emergency.STAGE if emergency.STAGE in out["stages"] else (out["stages"] or [emergency.STAGE])[0])
    out["stage"] = stage
    if stage in out["stage_info"]:
        out.update(configured=True, workspace_id=out["stage_info"][stage]["workspace_id"])
    elif not out["stages"]:
        out["problem"] = " ".join(out["stage_problems"] + [NO_STAGE])
    else:
        out["problem"] = " ".join(out["stage_problems"] + ["The Planning stage %s is not configured in config.json (section workfront.planning, with base_url, bearer_token and "
                                                           "workspace_id). Configured: %s." % (stage, ", ".join(out["stages"]))])
    return out


def api_emergency_setup(q):
    out = _em_stage_setup({"tables": []}, q)
    stage = out["stage"]
    if (q.get("base_id") or [""])[0]:
        try:
            with db() as conn:
                tables = _lt_call(tableload.table_choices, conn, _names_base(q))
                order = {r["table_id"]: r["load_order_sequence"] for r in conn.execute("SELECT table_id, load_order_sequence FROM dependency_matrix")}
                loaded = set()
                if out["workspace_id"]:
                    loaded = {r["table_id"] for r in conn.execute(
                        "SELECT table_id FROM load_id_map WHERE system='planning' AND kind='record_type' AND status='created' AND workfront_id IS NOT NULL "
                        "AND environment=? AND workspace_key=? AND base_id=?", (stage, out["workspace_id"], _names_base(q)))}
                for t in tables:
                    t["load_order"] = order.get(t["table_id"])
                    t["loaded"] = t["table_id"] in loaded
                # Load order first (tables without one go last, by name); the page prefixes each with [#n].
                tables.sort(key=lambda t: (t["load_order"] is None, t["load_order"] or 0, t["name"].lower(), t["table_id"]))
                # State and order (owner, 24 November 2026): green (done) = nothing more to do, yellow (again) = run but another pass is needed, and a yellow table moves to just after the last
                # later table its links point to (5, 8, 6 becomes 8, 6, 5). Nothing is sent; this reads the schema and the ID map.
                ids = [t["table_id"] for t in tables]
                for n, t in enumerate(tables, 1):
                    t.update(state="new", state_reasons=[], waits_on=[], original_position=n)
                if out["workspace_id"]:
                    states = emergency_links.table_states(conn, _names_base(q), stage, out["workspace_id"], ids)
                    by = {t["table_id"]: t for t in tables}
                    for tid, st in states.items():
                        by[tid].update(state=st["state"], state_reasons=st["reasons"], waits_on=[by[x]["airtable_name"] for x in st["waits_on"]])
                    new_ids = emergency_links.visit_order(ids, {i for i, st in states.items() if st["state"] == "again"}, {i: st["waits_on"] for i, st in states.items()})
                    tables = [by[i] for i in new_ids]
                for n, t in enumerate(tables, 1):
                    t["position"] = n
                out["tables"] = tables
        except AppError as e:
            out["tables_problem"] = e.message
    return _lt_out(out)


class EmergencyJob:
    """One background job of the Git-R-Done page: kind "run" is the table load, kind "links" is the links pass (send False = a dry run that sends nothing)."""
    def __init__(self, base, table_id, ws, db_path, kind="run", send=True, stage=emergency.STAGE, production_phrase=None):
        self.id = str(int(time.time() * 1000))
        self.base, self.table_id, self.ws, self.db_path, self.kind, self.send = base, table_id, ws, db_path, kind, send
        self.stage, self.production_phrase = stage, production_phrase          # the phrase is the typed confirmation, not a secret
        self.status, self.error, self.result, self.progress, self.files = "running", None, None, {}, None
        self.responses, self.responses_problem = None, None          # the server responses report of this job, written as it ends (serverresponses.py)
        self.started_at, self.finished_at = utc_now(), None
        self.cancel = threading.Event()

    def set_progress(self, p):
        self.progress = dict(p)


EMJOB = {"current": None}
_emjob_lock = threading.Lock()
DIAG = {}          # (base, table, stage, Workspace) -> what the last Go run of that table left for diagnosing its failed records (recorddiagnose.py); in memory only
LINKDIAG = {}      # the same key -> what the last real links run of that table left for diagnosing its failed links (linkdiagnose.py); in memory only


def _em_fetch_doc(job):
    """Re-read one table from Airtable (only when its saved file is missing). Every page goes through api_call, so it is logged; the records stay in memory."""
    def fetch(base_id, table_id):
        path = "/v0/%s/%s" % (quote(base_id, safe=""), quote(table_id, safe=""))
        records, offset = [], None
        while True:
            q = {"pageSize": PAGE_SIZE, "returnFieldsByFieldId": "true"}
            if offset:
                q["offset"] = offset
            body = api_call(purpose="emergency_reread", path=path, query=q, base_id=base_id, table_id=table_id, cancel=job.cancel, records_key="records")
            records.extend(r for r in (body.get("records") or []) if isinstance(r, dict))
            offset = body.get("offset")
            if not offset:
                break
        return {"format": recordload.DOC_FORMAT, "table_id": table_id, "records": records}
    return fetch


def _run_links_job(job, ctx, tr, secrets):
    """The links pass for one table (emergency_links.py): reports are written for a real send only; a dry run just answers."""
    ws_name = (tableload.workspace_status(ctx, tr) or {}).get("name") or "" if job.send else ""
    cfg, _problem = load_config()
    base_name = next((b.get("name") for b in cfg["bases"] if b.get("baseId") == job.base), "") or ""
    calls = emergency.CallLog()
    tr.http.recorder = calls
    keep = {}
    if job.send:
        LINKDIAG.pop((job.base, job.table_id, ctx.stage, ctx.ws), None)
    with db(job.db_path) as conn:
        res = emergency_links.run_links(conn, job.base, job.table_id, ctx, tr, extract_dir(), calls, send=job.send, progress=job.set_progress, should_stop=job.cancel.is_set, keep=keep)
    if job.send and keep.get("failures"):
        keep["failures"] = linkdiagnose.failed_list(keep["failures"])
        LINKDIAG[(job.base, job.table_id, ctx.stage, ctx.ws)] = keep
    res["workspace_name"], res["base_name"] = ws_name, base_name
    redact = lambda t: scrub(loadconfig.redact(t, secrets))
    if job.send:
        job.files = emergency_report.write_links_reports(res, emergency_out_dir(), to_mhtml, REPORT_CSS, redact)
    slim = {k: v for k, v in res.items() if k not in ("calls",)}
    slim["files"] = job.files
    job.result = _lt_out(slim)
    job.status = "cancelled" if res.get("cancelled") else "done"


def _run_emergency_job(job):
    secrets = _lt_secrets()
    capture, about = None, {"key": None, "names": {}, "record": None}
    try:
        ctx = _em_context(job.send, job.stage, job.production_phrase, delete=job.kind == "flush")
        tr = tableload.transport(ctx)
        if job.kind in ("run", "diagnose") and ctx.stage in serverresponses.ALLOWED_STAGES:
            capture = serverresponses.Capture(utc_now)          # failed replies, word for word, in memory until this job ends
            tr.http.capture = capture
        if job.kind == "links":
            _run_links_job(job, ctx, tr, secrets)
            return
        if job.kind == "linkdiagnose":
            _run_linkdiagnose_job(job, ctx, tr, secrets)
            return
        if job.kind == "prune":
            _run_prune_job(job, ctx, tr, secrets)
            return
        if job.kind == "diagnose":
            _run_diagnose_job(job, ctx, tr, secrets, about)
            return
        if job.kind == "flush":
            with db(job.db_path) as conn:
                res = tableflush.flush(conn, job.base, job.table_id, ctx.stage, ctx.ws, tr, True, extract_dir(), should_stop=job.cancel.is_set,
                                       progress=lambda p: job.set_progress(dict(p, phase="flush")))
            res.update(stage=ctx.stage, workspace_id=ctx.ws)
            job.result = _lt_out(res)
            job.status = "cancelled" if (res.get("wipe") or {}).get("cancelled") else "done"
            return
        ws_name = (tableload.workspace_status(ctx, tr) or {}).get("name") or ""            # one read of the Workspace, before the run's calls are recorded
        cfg, _problem = load_config()
        base_name = next((b.get("name") for b in cfg["bases"] if b.get("baseId") == job.base), "") or ""
        calls = emergency.CallLog()
        tr.http.recorder = calls
        keep = {}
        DIAG.pop((job.base, job.table_id, ctx.stage, ctx.ws), None)
        with db(job.db_path) as conn:
            res = emergency.run_table(conn, job.base, job.table_id, ctx, tr, extract_dir(), calls, fetch_doc=_em_fetch_doc(job), progress=job.set_progress, should_stop=job.cancel.is_set, keep=keep)
            if keep:
                DIAG[(job.base, job.table_id, ctx.stage, ctx.ws)] = keep
            res["workspace_name"], res["base_name"] = ws_name, base_name
            about.update(key=(res.get("prepare") or {}).get("field_id"),
                         names={f["planning_field_id"]: f.get("final_name") or f.get("field_name") for f in res["fields"] if f.get("planning_field_id")})
            if about["key"]:
                about["names"][about["key"]] = emergency.PK_NAME
            airtable_rows = []
            if res.get("reread"):
                airtable_rows = [dict(r) for r in conn.execute("SELECT * FROM api_call_log WHERE purpose='emergency_reread' AND base_id=? AND table_id=? AND timestamp>=? ORDER BY call_id",
                                                               (job.base, job.table_id, job.started_at))]
        redact = lambda t: scrub(loadconfig.redact(t, secrets))
        job.files = emergency_report.write_reports(res, emergency_out_dir(), to_mhtml, REPORT_CSS, airtable_rows, redact)
        slim = {k: v for k, v in res.items() if k not in ("calls",)}
        slim["call_count"] = len(res["calls"])
        slim["files"] = job.files
        job.result = _lt_out(slim)
        job.status = "cancelled" if res.get("cancelled") else "done"
    except (AppError, emergency.EmergencyError, loadreset.ResetError, recorddiagnose.DiagnoseError, recordmap.RecordMapError) as e:
        job.status, job.error = "failed", loadconfig.redact(getattr(e, "message", str(e)), secrets)
    except Cancelled:
        job.status = "cancelled"
    except Exception as e:
        job.status, job.error = "failed", "Unexpected error: " + loadconfig.redact(loadrun.scrub(e), secrets)
        print(loadconfig.redact(scrub(traceback.format_exc()), secrets), file=sys.stderr)
    finally:
        try:
            if capture is not None:
                _em_write_responses(job, capture, about, secrets)
        finally:
            job.finished_at = utc_now()


def _em_write_responses(job, capture, about, secrets):
    """The server responses report of one job, written once as the job ends (also after a failure or a cancel) and never again: the replies are only in memory. The status
    answer says "running" until finished_at is set, so the page never sees a finished job before its report is there."""
    head = {"title": "Git-R-Done failed record diagnosis" if job.kind == "diagnose" else "Git-R-Done", "base_id": job.base, "table_id": job.table_id,
            "table_name": job.table_id, "stage": job.stage, "workspace_id": job.ws, "started_at": job.started_at}
    try:
        with db(job.db_path) as conn:
            row = conn.execute("SELECT table_name FROM airtable_tables WHERE base_id=? AND table_id=?", (job.base, job.table_id)).fetchone()
        head["table_name"] = row[0] if row else job.table_id
        name = serverresponses.write(capture, emergency_out_dir(), head, about["key"], about["names"], about["record"], to_mhtml, REPORT_CSS, emergency_report.EXTRA_CSS,
                                     lambda t: scrub(loadconfig.redact(t, secrets)))
    except Exception as e:                      # the job's own outcome stands; say that this report is missing
        job.responses_problem = "The server responses report could not be written (%s)." % type(e).__name__
        name = None
    if name:
        job.responses = name
    if job.error and job.responses:
        job.error += " What the server answered is in out/emergency/%s." % job.responses


def api_emergency_start(body):
    """Start one Go run. The page must send the table and the Workspace ID exactly as shown (the same confirmation the Load a table page asks for). One run at a time."""
    base = _names_base(body)
    table = str(body.get("table_id") or "").strip()
    if not ID_SAFE_RE.match(table):
        raise AppError("Choose a table first.")
    stage, phrase = _em_stage(body), body.get("production_phrase")
    ctx = _em_context(True, stage, phrase)
    conf = body.get("confirm")
    if not (isinstance(conf, dict) and conf.get("table_id") == table and str(conf.get("workspace_id")) == ctx.ws):
        raise AppError("Confirm the table and the Workspace ID exactly as shown before anything is sent.")
    with db() as conn:
        if table not in {t["table_id"] for t in _lt_call(tableload.table_choices, conn, base)}:
            raise AppError("That table is not in this base or is out of scope.", 404)
    _ra_refuse_if_running()
    with _emjob_lock:
        cur = EMJOB["current"]
        if cur and cur.status == "running":
            raise AppError("A Git-R-Done run is already going (table %s). Wait for it or cancel it." % cur.table_id, 409)
        if RKJOB["current"] and RKJOB["current"].status == "running":
            raise AppError("A re-key step is going. Wait for it or cancel it first.", 409)
        job = EmergencyJob(base, table, ctx.ws, STATE["db_path"], stage=ctx.stage, production_phrase=phrase)
        EMJOB["current"] = job
    threading.Thread(target=_run_emergency_job, args=(job,), daemon=True).start()
    return {"started": True, "job_id": job.id}


def api_emergency_links(body):
    """Start the links pass for one table (the second visit): create the reference fields and set the links, or with send false only count what it would do (nothing is sent).
    A real send needs the same confirmation as a Go run. One job at a time, shared with Go and Reset."""
    base = _names_base(body)
    table = str(body.get("table_id") or "").strip()
    if not ID_SAFE_RE.match(table):
        raise AppError("Choose a table first.")
    send = body.get("send") is True
    stage, phrase = _em_stage(body), body.get("production_phrase")
    ctx = _em_context(send, stage, phrase)
    if send:
        conf = body.get("confirm")
        if not (isinstance(conf, dict) and conf.get("table_id") == table and str(conf.get("workspace_id")) == ctx.ws):
            raise AppError("Confirm the table and the Workspace ID exactly as shown before anything is sent.")
    with db() as conn:
        if table not in {t["table_id"] for t in _lt_call(tableload.table_choices, conn, base)}:
            raise AppError("That table is not in this base or is out of scope.", 404)
        if not conn.execute("SELECT 1 FROM load_id_map WHERE system='planning' AND kind='record_type' AND status='created' AND workfront_id IS NOT NULL AND environment=? AND workspace_key=? AND table_id=?",
                            (ctx.stage, ctx.ws, table)).fetchone():
            raise AppError("This table is not in Planning yet (%s Workspace %s). Run it with Go first." % (ctx.stage, ctx.ws), 409)
    _ra_refuse_if_running()
    with _emjob_lock:
        cur = EMJOB["current"]
        if cur and cur.status == "running":
            raise AppError("A Git-R-Done run is already going (table %s). Wait for it or cancel it." % cur.table_id, 409)
        if send and RKJOB["current"] and RKJOB["current"].status == "running":
            raise AppError("A re-key step is going. Wait for it or cancel it first.", 409)
        job = EmergencyJob(base, table, ctx.ws, STATE["db_path"], kind="links", send=send, stage=ctx.stage, production_phrase=phrase)
        EMJOB["current"] = job
    threading.Thread(target=_run_emergency_job, args=(job,), daemon=True).start()
    return {"started": True, "job_id": job.id, "dry_run": not send}


def api_emergency_revisit(q):
    """What a second visit to one table would do (reference fields to create, links pending, what each waits on, undecided directions, fields held back). Nothing is sent."""
    base = _names_base(q)
    table = (q.get("table_id") or [""])[0].strip()
    if not ID_SAFE_RE.match(table):
        raise AppError("Choose a table first.")
    ctx = _em_context(False, _em_stage(q))
    with db() as conn:
        try:
            return _lt_out(emergency_links.revisit(conn, base, table, ctx.env.name, ctx.ws))
        except emergency.EmergencyError as e:
            raise AppError(e.message, e.status)


def api_emergency_formulas(q):
    """The calculated-field pre-check for one table: what a Go run would build, hold back or store as text, which other tables to run first and in what order. Nothing is sent."""
    base = _names_base(q)
    table = (q.get("table_id") or [""])[0].strip()
    if not ID_SAFE_RE.match(table):
        raise AppError("Choose a table first.")
    ctx = _em_context(False, _em_stage(q))
    with db() as conn:
        try:
            return _lt_out(emergency.formula_precheck(conn, base, table, ctx.env.name, ctx.ws))
        except emergency.EmergencyError as e:
            raise AppError(e.message, e.status)


def api_emergency_status(_q=None):
    job = EMJOB["current"]
    if not job:
        return {"job": None}
    return _lt_out({"job": {"id": job.id, "kind": job.kind, "dry_run": not job.send, "base_id": job.base, "table_id": job.table_id, "stage": job.stage, "workspace_id": job.ws, "status": job.status if job.finished_at else "running", "error": job.error,
                            "responses_file": job.responses, "responses_problem": job.responses_problem, "started_at": job.started_at,
                            "finished_at": job.finished_at, "progress": job.progress, "result": job.result}})


def api_emergency_cancel(_body=None):
    job = EMJOB["current"]
    if not job or job.status != "running":
        raise AppError("No Git-R-Done run is going.")
    job.cancel.set()
    return {"cancelling": True}


def _em_reset_common(body, send):
    """The checks both table resets share: the table (a plain ID) and, for a real send, the confirmation the page collects (the table and the Workspace ID exactly as shown), and no
    run going on either page. Returns (base, table, ctx)."""
    base = _names_base(body)
    table = str(body.get("table_id") or "").strip()
    if not ID_SAFE_RE.match(table):
        raise AppError("Choose a table first.")
    ctx = _em_context(send, _em_stage(body), body.get("production_phrase"), delete=True)
    if send:
        conf = body.get("confirm")
        if not (isinstance(conf, dict) and conf.get("table_id") == table and str(conf.get("workspace_id")) == ctx.ws):
            raise AppError("Confirm the table and the Workspace ID exactly as shown before anything is sent.")
        for cur, what in ((EMJOB["current"], "A Git-R-Done run"), (LOADJOB["current"], "A Load a table step")):
            if cur and cur.status == "running":
                raise AppError("%s is going (table %s). Wait for it or cancel it before resetting." % (what, cur.table_id), 409)
        _ra_refuse_if_running()
    return base, table, ctx


def api_emergency_reset(body):
    """Reset one table in the chosen stage's Workspace so Git-R-Done can build it again: with send false, this tool's own counts only (nothing is sent, nothing is written); with send true, try
    to delete the table's record type in Workfront and, only when it is gone, forget the IDs held for the table. A refusal from Workfront is an ordinary answer (attempt.deleted false,
    nothing forgotten). Not gated by the Load a table steps: it needs only a table that this tool holds something for. See tablereset.py."""
    send = body.get("send") is True
    base, table, ctx = _em_reset_common(body, send)
    with db() as conn:
        tr = _lt_call(tableload.transport, ctx) if send else None
        res = _lt_call(tablereset.reset, conn, base, table, ctx.stage, ctx.ws, tr, send)
    res.update(dry_run=not send, workspace_id=ctx.ws, stage=ctx.stage)
    return _lt_out(res)


def api_emergency_flush(body):
    """Flush one table's RECORDS in the chosen stage's Workspace, keeping its record type and fields: with send false, this tool's own counts and the tables whose links would be reopened
    (nothing is sent, nothing is written); with send true, a background job deletes the records in Planning and forgets the table's record map (only the records Planning no longer has,
    if the delete stops part way), and reopens the links that pointed at them. The next Go loads the records again. Same confirmation and phrase as Reset table. See tableflush.py."""
    send = body.get("send") is True
    base, table, ctx = _em_reset_common(body, send)
    with db() as conn:
        peek = _lt_call(tableflush.counts, conn, base, table, ctx.stage, ctx.ws)
    if not send:
        peek.update(dry_run=True, workspace_id=ctx.ws, stage=ctx.stage)
        return _lt_out(peek)
    _ra_refuse_if_running()
    with _emjob_lock:
        cur = EMJOB["current"]
        if cur and cur.status == "running":
            raise AppError("A Git-R-Done run is already going (table %s). Wait for it or cancel it." % cur.table_id, 409)
        if RKJOB["current"] and RKJOB["current"].status == "running":
            raise AppError("A re-key step is going. Wait for it or cancel it first.", 409)
        job = EmergencyJob(base, table, ctx.ws, STATE["db_path"], kind="flush", stage=ctx.stage, production_phrase=body.get("production_phrase"))
        EMJOB["current"] = job
    threading.Thread(target=_run_emergency_job, args=(job,), daemon=True).start()
    return {"started": True, "job_id": job.id}


def api_emergency_forget(body):
    """After a refused delete, and only when the person chooses: forget the IDs held for the table in the chosen stage's Workspace without calling Workfront."""
    base, table, ctx = _em_reset_common(body, True)
    with db() as conn:
        res = _lt_call(tablereset.forget_only, conn, base, table, ctx.stage, ctx.ws)
    res.update(workspace_id=ctx.ws, stage=ctx.stage)
    return _lt_out(res)


def api_emergency_failures(q):
    """The records the last Go run of one table (this session) could not load, for the two diagnosis buttons. Airtable record IDs, a short reason and a status only."""
    base = _names_base(q)
    table = (q.get("table_id") or [""])[0].strip()
    if not ID_SAFE_RE.match(table):
        raise AppError("Choose a table first.")
    stage = _em_stage(q)
    out = {"allowed": stage in recorddiagnose.ALLOWED_STAGES, "table_id": table, "stage": stage, "records": []}
    if out["allowed"]:
        ctx = _em_context(False, stage)
        kept = DIAG.get((base, table, stage, ctx.ws))
        if kept:
            out["records"] = [dict(r, status_text=recorddiagnose.STATUS_TEXT[r["status"]], selectable=recorddiagnose.selectable(r)) for r in kept["failures"]]
    return _lt_out(out)


def api_emergency_diagnose(body):
    """Diagnose ONE failed record of the last Go run: mode "alone" sends it by itself; mode "fields" creates it with AirtableRecordId only and sets its fields one at a time.
    Dev and uat only, with the person's name and initials and the usual table and Workspace confirmation. It shares the Git-R-Done job slot."""
    base = _names_base(body)
    table = str(body.get("table_id") or "").strip()
    if not ID_SAFE_RE.match(table):
        raise AppError("Choose a table first.")
    stage = _em_stage(body)
    try:
        recorddiagnose.check_stage(stage)
    except recorddiagnose.DiagnoseError as e:
        raise AppError(e.message, e.status)
    mode, rid = body.get("mode"), str(body.get("record_id") or "")
    if mode not in recorddiagnose.MODES:
        raise AppError("Choose what to do with the record.")
    name, initials = _ra_actor(body)
    ctx = _em_context(True, stage)
    conf = body.get("confirm")
    if not (isinstance(conf, dict) and conf.get("table_id") == table and str(conf.get("workspace_id")) == ctx.ws):
        raise AppError("Confirm the table and the Workspace ID exactly as shown before anything is sent.")
    kept = DIAG.get((base, table, stage, ctx.ws))
    if not kept:
        raise AppError("There is no failed record list for this table in this session. Run Go again: it sends only the records not yet loaded and rebuilds the list.", 409)
    entry = next((r for r in kept["failures"] if r["record_id"] == rid), None)
    if entry is None or not recorddiagnose.selectable(entry):
        raise AppError("Choose a refused record from the list. A record that may already exist in Planning is never sent again.", 409)
    _ra_refuse_if_running()
    with _emjob_lock:
        for cur, what in ((EMJOB["current"], "A Git-R-Done job"), (LOADJOB["current"], "A Load a table step"), (RKJOB["current"], "A re-key step")):
            if cur and cur.status == "running":
                raise AppError("%s is going. Wait for it or cancel it first." % what, 409)
        job = EmergencyJob(base, table, ctx.ws, STATE["db_path"], kind="diagnose", stage=stage)
        job.diagnose = {"kept": kept, "entry": entry, "mode": mode, "actor": (name, initials)}
        EMJOB["current"] = job
    threading.Thread(target=_run_emergency_job, args=(job,), daemon=True).start()
    return {"started": True, "job_id": job.id}


def _run_diagnose_job(job, ctx, tr, secrets, about):
    d = job.diagnose
    about.update(key=next((f["planning_id"] for f in d["kept"]["fields"] if f.get("record_id")), None), record=d["entry"]["record_id"],
                 names={f["planning_id"]: (emergency.PK_NAME if f.get("record_id") else d["kept"]["names"].get(f["field_id"], {}).get("name") or f["field_id"]) for f in d["kept"]["fields"]})
    calls = emergency.CallLog()
    calls.phase = "diagnose"
    tr.http.recorder, tr.http.record_text = calls, False
    update = tr.update_record
    ids = {f["planning_id"]: f["field_id"] for f in d["kept"]["fields"]}

    def tagged(record_id, fields):                      # so each logged call names the field it set
        calls.field_id = ids.get(next(iter(fields)))
        try:
            update(record_id, fields)
        finally:
            calls.field_id = None
    tr.update_record = tagged
    rid, started = d["entry"]["record_id"], utc_now()
    with db(job.db_path) as conn:
        if d["mode"] == "alone":
            res = recorddiagnose.send_alone(conn, d["kept"], rid, tr, extract_dir(), doc_fallback=_em_fetch_doc(job))
        else:
            res = recorddiagnose.field_by_field(conn, d["kept"], rid, tr, extract_dir(), doc_fallback=_em_fetch_doc(job), should_stop=job.cancel.is_set, progress=job.set_progress)
    d["entry"].update(status=res["status"], reason=res["message"])
    res.update(started_at=started, actor_name=d["actor"][0], actor_initials=d["actor"][1])
    redact = lambda t: loadconfig.redact(t, secrets)
    name = recorddiagnose.write_report(res, emergency_out_dir(), to_mhtml, REPORT_CSS, emergency_report.EXTRA_CSS, calls.entries, redact)
    job.result = _lt_out(dict(res, files={"report": name}, call_count=len(calls.entries)))
    job.status = "cancelled" if res["cancelled"] else "done"


def api_emergency_link_failures(q):
    """The records the last links run of one table (this session) could not update, and the link fields their updates carried, for the two link diagnosis buttons. Airtable record IDs,
    field names and IDs, a short reason and a status only."""
    base = _names_base(q)
    table = (q.get("table_id") or [""])[0].strip()
    if not ID_SAFE_RE.match(table):
        raise AppError("Choose a table first.")
    stage = _em_stage(q)
    out = {"allowed": stage in linkdiagnose.ALLOWED_STAGES, "table_id": table, "stage": stage, "records": [], "fields": [], "cap": linkdiagnose.CAP}
    if out["allowed"]:
        ctx = _em_context(False, stage)
        kept = LINKDIAG.get((base, table, stage, ctx.ws))
        if kept:
            out.update(linkdiagnose.public(kept))
    return _lt_out(out)


def api_emergency_link_diagnose(body):
    """Diagnose the failed links of the last links run: mode "field" sends ONE link field to up to 10 failed records; mode "records" sends every link field on its own to up to 10 failed
    records. Dev and uat only, with the person's name and initials and the usual table and Workspace confirmation. It shares the Git-R-Done job slot."""
    base = _names_base(body)
    table = str(body.get("table_id") or "").strip()
    if not ID_SAFE_RE.match(table):
        raise AppError("Choose a table first.")
    stage = _em_stage(body)
    try:
        linkdiagnose.check_stage(stage)
    except linkdiagnose.DiagnoseError as e:
        raise AppError(e.message, e.status)
    mode, field_id = body.get("mode"), str(body.get("field_id") or "")
    if mode not in linkdiagnose.MODES:
        raise AppError("Choose what to test.")
    name, initials = _ra_actor(body)
    ctx = _em_context(True, stage)
    conf = body.get("confirm")
    if not (isinstance(conf, dict) and conf.get("table_id") == table and str(conf.get("workspace_id")) == ctx.ws):
        raise AppError("Confirm the table and the Workspace ID exactly as shown before anything is sent.")
    kept = LINKDIAG.get((base, table, stage, ctx.ws))
    if not kept:
        raise AppError("There is no failed links list for this table in this session. Run Set links for this table again: it sends only the links not yet set and rebuilds the list.", 409)
    open_ids = [x["record_id"] for x in kept["failures"] if linkdiagnose.selectable(x)]
    if not open_ids:
        raise AppError("No refused record is left in the list.", 409)
    if mode == "field" and field_id not in {f["field_id"] for f in linkdiagnose.field_choices(kept["failures"])}:
        raise AppError("Choose one of the link fields in the list.", 409)
    _ra_refuse_if_running()
    with _emjob_lock:
        for cur, what in ((EMJOB["current"], "A Git-R-Done job"), (LOADJOB["current"], "A Load a table step"), (RKJOB["current"], "A re-key step")):
            if cur and cur.status == "running":
                raise AppError("%s is going. Wait for it or cancel it first." % what, 409)
        job = EmergencyJob(base, table, ctx.ws, STATE["db_path"], kind="linkdiagnose", stage=stage)
        job.diagnose = {"kept": kept, "mode": mode, "field_id": field_id, "actor": (name, initials)}
        EMJOB["current"] = job
    threading.Thread(target=_run_emergency_job, args=(job,), daemon=True).start()
    return {"started": True, "job_id": job.id}


def _run_linkdiagnose_job(job, ctx, tr, secrets):
    d = job.diagnose
    calls = emergency.CallLog()
    calls.phase = "diagnose"
    tr.http.recorder, tr.http.record_text = calls, False
    started = utc_now()
    with db(job.db_path) as conn:
        if d["mode"] == "field":
            res = linkdiagnose.test_field(conn, d["kept"], d["field_id"], tr, extract_dir(), doc_fallback=_em_fetch_doc(job), should_stop=job.cancel.is_set, progress=job.set_progress)
        else:
            res = linkdiagnose.test_records(conn, d["kept"], tr, extract_dir(), doc_fallback=_em_fetch_doc(job), should_stop=job.cancel.is_set, progress=job.set_progress)
    linkdiagnose.apply_to_list(d["kept"], res)
    res.update(started_at=started, actor_name=d["actor"][0], actor_initials=d["actor"][1])
    redact = lambda t: loadconfig.redact(t, secrets)
    name = linkdiagnose.write_report(res, emergency_out_dir(), to_mhtml, REPORT_CSS, emergency_report.EXTRA_CSS, calls.entries, redact)
    job.result = _lt_out(dict(res, files={"report": name}, call_count=len(calls.entries)))
    job.status = "cancelled" if res["cancelled"] else "done"


def api_emergency_report(q):
    """One report file of the last runs, by plain name (letters, digits, hyphen, underscore and one of the two extensions); never a path."""
    name = (q.get("file") or [""])[0]
    if not EMERGENCY_FILE_RE.match(name):
        raise AppError("Not a report file name.", 404)
    path = os.path.join(emergency_out_dir(), name)
    if not os.path.isfile(path):
        raise AppError("That report file does not exist (it may have been deleted).", 404)
    with open(path, "rb") as f:
        data = f.read()
    ctype = "text/csv; charset=utf-8" if name.endswith(".csv") else "application/x-mimearchive"
    return (data, ctype, {"Content-Disposition": 'attachment; filename="%s"' % name})


# --------------------------------------------------------------------------
# Prune stale fields (on the Git-R-Done page; src/prunestale.py does the work, this is the HTTP and job layer). Step 1, the audit, sends GETs only and is kept in memory here (and in
# prune_runs when migration 032 is applied); step 3 runs as a Git-R-Done job (kind "prune", the same slot, so Go, links, flush, reset, Re-key and Run everything refuse to start
# while it runs, and status and Cancel are shared). Only dev and uat; the run needs the ledger, the person's name and initials, the sign-off tick and the Workspace ID as shown.
# Names, IDs, types, counts, decisions and error codes reach the browser: never a record value, a token or Planning's error text.
# --------------------------------------------------------------------------
PRUNE_FILE_RE = re.compile(r"^[A-Za-z0-9_-]+\.mhtml$")
PRUNE = {"audits": {}}               # run_id -> the audit the page reviews (the last few only)
PRUNE_KEEP = 5
PRUNE_TABLE = "(Prune stale fields)"


def prune_out_dir():
    return os.path.join(BASE_DIR, "out", "prune")


def _pr_stage(src):
    stage = _em_stage(src)
    try:
        prunestale.check_stage(stage)
    except prunestale.PruneError as e:
        raise AppError(e.message, e.status)
    return stage


def api_prune_setup(q):
    """The stage menu, whether this stage may prune, whether the ledger exists (Run prune is disabled without it, and the page says why). Never a token."""
    out = _em_stage_setup({"allowed_stages": list(prunestale.ALLOWED_STAGES), "stage_refused": None, "ledger_ready": False, "ledger_note": None}, q)
    if out["stage"] not in prunestale.ALLOWED_STAGES:
        out["stage_refused"] = prunestale.PRODUCTION_REFUSED if out["stage"] == "production" else "Prune stale fields runs on dev and uat only."
    if STATE.get("db_path"):
        with db() as conn:
            out["ledger_ready"] = prunestale.ledger_ready(conn)
    out["ledger_note"] = None if out["ledger_ready"] else prunestale.LEDGER_MISSING
    return _lt_out(out)


def api_prune_workspace(body):
    """Prove the stage's token and Workspace with one read (as Run everything does); the page unlocks the audit only on success."""
    stage = _pr_stage(body)
    ctx = _lt_call(tableload.planning_context, CONFIG_PATH, stage, False)
    tr = _lt_call(tableload.transport, ctx)
    return _lt_out(tableload.workspace_status(ctx, tr))


def api_prune_audit(body):
    """Step 1: read-only. One read of each mapped record type and its fields; writes only the audit row of the ledger (when it exists)."""
    base = _names_base(body)
    stage = _pr_stage(body)
    ctx = _em_context(False, stage)
    tr = _lt_call(tableload.transport, ctx)
    with db() as conn:
        try:
            a = prunestale.audit(conn, base, stage, ctx.ws, tr, run_id=prunestale.free_run_id(conn, PRUNE["audits"]))
        except prunestale.PruneError as e:
            raise AppError(e.message, e.status)
        except emergency.EmergencyError as e:
            raise AppError(e.message, e.status)
        stored = prunestale.write_audit(conn, a)
        ready = prunestale.ledger_ready(conn)
    PRUNE["audits"][a["run_id"]] = a
    for old in sorted(PRUNE["audits"])[:-PRUNE_KEEP]:
        PRUNE["audits"].pop(old, None)
    return _lt_out(dict(a, ledger_ready=ready, ledger_written=stored, ledger_note=None if ready else prunestale.LEDGER_MISSING))


def api_prune_run(body):
    """Steps 2 and 3: the owner's decisions and sign-off, then a background job that re-audits, refuses a stale approval, and deletes the approved fields one at a time."""
    base = _names_base(body)
    stage = _pr_stage(body)
    name, initials = _ra_actor(body)
    if body.get("approved") is not True:
        raise AppError("Tick \"I reviewed this list and approve it\" first.")
    ctx = _em_context(True, stage)
    if str(body.get("workspace_id") or "") != ctx.ws:
        raise AppError("Confirm the Workspace ID exactly as shown before anything is sent.")
    a = PRUNE["audits"].get(str(body.get("run_id") or ""))
    if not a or a["base_id"] != base or a["environment"] != stage or a["workspace_id"] != ctx.ws:
        raise AppError("That audit is not open in this session for this base, stage and Workspace. Run the audit again.", 409)
    secrets = _lt_secrets()
    clean = lambda t: scrub(loadconfig.redact(t, secrets)) if t else t
    with db() as conn:
        if not prunestale.ledger_ready(conn):
            raise AppError(prunestale.LEDGER_MISSING, 409)
        if prunestale.already_run(conn, a["run_id"]):
            raise AppError("The audit %s was already used for a run. Run a new audit." % a["run_id"], 409)
        try:
            decisions = prunestale.check_decisions(a, body.get("decisions"), clean)
        except prunestale.PruneError as e:
            raise AppError(e.message, e.status)
    if not any(d["decision"] == "delete" for d in decisions):
        raise AppError("Every proposed field is kept, so there is nothing to delete.")
    if body.get("choices") is not None:                 # the recalculation choices on the page are saved first, with this audit's run ID
        with db() as conn:
            if recalcstore.ready(conn):
                _recalc_save(conn, body, base, stage, ctx.ws, a["run_id"], (name, initials))
    _ra_refuse_if_running()
    with _emjob_lock:
        for cur, what in ((EMJOB["current"], "A Git-R-Done job"), (LOADJOB["current"], "A Load a table step"), (RKJOB["current"], "A re-key step")):
            if cur and cur.status == "running":
                raise AppError("%s is going. Wait for it or cancel it before pruning." % what, 409)
        job = EmergencyJob(base, PRUNE_TABLE, ctx.ws, STATE["db_path"], kind="prune", stage=stage)
        job.prune = {"audit": a, "decisions": decisions, "actor": (name, initials)}
        EMJOB["current"] = job
    threading.Thread(target=_run_emergency_job, args=(job,), daemon=True).start()
    return {"started": True, "job_id": job.id}


def _run_prune_job(job, ctx, tr, secrets):
    redact = lambda t: scrub(loadconfig.redact(t, secrets))
    clean = lambda t: redact(t) if t else t
    p = job.prune
    with db(job.db_path) as conn:
        try:
            res = prunestale.run(conn, p["audit"], p["decisions"], p["actor"], tr, should_stop=job.cancel.is_set, progress=job.set_progress, clean=clean)
        except prunestale.PruneError as e:
            raise AppError(e.message, e.status)
    cfg, _problem = load_config()
    with db(job.db_path) as conn:                        # the recalculation candidates as they stand when the run ends, for the report's own section
        recalc = recalcstore.status(_recalc_rows(conn, job.base, ctx.stage, ctx.ws, p["audit"]["run_id"]), recalcstore.latest(conn, job.base))
    data = dict(res, recalc=recalc, recalc_notes=recalcflag.provisional_notes(), audit=p["audit"], base_id=job.base, base_name=next((b.get("name") for b in cfg["bases"] if b.get("baseId") == job.base), "") or "", stage=ctx.stage, workspace_id=ctx.ws)
    job.files = [prunestale_report.write_report(data, prune_out_dir(), to_mhtml, REPORT_CSS, redact)]
    job.result = _lt_out(dict(res, files=job.files))
    job.status = "cancelled" if res.get("cancelled") else "done"


def api_prune_report(q):
    """One prune report file by plain name; never a path."""
    name = (q.get("file") or [""])[0]
    if not PRUNE_FILE_RE.match(name):
        raise AppError("Not a report file name.", 404)
    path = os.path.join(prune_out_dir(), name)
    if not os.path.isfile(path):
        raise AppError("That report file does not exist (it may have been deleted).", 404)
    with open(path, "rb") as f:
        data = f.read()
    return (data, "application/x-mimearchive", {"Content-Disposition": 'attachment; filename="%s"' % name})


# --------------------------------------------------------------------------
# Recalculation candidates (beside Prune stale fields on the Git-R-Done page; src/recalcflag.py classifies, src/recalcstore.py keeps the choices). For each field that is out of
# scope by proxy: what it computed, what could be rebuilt from the inputs that remain, and a Drop box (ticked by default; unticked = rebuild later, with a reason). Computed each
# time from the schema and the scope decisions; NO Workfront call and nothing is created anywhere. The choices go to migration 033 (recalc_decisions) when it is applied; until
# then the boxes are disabled and the page says so. Names, IDs, formula text, classes and choices only reach the browser: never a record value or a token.
# --------------------------------------------------------------------------
def _recalc_rows(conn, base, stage, ws, run_id=None):
    """The candidate rows of the base, with "created in Planning" from the open prune audit (when it names the field) or else from this tool's map for the stage and Workspace."""
    cat = emergency.formula_catalog(conn, base)
    scoped = cat.out_of_scope
    if not scoped:
        return []
    made, rts = {}, {}
    for r in conn.execute("SELECT kind, airtable_field_id, table_id, workfront_id FROM load_id_map WHERE system='planning' AND status='created' AND workfront_id IS NOT NULL "
                          "AND environment=? AND workspace_key=? AND base_id=? AND kind IN ('field','record_type') ORDER BY kind, temp_id", (stage, ws or "", base)):
        if r[0] == "record_type" and r[2]:
            rts[r[2]] = r[3]
        elif r[0] == "field" and r[1]:
            made[r[1]] = {"record_type_id": None, "field_id": r[3], "table_id": r[2]}
    for m in made.values():
        m["record_type_id"] = rts.get(m.pop("table_id"))
    a = PRUNE["audits"].get(run_id or "")
    if a and a["base_id"] == base and a["environment"] == stage and a["workspace_id"] == ws:
        for c in a["candidates"]:
            made[c["source_field_id"]] = {"record_type_id": c["record_type_id"], "field_id": c["planning_field_id"]}
    approved = {r[0]: r[1] for r in conn.execute("SELECT airtable_field_id, planning_name FROM field_names WHERE planning_name_status='approved' AND planning_name IS NOT NULL")}
    present = cat.present_from_map(conn, stage, ws)

    def planning_name(kind, key):                        # the name the field has in Planning, else the name this tool would give it; None for a field that is itself lost
        fid = key if kind == "id" else None
        if not fid or fid in scoped or fid not in cat.f:
            return None
        return present.get(fid) or approved.get(fid) or cat.f[fid]["field_name"]
    return recalcflag.candidates(scoped, cat.f, cat.tables, cat.id_by_name, planning_name, made.get)


def _recalc_open(body):
    base = _names_base(body)
    stage = _pr_stage(body)
    ctx = _em_context(False, stage)
    run_id = body.get("run_id")
    run_id = (run_id[0] if isinstance(run_id, list) and run_id else run_id) or None
    return base, stage, ctx, (str(run_id) if run_id else None)


def _recalc_view(conn, base, stage, ws, run_id):
    rows = _recalc_rows(conn, base, stage, ws, run_id)
    ready = recalcstore.ready(conn)
    return recalcstore.status(rows, recalcstore.latest(conn, base)), ready


def api_prune_recalc(body):
    """The recalculation candidates of the base with each one's current choice. Read only: no Workfront call."""
    base, stage, ctx, run_id = _recalc_open(body)
    with db() as conn:
        try:
            rows, ready = _recalc_view(conn, base, stage, ctx.ws, run_id)
        except emergency.EmergencyError as e:
            raise AppError(e.message, e.status)
    return _lt_out({"rows": rows, "counts": recalcstore.counts(rows), "ledger_ready": ready, "ledger_note": None if ready else recalcstore.NOT_READY,
                    "provisional": recalcflag.provisional_notes(), "run_id": run_id, "workspace_id": ctx.ws})


def _recalc_save(conn, body, base, stage, ws, run_id, actor):
    secrets = _lt_secrets()
    clean = lambda t: scrub(loadconfig.redact(t, secrets)) if t else t
    rows = _recalc_rows(conn, base, stage, ws, run_id)              # recomputed here: the copy of the rows on the page is never trusted
    try:
        return recalcstore.save(conn, base, stage, ws, rows, body.get("choices"), actor, prune_run_id=run_id if run_id in PRUNE["audits"] else None, clean=clean)
    except recalcstore.RecalcError as e:
        raise AppError(e.message, e.status)


def api_prune_recalc_save(body):
    """Save the choices: every candidate on the first save, then only what changed. Needs migration 033, the person's name and initials, and dev or uat."""
    base, stage, ctx, run_id = _recalc_open(body)
    actor = _ra_actor(body)
    with db() as conn:
        res = _recalc_save(conn, body, base, stage, ctx.ws, run_id, actor)
        rows, ready = _recalc_view(conn, base, stage, ctx.ws, run_id)
    return _lt_out(dict(res, rows=rows, counts=recalcstore.counts(rows), ledger_ready=ready))


def api_prune_recalc_csv(q):
    """recalc_candidates.csv: one row per candidate with every column and the current choice (names, IDs, formula text, classes and choices only)."""
    base, stage, ctx, run_id = _recalc_open(q)
    with db() as conn:
        rows, _ready = _recalc_view(conn, base, stage, ctx.ws, run_id)
    secrets = _lt_secrets()
    data = migrationreports.csv_bytes(recalcstore.CSV_COLUMNS, recalcstore.csv_dicts(rows), lambda t: loadconfig.redact(t, secrets))
    return (data, "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="%s"' % recalcstore.CSV_NAME})


# --------------------------------------------------------------------------
# Planning checklist (the Manual next steps page /manualnextsteps and a download; src/planningchecklist.py builds it): every field the build did not create in Planning as itself, why, what a person does
# by hand there, and an Easy / Medium / Hard rating per line. READ-ONLY: it reads the database and sends nothing to Airtable, Planning or Core. Names, IDs, types, formula text,
# reasons and error codes only: never a record value, a token or Planning's error text.
# --------------------------------------------------------------------------
def _mn_workspace(q):
    """The stage menu and the ONE Workspace a checklist is for: the stage the query names (else dev, else the first defined) and that stage's Workspace ID from config.json. Never a token."""
    out = _em_stage_setup({}, q)
    if not out["configured"]:
        raise AppError(out["problem"] or "No Planning stage is configured in config.json (section workfront.planning).")
    return out


def api_planning_checklist(q):
    fmt = (q.get("format") or ["md"])[0]
    if fmt not in ("md", "xlsx", "csv"):
        raise AppError("The format is md (the detail), xlsx (the tracking workbook) or csv (its Actions sheet).")
    ws = _mn_workspace(q)
    with db() as conn:
        data, ctype, name = planningchecklist.files(conn, ws["stage"], ws["workspace_id"], fmt, ws["stage_info"][ws["stage"]]["label"])
    return (data, ctype, {"Content-Disposition": 'attachment; filename="%s"' % name})


def api_manualnextsteps_list(q=None):
    """The Manual steps page: the stage menu, and the checklist lines of the ONE chosen Workspace with what is left out, as JSON. Read-only; names, IDs, types, definitions, reasons and error codes only."""
    ws = _mn_workspace(q or {})
    with db() as conn:
        out = planningchecklist.page_data(planningchecklist.build(conn, ws["stage"], ws["workspace_id"], ws["stage_info"][ws["stage"]]["label"]))
    out.update(stages=ws["stages"], stage_info=ws["stage_info"], stage=ws["stage"], workspace_id=ws["workspace_id"])
    return out


# --------------------------------------------------------------------------
# Run everything (/runall): every in-scope table of one base into the Workspace of one Planning stage, in rounds, until nothing more can be done (src/orchestrator.py does the work;
# this is the HTTP and job layer). It reuses Git-R-Done's two steps and never flushes, resets, forgets, deletes a record type or decides a link direction. Production is refused
# for now. One run at a time, and never while a Git-R-Done, Load a table or re-key job is going (those refuse to start while a run is going). The log is the action log of
# migration 031; on a database without it the log is kept in memory for one run and the page says so. Names, counts, classes and codes only reach the browser.
# --------------------------------------------------------------------------
RUNALL_FILE_RE = re.compile(r"^[A-Za-z0-9_-]+\.mhtml$")
ACTOR_NAME_MAX, ACTOR_INITIALS_MAX = 80, 10


def runall_out_dir():
    return os.path.join(BASE_DIR, "out", "orchestrator")


class RunAllJob:
    def __init__(self, base, stage, ws, db_path, name, initials, ignore_memory=False, resume_of=None):
        self.id = str(int(time.time() * 1000))
        self.base, self.stage, self.ws, self.db_path = base, stage, ws, db_path
        self.name, self.initials, self.ignore_memory, self.resume_of = name, initials, bool(ignore_memory), resume_of
        self.status, self.error, self.result, self.progress, self.run_id, self.file = "running", None, None, {}, None, None
        self.started_at, self.finished_at, self.t0 = utc_now(), None, time.monotonic()
        self.cancel, self.cancel_by, self.cancel_logged = threading.Event(), ("", ""), False
        self.run = None                     # the orchestrator.Run while it goes: its finished steps are shown live

    def set_progress(self, p):
        self.progress = dict(p)


RAJOB = {"current": None, "ledger": None}
LIVE_STEP_KEYS = ("step_id", "round", "phase", "table_id", "table_name", "action", "outcome_class", "seconds", "calls", "calls_failed", "records_done", "records_waiting",
                  "records_failed", "links_set", "links_waiting", "references_created", "error_codes", "detail")


def _ra_live_steps(job):
    """The steps the running job has finished so far, oldest first, with the same fields the step log shows (names, counts, classes and codes only). The list is copied first,
    because the job thread appends to it."""
    run = job.run
    if run is None or job.status != "running":
        return []
    return [{k: s.get(k) for k in LIVE_STEP_KEYS} for s in list(run.steps)]      # ledger: the in-memory log of the last run when the database has no log tables, so Resume works in this session
_rajob_lock = threading.Lock()


def _ra_live():
    job = RAJOB["current"]
    return job if job and job.status == "running" else None


def _ra_refuse_if_running():
    """Git-R-Done, Load a table and Re-key refuse to start while Run everything is going (it uses the same Workspace state)."""
    job = _ra_live()
    if job:
        raise AppError("Run everything is going on the %s Workspace %s. Wait for it or cancel it first." % (job.stage, job.ws), 409)


def _ra_stage(src):
    stage = _em_stage(src)
    try:
        orchestrator.check_stage(stage)
    except orchestrator.OrchestratorError as e:
        raise AppError(e.message, e.status)
    return stage


def _ra_actor(body):
    """The person's name and initials from the page (required for anything that writes). Plain text only."""
    name, initials = str(body.get("actor_name") or "").strip(), str(body.get("actor_initials") or "").strip()
    if not name or not initials:
        raise AppError("Enter your name and initials first: they are recorded with the run.")
    if len(name) > ACTOR_NAME_MAX or len(initials) > ACTOR_INITIALS_MAX or any(ord(c) < 32 for c in name + initials):
        raise AppError("The name (up to %d characters) and initials (up to %d) must be plain text." % (ACTOR_NAME_MAX, ACTOR_INITIALS_MAX))
    return name, initials


def _ra_reason(body):
    reason = str(body.get("reason") or "").strip()
    if not reason or len(reason) > orchestrator.DETAIL_MAX or any(ord(c) < 32 and c not in "\n\t" for c in reason):
        raise AppError("Give a reason in plain text (up to %d characters)." % orchestrator.DETAIL_MAX)
    return reason


def _ra_ledger(conn):
    led = orchestrator.Ledger(conn)
    if not led.persistent and RAJOB["ledger"] is not None:
        return RAJOB["ledger"]
    return led


def _ra_run_view(r):
    if not r:
        return None
    ended = r.get("ended") or {}
    return {"run_id": r["run_id"], "run_at": r["run_at"], "actor_name": r["actor_name"], "actor_initials": r["actor_initials"], "ignore_memory": bool(r["ignore_memory"]),
            "resumed_from_run_id": r["resumed_from_run_id"], "status": ended.get("status") or "unfinished", "rounds_run": ended.get("rounds_run"), "seconds": ended.get("seconds"),
            "tables_done": ended.get("tables_done"), "tables_not_done": ended.get("tables_not_done"), "last_at": (r.get("last_event") or {}).get("at"),
            "stale": r.get("stale"), "stale_at": r.get("stale_at")}


def _ra_unfinished_gate(led, stage, ws):
    """Before a Go or Resume: a run of this Workspace that has no end event is stale once its last event is STALE_HOURS old, and then the first action is to end it as stale. A newer
    one may still be running (in another copy of the app on the same database), so the start is refused with the time it becomes stale. Returns a note, or None."""
    if not led.persistent:
        return None
    u = orchestrator.unfinished_run(led, stage, ws)
    if not u:
        return None
    live = _ra_live()
    if live and live.run_id == u["run_id"]:
        raise AppError("Run everything is already going on this Workspace (run %s). Wait for it or cancel it." % u["run_id"], 409)
    if u["stale"]:
        orchestrator.end_run(led, u["run_id"], "stale", detail="ended as stale before a new run: its last event (%s) was over %d hours old" % (u["last_at"], orchestrator.STALE_HOURS))
        return "Run %s had not ended and its last event was over %d hours old, so it was recorded as stale first." % (u["run_id"], orchestrator.STALE_HOURS)
    raise AppError("Run %s on this Workspace has not ended (its last event was at %s UTC). It may still be running in another copy of the app. It becomes stale at %s UTC; before "
                   "then, if you know it has stopped, press End unfinished run." % (u["run_id"], u["last_at"], u["stale_at"]), 409)


def api_runall_setup(q):
    """The stage menu (only dev and uat can run), the round cap, whether the log is kept, the unfinished run and the latest runs of the Workspace, and the job. Never a token."""
    out = _em_stage_setup({"allowed_stages": list(orchestrator.ALLOWED_STAGES), "round_cap": orchestrator.ROUND_CAP, "stale_hours": orchestrator.STALE_HOURS, "stage_refused": None,
                           "persistent": None, "memory_note": None, "unfinished": None, "runs": []}, q)
    if out["stage"] not in orchestrator.ALLOWED_STAGES:
        out["stage_refused"] = orchestrator.PRODUCTION_REFUSED if out["stage"] == "production" else "Run everything runs on dev and uat only."
    if STATE.get("db_path") and out.get("workspace_id"):
        with db() as conn:
            led = _ra_ledger(conn)
            out["persistent"] = led.persistent
            out["memory_note"] = None if led.persistent else orchestrator.Ledger.note_memory
            u = orchestrator.unfinished_run(led, out["stage"], out["workspace_id"])
            live = _ra_live()
            if u:
                out["unfinished"] = dict(_ra_run_view(u), live=bool(live and live.run_id == u["run_id"]))
            out["runs"] = [_ra_run_view(r) for r in led.runs(out["stage"], out["workspace_id"], 10)]
    out["job"] = _ra_job_view()
    return _lt_out(out)


def api_runall_workspace(body):
    """Prove the stage's token and Workspace with one read (as Load a table does); the page unlocks only on success."""
    stage = _ra_stage(body)
    ctx = _lt_call(tableload.planning_context, CONFIG_PATH, stage, False)
    tr = _lt_call(tableload.transport, ctx)
    return _lt_out(tableload.workspace_status(ctx, tr))


def api_runall_plan(q):
    """Plan: every step round 1 would run and every step it would skip, with the reason; the tables by state; the known-good sequence. Sends nothing, writes nothing."""
    base = _names_base(q)
    stage = _ra_stage(q)
    ctx = _em_context(False, stage)
    ignore = (q.get("ignore_memory") or [""])[0] in ("1", "true")
    with db() as conn:
        try:
            out = orchestrator.plan(conn, base, stage, ctx.ws, extract_dir(), ignore_memory=ignore, ledger=_ra_ledger(conn))
        except orchestrator.OrchestratorError as e:
            raise AppError(e.message, e.status)
    out["ignore_memory"] = ignore
    return _lt_out(out)


def _ra_start(body, resume_of=None):
    base = _names_base(body)
    stage = _ra_stage(body)
    name, initials = _ra_actor(body)
    ctx = _em_context(True, stage)
    if str(body.get("workspace_id") or "") != ctx.ws:
        raise AppError("Confirm the Workspace ID exactly as shown before anything is sent.")
    note = None
    with _rajob_lock:
        if _ra_live():
            raise AppError("Run everything is already going (%s Workspace %s). Only one run at a time." % (RAJOB["current"].stage, RAJOB["current"].ws), 409)
        for cur, what in ((EMJOB["current"], "A Git-R-Done job"), (LOADJOB["current"], "A Load a table step"), (RKJOB["current"], "A re-key step")):
            if cur and cur.status == "running":
                raise AppError("%s is going. Wait for it or cancel it before Run everything starts." % what, 409)
        with db() as conn:
            led = _ra_ledger(conn)
            note = _ra_unfinished_gate(led, stage, ctx.ws)
            if resume_of:
                r = led.run(resume_of)
                if not r or r["environment"] != stage or r["workspace_key"] != ctx.ws:
                    raise AppError("There is no run %s to resume on this stage and Workspace%s." % (resume_of, "" if led.persistent else " in this session (the log is kept in memory only)"), 404)
            try:
                orchestrator.tables_in_order(conn, base)
            except orchestrator.OrchestratorError as e:
                raise AppError(e.message, e.status)
        job = RunAllJob(base, stage, ctx.ws, STATE["db_path"], name, initials, body.get("ignore_memory") is True, resume_of)
        RAJOB["current"] = job
    threading.Thread(target=_run_runall_job, args=(job,), daemon=True).start()
    return {"started": True, "job_id": job.id, "note": note}


def api_runall_start(body):
    """Go: needs the person's name and initials and the Workspace ID as shown. Optional ignore_memory true runs every step once."""
    return _ra_start(body)


def api_runall_resume(body):
    """Resume a run that was cancelled, failed or ended (stale or by a person): the steps it finished with the same inputs are not repeated."""
    rid = str(body.get("run_id") or "").strip()
    if not ID_SAFE_RE.match(rid):
        raise AppError("Choose the run to resume.")
    return _ra_start(body, resume_of=rid)


def api_runall_cancel(body):
    job = _ra_live()
    if not job:
        raise AppError("No Run everything run is going.")
    job.cancel_by = (str(body.get("actor_name") or "").strip()[:ACTOR_NAME_MAX], str(body.get("actor_initials") or "").strip()[:ACTOR_INITIALS_MAX])
    job.cancel.set()
    return {"cancelling": True}


def api_runall_end(body):
    """End an unfinished run that is not going in this app (the app stopped): adds its run_ended event, status ended_by_person, with who and why. Nothing else is touched."""
    stage = _ra_stage(body)
    name, initials = _ra_actor(body)
    reason = _ra_reason(body)
    ctx = _em_context(False, stage)
    rid = str(body.get("run_id") or "").strip()
    with db() as conn:
        led = _ra_ledger(conn)
        u = orchestrator.unfinished_run(led, stage, ctx.ws)
        if not u or u["run_id"] != rid:
            raise AppError("Run %s is not the unfinished run of this Workspace." % rid, 404)
        live = _ra_live()
        if live and live.run_id == rid:
            raise AppError("That run is going in this app: cancel it instead.", 409)
        orchestrator.end_run(led, rid, "ended_by_person", name, initials, reason)
    return {"ended": True, "run_id": rid}


def api_runall_retry(body):
    """A person's Try again for one step whose fix the fingerprint cannot see (a clashing name removed in Planning): recorded with who, when and why; the step runs on the next Go."""
    base = _names_base(body)
    stage = _ra_stage(body)
    name, initials = _ra_actor(body)
    reason = _ra_reason(body)
    table, action = str(body.get("table_id") or "").strip(), str(body.get("action") or "")
    if not ID_SAFE_RE.match(table) or action not in orchestrator.ACTIONS:
        raise AppError("Choose the table and the step to try again.")
    ctx = _em_context(False, stage)
    with db() as conn:
        led = _ra_ledger(conn)
        if not led.persistent:
            raise AppError("Try again needs the Run everything log (migration 031) in this database; without it nothing is remembered between runs, so just press Go.", 409)
        rid = led.add_retry(base, stage, ctx.ws, table, action, name, initials, reason)
    return {"recorded": True, "request_id": rid}


def _ra_field_decision(body, write):
    """Abandon, or restore, one field named in the result of the finished run this app holds. `write(conn, job, field_id, name, initials)` makes the change; the result's field lists
    are then worked out again, so a reloaded page shows the decision. Refused while any job that uses the field decisions is going."""
    name, initials = _ra_actor(body)
    run_id, field_id = str(body.get("run_id") or "").strip(), str(body.get("field_id") or "").strip()
    if not ID_SAFE_RE.match(field_id):
        raise AppError("Choose the field.")
    with _rajob_lock:
        _ra_refuse_if_running()
        for cur, what in ((EMJOB["current"], "A Git-R-Done job"), (LOADJOB["current"], "A Load a table step"), (RKJOB["current"], "A re-key step")):
            if cur and cur.status == "running":
                raise AppError("%s is going. Wait for it or cancel it before abandoning or restoring a field." % what, 409)
        job = RAJOB["current"]
        if not job or not job.result or job.result.get("run_id") != run_id:
            raise AppError("The result of that run is no longer held by the app. Run again, or use the Field names page.", 409)
        tables = job.result["tables"]
        if not any(o["field_id"] == field_id for t in tables for o in t.get("abandon") or []):
            raise AppError("That field is not named in the result of this run.", 404)
        with db(job.db_path) as conn:
            _names(write, conn, job, field_id, name, initials)
            found = _names(abandonoffer.offers, conn, job.base, tables, run_id)
        for t in tables:
            t["abandon"] = _lt_out(found.get(t["table_id"], []))
    return {"abandon": {t["table_id"]: t["abandon"] for t in tables}}


def api_runall_abandon(body):
    """A person abandons an empty field from the result: one click records the facts; an optional typed `reason` is stored after them. Never automatic."""
    typed = body.get("reason")
    return _ra_field_decision(body, lambda conn, job, fid, name, initials: abandonoffer.abandon(conn, job.base, extract_dir(), job.result["run_id"], fid, name, initials, typed))


def api_runall_unabandon(body):
    """Undo of an abandon from the result. A reason is required, as on the Field names page."""
    reason = body.get("reason")
    return _ra_field_decision(body, lambda conn, job, fid, name, initials: names_store.unabandon(conn, job.base, abandonoffer.actor(name, initials), fid, reason))


# --------------------------------------------------------------------------
# Field selection (src/fieldremoval.py): a person removes fields from the import, with a reason each and a page sign-off. The writes are decisions only (the abandon decision and its
# history); the scan sends GETs only. Nothing is deleted anywhere.
# --------------------------------------------------------------------------
def _fr_call(fn_, *a, **k):
    try:
        return _names(fn_, *a, **k)
    except fieldremoval.RemovalError as e:
        raise AppError(e.message, e.status)
    except emergency.EmergencyError as e:
        raise AppError(e.message, e.status)


def _fr_write(body, write):
    """A signed decision: name and initials needed, and refused while any job that reads the field decisions is going. `write(conn, base_id, actor)` makes the change."""
    base = _names_base(body)
    actor = abandonoffer.actor(*_ra_actor(body))
    with _rajob_lock:
        _ra_refuse_if_running()
        for cur, what in ((EMJOB["current"], "A Git-R-Done job"), (LOADJOB["current"], "A Load a table step"), (RKJOB["current"], "A re-key step")):
            if cur and cur.status == "running":
                raise AppError("%s is going. Wait for it or cancel it before removing or restoring fields." % what, 409)
        with db() as conn:
            return _lt_out(_fr_call(write, conn, base, actor))


def api_fieldselect_setup(q):
    return _lt_out(_em_stage_setup({}, q))


def api_fieldselect_overview(q):
    base = _names_base(q)
    with db() as conn:
        return _lt_out(_fr_call(fieldremoval.overview, conn, base))


def api_fieldselect_preview(body):
    """What removing the ticked fields would do, those removed by proxy included. Nothing is written."""
    base = _names_base(body)
    with db() as conn:
        return _lt_out(_fr_call(fieldremoval.preview, conn, base, body.get("items")))


def api_fieldselect_remove(body):
    return _fr_write(body, lambda conn, base, actor: fieldremoval.apply(conn, base, actor, body.get("items"), body.get("fingerprint")))


def api_fieldselect_restore(body):
    ids = body.get("field_ids")
    if not isinstance(ids, list):
        raise AppError("Tick at least one removed field to restore.")
    return _fr_write(body, lambda conn, base, actor: fieldremoval.restore(conn, base, actor, ids, body.get("reason")))


def api_fieldselect_scan(body):
    """GETs only: which removed fields are still in the record types of the chosen stage, to be deleted by hand."""
    base = _names_base(body)
    stage = _em_stage(body)
    ctx = _em_context(False, stage)
    tr = _lt_call(tableload.transport, ctx)
    with db() as conn:
        return _lt_out(_fr_call(fieldremoval.scan, conn, base, stage, ctx.ws, tr))


def _ra_job_view():
    job = RAJOB["current"]
    if not job:
        return None
    p = dict(job.progress)
    p["elapsed_seconds"] = round((time.monotonic() - job.t0) if job.status == "running" else ((job.result or {}).get("total_seconds") or 0), 1)
    return {"id": job.id, "base_id": job.base, "stage": job.stage, "workspace_id": job.ws, "status": job.status, "error": job.error, "run_id": job.run_id, "started_at": job.started_at,
            "finished_at": job.finished_at, "progress": p, "resume_of": job.resume_of, "ignore_memory": job.ignore_memory, "result": job.result, "file": job.file,
            "live_steps": _ra_live_steps(job), "meter": job.run.meter.snapshot() if job.run is not None and job.status == "running" else None}


def api_runall_status(_q=None):
    return _lt_out({"job": _ra_job_view()})


def api_runall_report(q):
    name = (q.get("file") or [""])[0]
    if not RUNALL_FILE_RE.match(name):
        raise AppError("Not a report file name.", 404)
    path = os.path.join(runall_out_dir(), name)
    if not os.path.isfile(path):
        raise AppError("That report file does not exist (it may have been deleted).", 404)
    with open(path, "rb") as f:
        data = f.read()
    return (data, "application/x-mimearchive", {"Content-Disposition": 'attachment; filename="%s"' % name})


def _ra_slim(res):
    """The run result for the browser: the step rows without their fingerprint parts (they are in the log)."""
    out = dict(res)
    out["steps"] = [{k: v for k, v in s.items() if k not in ("fingerprint_parts_json",)} for s in res["steps"]]
    return out


def _run_runall_job(job):
    secrets = _lt_secrets()
    redact = lambda t: scrub(loadconfig.redact(t, secrets))
    try:
        ctx = _em_context(True, job.stage)
        tr = tableload.transport(ctx)
        ws = tableload.workspace_status(ctx, tr)                     # one read of the Workspace before anything is sent
        if not ws["ok"]:
            raise AppError(ws["problem"])
        cfg, _problem = load_config()
        base_name = next((b.get("name") for b in cfg["bases"] if b.get("baseId") == job.base), "") or ""

        def after(action, res):
            res["workspace_name"], res["base_name"] = ws["name"] or "", base_name
            if action == "run_table":
                return emergency_report.write_reports(res, emergency_out_dir(), to_mhtml, REPORT_CSS, (), redact)
            return emergency_report.write_links_reports(res, emergency_out_dir(), to_mhtml, REPORT_CSS, redact)
        with db(job.db_path) as conn:
            led = _ra_ledger(conn) if job.resume_of else orchestrator.Ledger(conn)
            run = orchestrator.Run(conn, job.base, ctx, tr, extract_dir(), job.name, job.initials, ledger=led, ignore_memory=job.ignore_memory, resume_of=job.resume_of,
                                   progress=job.set_progress, after_step=after)
            job.run = run

            def stop():
                if job.cancel.is_set() and not job.cancel_logged and run.run_id:
                    job.cancel_logged = True
                    run.ledger.event(run.run_id, "cancel_requested", actor_name=job.cancel_by[0] or None, actor_initials=job.cancel_by[1] or None)
                return job.cancel.is_set()
            run.stop = stop
            job.run_id = run.start()
            res = run.go()
            if not led.persistent:
                RAJOB["ledger"] = led
        res["workspace_name"], res["base_name"] = ws["name"] or "", base_name
        job.file = orchestrator_report.write_report(res, runall_out_dir(), to_mhtml, REPORT_CSS, redact)
        job.result = _lt_out(_ra_slim(res))
        job.status = {"cancelled": "cancelled", "failed": "failed"}.get(res["status"], "done")
        if res["status"] == "failed":
            job.error = loadconfig.redact(res.get("error") or "The run failed.", secrets)
    except (AppError, orchestrator.OrchestratorError, emergency.EmergencyError) as e:
        job.status, job.error = "failed", loadconfig.redact(getattr(e, "message", str(e)), secrets)
    except Exception as e:
        job.status, job.error = "failed", "Unexpected error: " + loadconfig.redact(loadrun.scrub(e), secrets)
        print(loadconfig.redact(scrub(traceback.format_exc()), secrets), file=sys.stderr)
    finally:
        job.finished_at = utc_now()


# --------------------------------------------------------------------------
# Re-key record types: a SEPARATE page (/rekey), run only after the data is validated. It makes the Airtable primary field the primary field of each record type in the chosen stage's Workspace
# (src/rekey.py). Checking only reads Planning; re-keying needs the person's initials, a reason, the typed phrase and the Workspace ID. A report with who, when and why is written to
# out/rekey/ and served back by name only.
# --------------------------------------------------------------------------
REKEY_FILE_RE = re.compile(r"^[A-Za-z0-9_-]+\.mhtml$")


def rekey_out_dir():
    return os.path.join(BASE_DIR, "out", "rekey")


class RekeyJob:
    def __init__(self, kind, base, ws, db_path, actor="", reason="", table_ids=(), stage=emergency.STAGE, production_phrase=None):
        self.id = str(int(time.time() * 1000))
        self.stage, self.production_phrase = stage, production_phrase
        self.kind, self.base, self.ws, self.db_path, self.actor, self.reason, self.table_ids = kind, base, ws, db_path, actor, reason, list(table_ids)
        self.status, self.error, self.result, self.progress, self.file = "running", None, None, {}, None
        self.started_at, self.finished_at = utc_now(), None
        self.cancel = threading.Event()

    def set_progress(self, p):
        self.progress = dict(p)


RKJOB = {"current": None}
_rkjob_lock = threading.Lock()


def _run_rekey_job(job):
    secrets = _lt_secrets()
    try:
        ctx = _em_context(job.kind == "run", job.stage, job.production_phrase)
        tr = tableload.transport(ctx)
        with db(job.db_path) as conn:
            rows = rekey.candidates(conn, job.base, ctx.env.name, ctx.ws)
        rekey.check(rows, tr, progress=job.set_progress, should_stop=job.cancel.is_set)
        out = {"kind": job.kind, "workspace_id": ctx.ws, "stage": ctx.stage, "rows": rows, "counts": rekey.counts(rows), "results": [], "file": None}
        if job.kind == "run" and not job.cancel.is_set():
            results = rekey.run(rows, tr, job.table_ids, progress=job.set_progress, should_stop=job.cancel.is_set)
            cfg, _problem = load_config()
            info = {"base_id": job.base, "base_name": next((b.get("name") for b in cfg["bases"] if b.get("baseId") == job.base), "") or "", "workspace_id": ctx.ws, "stage": ctx.stage,
                    "actor": job.actor, "reason": job.reason, "started_at": job.started_at, "finished_at": utc_now(), "rows": rows, "results": results}
            with db(job.db_path) as conn:
                _written, info["db_note"] = rekey.store_decisions(conn, info, ctx.env.name)
            out["results"], out["db_note"] = results, info["db_note"]
            out["counts"] = rekey.counts(rows)
            out["file"] = job.file = rekey.write_report(info, rekey_out_dir(), to_mhtml, REPORT_CSS, lambda t: scrub(loadconfig.redact(t, secrets)))
        job.result = _lt_out(out)
        job.status = "cancelled" if job.cancel.is_set() else "done"
    except (AppError, rekey.RekeyError) as e:
        job.status, job.error = "failed", loadconfig.redact(getattr(e, "message", str(e)), secrets)
    except Exception as e:
        job.status, job.error = "failed", "Unexpected error: " + loadconfig.redact(loadrun.scrub(e), secrets)
        print(loadconfig.redact(scrub(traceback.format_exc()), secrets), file=sys.stderr)
    finally:
        job.finished_at = utc_now()


def _rekey_start(kind, body, actor="", reason="", table_ids=()):
    base = _names_base(body)
    phrase = body.get("production_phrase")
    ctx = _em_context(kind == "run", _em_stage(body), phrase)
    with _rkjob_lock:
        for cur, what in ((RKJOB["current"], "A re-key step"), (EMJOB["current"], "A Git-R-Done run"), (LOADJOB["current"], "A Load a table step")):
            if cur and cur.status == "running":
                raise AppError("%s is going. Wait for it or cancel it first." % what, 409)
        _ra_refuse_if_running()
        job = RekeyJob(kind, base, ctx.ws, STATE["db_path"], actor, reason, table_ids, stage=ctx.stage, production_phrase=phrase)
        RKJOB["current"] = job
    threading.Thread(target=_run_rekey_job, args=(job,), daemon=True).start()
    return {"started": True, "job_id": job.id}


def api_rekey_setup(q):
    out = _em_stage_setup({"phrase": rekey.PHRASE, "rows": [], "counts": None}, q)
    if out["configured"] and (q.get("base_id") or [""])[0]:
        with db() as conn:
            ctx = _em_context(False, out["stage"])
            out["rows"] = rekey.candidates(conn, _names_base(q), ctx.env.name, ctx.ws)
            out["counts"] = rekey.counts(out["rows"])
    return _lt_out(out)


def api_rekey_check(body):
    """Read the record types of the chosen stage's Workspace from Planning (reads only) and say which can be re-keyed. Nothing is changed."""
    return _rekey_start("check", body)


def api_rekey_run(body):
    """Re-key the chosen record types. Needs the person's initials, a reason, the exact phrase and the Workspace ID as shown; the record types are read again first, and only those still eligible are changed."""
    ctx = _em_context(True, _em_stage(body), body.get("production_phrase"))
    try:
        actor, reason = rekey.validate_decision(body.get("actor"), body.get("reason"), body.get("phrase"))
    except rekey.RekeyError as e:
        raise AppError(e.message, e.status)
    if str(body.get("workspace_id") or "") != ctx.ws:
        raise AppError("Confirm the Workspace ID exactly as shown before anything is changed.")
    ids = body.get("table_ids")
    if not (isinstance(ids, list) and ids and all(isinstance(t, str) and ID_SAFE_RE.match(t) for t in ids)):
        raise AppError("Choose at least one record type to re-key.")
    return _rekey_start("run", body, actor, reason, ids)


def api_rekey_status(_q=None):
    job = RKJOB["current"]
    if not job:
        return {"job": None}
    return _lt_out({"job": {"id": job.id, "kind": job.kind, "base_id": job.base, "stage": job.stage, "workspace_id": job.ws, "status": job.status, "error": job.error, "started_at": job.started_at, "finished_at": job.finished_at,
                            "progress": job.progress, "result": job.result}})


def api_rekey_cancel(_body=None):
    job = RKJOB["current"]
    if not job or job.status != "running":
        raise AppError("No re-key step is going.")
    job.cancel.set()
    return {"cancelling": True}


def api_rekey_report(q):
    name = (q.get("file") or [""])[0]
    if not REKEY_FILE_RE.match(name):
        raise AppError("Not a report file name.", 404)
    path = os.path.join(rekey_out_dir(), name)
    if not os.path.isfile(path):
        raise AppError("That report file does not exist (it may have been deleted).", 404)
    with open(path, "rb") as f:
        data = f.read()
    return (data, "application/x-mimearchive", {"Content-Disposition": 'attachment; filename="%s"' % name})


def api_extract_csv(body):
    """Git-R-Done helper: one saved extract file (base64 of its bytes) -> a CSV download. Needs no database and no token. The file is read in memory and nothing is kept; the answer
    carries the CSV itself and counts in headers, and an error never repeats a record value."""
    try:
        data, summary = extractcsv.convert_b64(body.get("json_base64"))
    except extractcsv.ExtractError as e:
        raise AppError(str(e), 400)
    return (data, "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="%s"' % summary["file_name"],
                                              "X-Record-Count": str(summary["record_count"]), "X-Field-Count": str(summary["field_count"]),
                                              "X-Warnings": json.dumps(summary["warnings"]).encode("ascii", "backslashreplace").decode("ascii")})


# --------------------------------------------------------------------------
# Core bulk field creator (/corefields): a CSV of custom fields -> a grid -> a scan of Workfront Core -> POST /param per row, with a crosswalk and a reset. The logic is in
# src/corefields.py; this is the session and the job layer. The grid lives in memory (one list for the whole app); the crosswalk is the table core_field_crosswalk (draft
# migration 026). Reports and the crosswalk CSV hold field metadata and IDs only: never a record value and never a credential.
# --------------------------------------------------------------------------
COREFIELDS_FILE_RE = re.compile(r"^CoreFields_[A-Za-z0-9_-]+\.mhtml$")
CF = {"rows": [], "filename": "", "env": "", "scan": None, "reports": {}, "job": None, "uploaded_at": None}
_cf_lock = threading.RLock()


def corefields_out_dir():
    return os.path.join(BASE_DIR, "out", "corefields")


class CoreFieldsJob:
    def __init__(self, op, env, actor, reason, db_path):
        self.id = str(int(time.time() * 1000))
        self.op, self.env, self.actor, self.reason, self.db_path = op, env, actor, reason, db_path
        self.status, self.error, self.progress, self.summary, self.report = "running", None, {}, {}, None
        self.started_at, self.finished_at = utc_now(), None
        self.cancel = threading.Event()

    def set_progress(self, p):
        self.progress = dict(p)


def _cf_environments():
    try:
        data = loadconfig.read_config(CONFIG_PATH)
    except loadconfig.ConfigError:
        return []
    st = loadconfig.status(data)["core"]
    return [{"name": e, "configured": bool(st.get(e)), "production": e == "production"} for e in loadconfig.ENVIRONMENTS]


def _cf_http(env, secrets):
    """The HTTP client for one Core environment of config.json (base_url, api_path and the key). Plain AppError when it is not usable; never a secret in a message."""
    if env not in loadconfig.ENVIRONMENTS:
        raise AppError("Choose a Workfront environment from the list.")
    try:
        data = loadconfig.read_config(CONFIG_PATH)
        creds = loadconfig.credentials(data, "core", env)
    except loadconfig.ConfigError as e:
        raise AppError(loadconfig.redact(str(e), secrets))
    if creds is None:
        raise AppError("The Core environment %s is not configured in config.json (workfront.core.%s needs base_url, api_path and api_key)." % (env, env))
    if not creds.api_path:
        raise AppError("The Core settings for %s in config.json need an api_path that holds the API version, for example /attask/api/v21.0." % env)
    return workfronthttp.Http(creds, secrets)


def _cf_actor(body, what):
    actor = "".join(ch for ch in str(body.get("actor") or "") if ch >= " ").strip()[:80]
    if not actor:
        raise AppError("Enter your name before %s: it is written in the report." % what)
    return actor


def _cf_busy():
    j = CF["job"]
    return bool(j and j.status == "running")


def _cf_set_env(env):
    """Choosing another environment makes the scan stale: the per-row scan results are cleared, and a new scan is needed before anything is created."""
    if env != CF["env"]:
        CF["env"], CF["scan"] = env, None
        for r in CF["rows"]:
            r.update(parameterId="", lastUpdateDate="", status="", message="", checked=True)


def _cf_crosswalk_entries(env):
    try:
        with db() as conn:
            return corefields.Crosswalk(conn).entries(env)
    except AppError:
        return []


def _cf_state():
    job = CF["job"]
    # The job is read BEFORE the rows: a job sets its status last, so a status of "done" read first means the rows read next are final (the other order could show "done" with stale rows).
    jobs = None if not job else {"id": job.id, "op": job.op, "environment": job.env, "status": job.status, "error": job.error, "progress": dict(job.progress), "summary": job.summary,
                                 "started_at": job.started_at, "finished_at": job.finished_at, "report": job.report}
    running = bool(jobs and jobs["status"] == "running")
    scan, reports = CF["scan"], dict(CF["reports"])
    rows = [dict(r) for r in CF["rows"]]
    entries = _cf_crosswalk_entries(CF["env"]) if CF["env"] else []
    have = {(e["airtable_field_id"], e["workfront_name"]) for e in entries}
    for r in rows:
        r["in_crosswalk"] = (r["field_id"], r["name"]) in have
    complete = bool(scan and scan["env"] == CF["env"] and scan["complete"])
    return {"filename": CF["filename"], "environment": CF["env"], "rows": rows, "scan": scan, "scan_complete": complete, "reports": reports,
            "can_create": complete and not running and any(r["checked"] and not r["parameterId"] for r in rows),
            "create_blocker": _cf_create_blocker(complete, rows), "can_reset": complete and not running and any(r["parameterId"] for r in rows), "production_phrase": loadrun.PRODUCTION_PHRASE, "reset_phrase": corefields.RESET_PHRASE,
            "job": jobs}


def _cf_create_blocker(complete, rows):
    """Why CREATE NEW FIELDS is locked, in plain words, or '' when it is not locked for a reason the grid can explain (the page adds its own name and phrase reasons)."""
    if _cf_busy():
        return "An operation is running."
    if not complete:
        return ("Locked until CHECK FIELDS has completed for the chosen environment: the scan finds which names already exist in Workfront so they are not created twice. "
                "Press CHECK FIELDS and allow the scan. Uploading a new CSV with valid fields scans only those fields.")
    if not any(r["checked"] and not r["parameterId"] for r in rows):
        return "Nothing is waiting to be created: every ticked row already exists in Workfront, or no row is ticked."
    return ""


def api_corefields_setup(_q=None):
    with _cf_lock:
        try:
            with db():
                pass
            connected = True
        except AppError:
            connected = False
        return _lt_out({"environments": _cf_environments(), "db_connected": connected, "header": corefields.HEADER, "data_types": list(corefields.DATA_TYPES),
                        "display_types": list(corefields.DISPLAY_TYPES), "production_phrase": loadrun.PRODUCTION_PHRASE, "reset_phrase": corefields.RESET_PHRASE})


def api_corefields_template(_q=None):
    return (corefields.template_csv().encode("utf-8"), "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="core-fields-template.csv"'})


def api_corefields_state(_q=None):
    with _cf_lock:
        return _lt_out(_cf_state())


def api_corefields_upload(body):
    """Read and validate the CSV. Any problem refuses the whole file (the answer lists every problem with its row); a good file replaces the grid and clears the scan."""
    with _cf_lock:
        if _cf_busy():
            raise AppError("An operation is still running. Wait for it or cancel it before uploading another list.", 409)
        rows, problems = corefields.parse_upload(body.get("csv_base64"))
        if problems:
            raise AppError("The file was not loaded: %d problem(s) found. Fix them and upload it again." % len(problems), 400, {"problems": problems[:200], "problem_count": len(problems)})
        CF.update(rows=rows, filename=str(body.get("filename") or "")[:120], scan=None, reports={}, job=None, uploaded_at=utc_now())
        return _lt_out(_cf_state())


def api_corefields_environment(body):
    with _cf_lock:
        if _cf_busy():
            raise AppError("An operation is still running.", 409)
        env = str(body.get("environment") or "")
        if env not in loadconfig.ENVIRONMENTS:
            raise AppError("Choose a Workfront environment from the list.")
        _cf_set_env(env)
        return _lt_out(_cf_state())


def api_corefields_select(body):
    """Tick or untick rows. `checked` is {row number: true/false}; `all` ticks or unticks every row that has no parameterId. A row that already has a parameterId cannot be ticked."""
    with _cf_lock:
        if _cf_busy():
            raise AppError("An operation is still running.", 409)
        by_n = {r["n"]: r for r in CF["rows"]}
        if isinstance(body.get("all"), bool):
            for r in CF["rows"]:
                r["checked"] = body["all"] and not r["parameterId"]
        for k, v in (body.get("checked") or {}).items():
            r = by_n.get(int(k)) if str(k).isdigit() else None
            if r is not None and isinstance(v, bool):
                r["checked"] = v and not r["parameterId"]
        return _lt_out(_cf_state())


def _cf_write_report(job, status, rows, log, notes):
    secrets = _lt_secrets()
    redact = lambda t: scrub(loadconfig.redact(t, secrets))
    return corefields_report.write_report({"op": job.op, "env": job.env, "actor": job.actor, "reason": job.reason, "started_at": job.started_at, "finished_at": job.finished_at, "status": status,
                                           "error": job.error, "summary": job.summary, "rows": rows, "entries": log.entries, "notes": notes}, corefields_out_dir(), to_mhtml, REPORT_CSS, redact)


def _run_corefields_job(job):
    secrets = _lt_secrets()
    log = corefields.CallLog()
    rows = CF["rows"]
    notes = []
    final = "failed"                                          # job.status stays "running" until the report is written, so a poll never sees "done" without its report
    try:
        http = _cf_http(job.env, secrets)
        http.recorder, http.record_full = log, True
        with db(job.db_path) as conn:
            cw = corefields.Crosswalk(conn)
            if job.op == "scan":
                job.summary = corefields.scan(rows, http, log, job.cancel.is_set, job.set_progress)
                CF["scan"] = {"env": job.env, "complete": True, "at": utc_now(), "found": job.summary["found"]} if job.summary["complete"] else None
            elif job.op == "create":
                job.summary = corefields.create(rows, job.env, http, cw, log, job.cancel.is_set, job.set_progress)
            else:
                job.summary = corefields.reset(rows, job.env, http, cw, log, job.cancel.is_set, job.set_progress)
                CF["scan"] = None                            # what exists in Workfront changed: the next create needs a fresh scan
        s = job.summary
        final = "cancelled" if s.get("cancelled") else ("stopped on error" if s.get("error") else "done")
        if s.get("error"):
            job.error = "Stopped at row %s (%s): %s" % (s["error"]["row"], nr.ref(s["error"]["name"]), s["error"]["message"])
    except AppError as e:
        job.error = loadconfig.redact(e.message, secrets)
    except Exception as e:
        job.error = "Unexpected error: " + loadconfig.redact(loadrun.scrub(e), secrets)
        print(loadconfig.redact(scrub(traceback.format_exc()), secrets), file=sys.stderr)
    finally:
        job.finished_at = utc_now()
        try:
            job.report = _cf_write_report(job, final, [dict(r) for r in rows], log, notes)
            CF["reports"][job.op] = job.report
        except Exception as e:                                # the report is the record of what was sent: say so loudly if it cannot be written
            job.error = ((job.error + " ") if job.error else "") + "The report could not be written: " + loadconfig.redact(loadrun.scrub(e), secrets)
            print(loadconfig.redact(scrub(traceback.format_exc()), secrets), file=sys.stderr)
        job.status = final                                    # last: the report and the finish time are already in place


def _cf_start(op, body):
    with _cf_lock:
        if _cf_busy():
            raise AppError("An operation is already running. Wait for it or cancel it.", 409)
        if not CF["rows"]:
            raise AppError("Upload a list of fields first.")
        secrets = _lt_secrets()
        env = str(body.get("environment") or CF["env"] or "")
        _cf_http(env, secrets)                                # refuses an environment that is not configured, before anything is queued
        actor, reason = "", ""
        if op in ("create", "reset"):
            actor = _cf_actor(body, "creating fields" if op == "create" else "resetting fields")
        if op == "scan":
            if body.get("scan_ok") is not True:
                raise AppError("Confirm that Workfront may be scanned before anything is sent.")
        elif op == "create":
            scan = CF["scan"]
            if not (scan and scan["env"] == env and scan["complete"]):
                raise AppError("Scan Workfront first (CHECK FIELDS): creating is locked until a scan of %s has completed." % env)
            if not any(r["checked"] and not r["parameterId"] for r in CF["rows"]):
                raise AppError("No ticked row is waiting to be created.")
            if env == "production" and body.get("confirm_phrase") != loadrun.PRODUCTION_PHRASE:
                raise AppError("Production needs a deliberate extra step: type %s exactly." % loadrun.PRODUCTION_PHRASE)
        else:
            scan = CF["scan"]
            if not (scan and scan["env"] == env and scan["complete"]):
                raise AppError("Scan Workfront first (CHECK FIELDS): the reset deletes the fields the scan found, so it needs a completed scan of %s." % env)
            if body.get("confirm") is not True:
                raise AppError("Tick Confirm to unlock the reset before it runs.")
            reason = " ".join(str(body.get("reason") or "").split())[:300]
            if len(reason) < 3:
                raise AppError("Say why you are resetting these fields: the reason is written in the report.")
            if env == "production" and body.get("confirm_phrase") != corefields.RESET_PHRASE:
                raise AppError("Resetting in production needs a deliberate extra step: type %s exactly." % corefields.RESET_PHRASE)
            if not any(r["parameterId"] for r in CF["rows"]):
                raise AppError("None of the listed fields has a parameterId in %s, so there is nothing to delete. Scan first: a field that does not exist in Workfront has no parameterId." % env)
        _cf_set_env(env)
        job = CoreFieldsJob(op, env, actor, reason, STATE["db_path"])
        CF["job"] = job
    threading.Thread(target=_run_corefields_job, args=(job,), daemon=True).start()
    return {"started": True, "job_id": job.id}


def api_corefields_scan(body):
    return _cf_start("scan", body)


def api_corefields_create(body):
    return _cf_start("create", body)


def api_corefields_reset(body):
    return _cf_start("reset", body)


def api_corefields_cancel(_body=None):
    job = CF["job"]
    if not job or job.status != "running":
        raise AppError("Nothing is running.")
    job.cancel.set()
    return {"cancelling": True}


def api_corefields_crosswalk(q):
    """The crosswalk CSV: the listed fields in file order, then any other crosswalk row of the environment. Available at any time after an upload."""
    with _cf_lock:
        env = CF["env"] or (q.get("environment") or [""])[0]
        if env not in loadconfig.ENVIRONMENTS:
            raise AppError("Choose a Workfront environment first.")
        secrets = _lt_secrets()
        names = {b.get("baseId"): b.get("name") or "" for b in (load_config()[0].get("bases") or [])}
        with db() as conn:
            entries = corefields.Crosswalk(conn).entries(env)
            info = corefields.airtable_info(conn, {r["field_id"] for r in CF["rows"]} | {e["airtable_field_id"] for e in entries}, names)
        data = corefields.crosswalk_csv(CF["rows"], env, entries, info, lambda t: loadconfig.redact(t, secrets))
        return (data, "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="core-fields-crosswalk_%s_%s.csv"' % (env, _stamp())})


def api_corefields_report(q):
    """One report by plain file name, from out/corefields (never a path)."""
    name = (q.get("file") or [""])[0]
    if not COREFIELDS_FILE_RE.match(name):
        raise AppError("Not a report file name.", 404)
    path = os.path.join(corefields_out_dir(), name)
    if not os.path.isfile(path):
        raise AppError("That report file does not exist (it may have been deleted).", 404)
    with open(path, "rb") as f:
        data = f.read()
    return (data, "application/x-mimearchive", {"Content-Disposition": 'attachment; filename="%s"' % name})


# --------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------
# ---------------------------------------------------------------------------------------------------------------------------------------------------------------------
# Calculated fields (/calcfields): the preflight of Airtable formula fields into Core calculated fields (src/calcpreflight.py, tables from migration 027). READ-ONLY toward
# Workfront: nothing here calls Workfront or holds a token; it reads the schema and the crosswalks and saves runs and a person's approval. The push is a separate, later step.
CALC_RUN_RE = re.compile(r"^[0-9]{1,9}$")


def _cp(fn_, *a, **k):
    try:
        return fn_(*a, **k)
    except calcpreflight.PreflightError as e:
        raise AppError(e.message, e.status)


def _calc_run_id(src):
    raw = src.get("run_id") if isinstance(src, dict) else None
    raw = raw[0] if isinstance(raw, list) else raw
    raw = str(raw if raw is not None else "")
    if not CALC_RUN_RE.match(raw):
        raise AppError("Choose a preflight run.")
    return int(raw)


def _calc_forms_table(conn):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='calc_valid_forms'").fetchone())


def _calc_forms_load(conn):
    """Migration 028: when the table exists, the saved list is the list (read again each time the page loads, so a different database brings its own). Without the table the
    list stays in memory only."""
    if not _calc_forms_table(conn):
        return
    rows = conn.execute("SELECT category_id, name, uploaded_at, source_filename FROM calc_valid_forms ORDER BY position").fetchall()
    with _calc_lock:
        CALC.update(forms=[{"category_id": r[0], "name": r[1]} for r in rows], forms_filename=(rows[0][3] or "") if rows else "", forms_at=rows[0][2] if rows else None)


def api_calcfields_setup(_q=None):
    """The tables that have formula fields (abandoned ones left out), the environments and the displayType a calculated field gets."""
    try:
        with db() as conn:
            if not all(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone() for t in calcpreflight.TABLES):
                raise AppError("The calculated fields tables are not in this database yet (migration 027). Run python sql/apply_migrations.py on it, then connect again.", 409)
            _calc_forms_load(conn)
            rows = conn.execute("SELECT f.base_id, f.table_id, MAX(f.table_name), COUNT(*) FROM airtable_fields f LEFT JOIN field_names n ON n.airtable_field_id = f.field_id "
                                "WHERE f.data_type='formula' AND COALESCE(n.abandoned, 0)=0 GROUP BY f.base_id, f.table_id ORDER BY f.base_id, MAX(f.table_name), f.table_id").fetchall()
        tables, connected = [{"base_id": r[0], "table_id": r[1], "table_name": r[2], "formulas": r[3]} for r in rows], True
    except AppError as e:
        if e.status == 409:
            raise
        tables, connected = [], False
    return {"db_connected": connected, "tables": tables, "environments": list(loadconfig.ENVIRONMENTS), "display_type": calcpreflight.CALC_DISPLAY_TYPE, "forms": CALC["forms"],
            "forms_filename": CALC["forms_filename"], "forms_at": CALC["forms_at"], "production_phrase": loadrun.PRODUCTION_PHRASE}


def api_calcfields_preflight(body):
    """Run a preflight for one table and one custom form. Saves the run; sends nothing."""
    base = check_base_id(body.get("base_id"))
    table = str(body.get("table_id") or "")
    if not ID_SAFE_RE.match(table):
        raise AppError("Choose a table.")
    cid = str(body.get("category_id") or "").strip()
    listed = {f["category_id"]: f["name"] for f in CALC["forms"]}
    if not listed:
        raise AppError("Upload the list of valid forms first: the form must be chosen from it.", 409)
    if cid not in listed:
        raise AppError("That form is not on the list of valid forms. Choose one from the list, or upload a list that holds it.", 409)
    with db() as conn:
        run_id = _cp(calcpreflight.run, conn, str(body.get("environment") or ""), base, table, cid, listed[cid], body.get("actor"))
        return {"run_id": run_id, "report": _cp(calcpreflight.report, conn, run_id), "drift": _cp(calcpreflight.drift, conn, run_id)}


def api_calcfields_runs(q):
    """The saved runs for a table (newest first), with the count per status, so an earlier run can be opened again."""
    table = (q.get("table_id") or [""])[0]
    if not ID_SAFE_RE.match(table):
        raise AppError("Choose a table.")
    with db() as conn:
        runs = []
        for r in conn.execute("SELECT run_id, environment, category_id, category_name, run_at, run_by, state, approved_by, approved_at FROM calc_preflight_runs WHERE table_id=? ORDER BY run_id DESC LIMIT 50", (table,)).fetchall():
            counts = {s: n for s, n in conn.execute("SELECT status, COUNT(*) FROM calc_preflight_items WHERE run_id=? GROUP BY status", (r[0],))}
            runs.append(dict(zip(("run_id", "environment", "category_id", "category_name", "run_at", "run_by", "state", "approved_by", "approved_at"), r), counts=counts))
    return {"runs": runs}


def api_calcfields_report(q):
    with db() as conn:
        run_id = _calc_run_id(q)
        return {"run_id": run_id, "report": _cp(calcpreflight.report, conn, run_id), "drift": _cp(calcpreflight.drift, conn, run_id)}


def api_calcfields_approve(body):
    """A person approves a run: who, when and why are saved. Refused after drift, with nothing translatable, or when the run is not waiting for approval."""
    with db() as conn:
        run_id = _calc_run_id(body)
        res = _cp(calcpreflight.approve, conn, run_id, body.get("actor"), body.get("reason"))
        return dict(res, report=_cp(calcpreflight.report, conn, run_id), drift=[])


def _calc_cell(v):
    """A CSV cell for Excel: a text that starts with = + - @ or a control character is prefixed with an apostrophe so it is read as text, not run as a formula."""
    v = "" if v is None else str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


def api_calcfields_report_csv(q):
    """The report of one run as a CSV: field metadata, formula and expression text, statuses and reasons. No record value."""
    with db() as conn:
        run_id = _calc_run_id(q)
        rep = _cp(calcpreflight.report, conn, run_id)
    items = sorted(rep["translatable"] + [d for v in rep["blocked"].values() for d in v], key=lambda d: (d["push_order"] is None, d["push_order"] or 0, d["field_id"]))
    rows = [[d["field_id"], d["field_name"], d["status"], d["reason"], d["push_order"], d["target_name"], d["data_type"], d["display_type"], d["reuse_parameter_id"], d["source_formula"], d["expression"]] for d in items]
    body = _csv_bytes(["field_id", "field_name", "status", "reason", "push_order", "core_name", "dataType", "displayType", "shared_parameter_id", "airtable_formula", "workfront_expression"],
                      [[_calc_cell(c) for c in r] for r in rows])
    return (body, "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="calculated-fields-run%d_%s.csv"' % (run_id, _stamp())})


# ---- the list of valid forms, and the push
# The list of valid custom forms is kept in calc_valid_forms (migration 028; held in memory only on an older database without it). The tool reads or writes only a
# form whose ID is on it. The push runs as a background job with progress and Cancel; every Workfront call it makes is logged in calc_push_log.
CALC = {"forms": [], "forms_filename": "", "forms_at": None, "job": None}
_calc_lock = threading.RLock()


def _calc_form_ids():
    return [f["category_id"] for f in CALC["forms"]]


class CalcPushJob:
    def __init__(self, run_id, env, actor, item_ids, db_path):
        self.id = str(int(time.time() * 1000))
        self.run_id, self.env, self.actor, self.item_ids, self.db_path = run_id, env, actor, item_ids, db_path
        self.status, self.error, self.progress, self.summary = "running", None, {}, {}
        self.started_at, self.finished_at = utc_now(), None
        self.cancel = threading.Event()

    def set_progress(self, p):
        self.progress = dict(p)


def api_calcfields_forms_template(_q=None):
    return (calcforms.template_csv().encode("utf-8"), "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="valid-forms-template.csv"'})


def api_calcfields_forms_upload(body):
    """Read and validate the CSV of valid forms (category_id, name). Any problem refuses the whole file and lists every problem with its row; a good file replaces the list."""
    forms, problems = calcforms.parse_upload(body.get("csv_base64"))
    if problems:
        raise AppError("The file was not loaded: %d problem(s) found. Fix them and upload it again." % len(problems), 400, {"problems": problems[:200], "problem_count": len(problems)})
    name, when = str(body.get("filename") or "")[:120], utc_now()
    saved = False
    try:
        with db() as conn:
            if _calc_forms_table(conn):   # migration 028: keep the accepted list (all or nothing: the old list stays if this fails)
                with conn:
                    conn.execute("DELETE FROM calc_valid_forms")
                    conn.executemany("INSERT INTO calc_valid_forms (category_id, name, position, uploaded_at, source_filename) VALUES (?,?,?,?,?)",
                                     [(f["category_id"], f["name"], i, when, name) for i, f in enumerate(forms)])
                saved = True
    except AppError:
        pass   # no database connected: the list is still usable from memory
    with _calc_lock:
        CALC.update(forms=forms, forms_filename=name, forms_at=when)
        return {"forms": forms, "filename": name, "uploaded_at": when, "saved": saved}


def _calc_push_busy():
    j = CALC["job"]
    return bool(j and j.status == "running")


def api_calcfields_form_check(body):
    """One read-only GET of the form of a saved run, to see that it exists in Workfront and what it is called. Only a form on the list of valid forms can be read, and the call is
    written to the push log of that run. Needs the person's confirmation: it does contact Workfront."""
    if body.get("confirm") is not True:
        raise AppError("Confirm that Workfront may be read before anything is sent.")
    with db() as conn:
        run_id = _calc_run_id(body)
        run = _cp(calcpreflight._run_row, conn, run_id)
        listed = {f["category_id"]: f["name"] for f in CALC["forms"]}
        if run["category_id"] not in listed:
            raise AppError("The form %s is not on the list of valid forms. Upload the list that holds it first." % run["category_id"], 409)
        secrets = _lt_secrets()
        http = _cf_http(run["environment"], secrets)
        log = calcpush.CallLog(conn, run_id)
        http.recorder = log
        log.set("check_form")
        try:
            form = calcpush.read_form(http, run["category_id"])
        except workfronthttp.HttpError as e:
            raise AppError(loadconfig.redact(str(e), secrets), 502)
        except calcpush.PushError as e:
            raise AppError(e.message, e.status)
    return _lt_out({"run_id": run_id, "category_id": run["category_id"], "environment": run["environment"], "found_name": form["name"], "listed_name": listed[run["category_id"]],
                    "name_matches": form["name"].strip().casefold() == listed[run["category_id"]].strip().casefold(), "fields_on_form": len(form["associations"])})


def calcfields_out_dir():
    return os.path.join(BASE_DIR, "out", "calcfields")


def _calc_backup(run, raw):
    """Keep the form as it was read before the update (IDs, names and the settings of each field on it: metadata only), in out/calcfields."""
    os.makedirs(calcfields_out_dir(), exist_ok=True)
    path = os.path.join(calcfields_out_dir(), "FormBackup_run%d_%s_%s.json" % (run["run_id"], run["category_id"], datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")))
    with open(path, "w", encoding="utf-8") as f:
        json.dump(raw, f, indent=1, sort_keys=True)


def _run_calc_push(job):
    secrets = _lt_secrets()
    final = "failed"                                      # job.status stays "running" until everything is written, so a poll never sees "done" early
    try:
        http = _cf_http(job.env, secrets)
        with db(job.db_path) as conn:
            job.summary = calcpush.push(conn, job.run_id, http, _calc_form_ids(), job.cancel.is_set, job.set_progress, job.item_ids, backup=_calc_backup)
        s = job.summary
        final = "cancelled" if s.get("cancelled") else ("stopped on error" if s.get("fatal") else "done")
        if s.get("fatal"):
            job.error = "Stopped: " + s["fatal"]
    except calcpush.PushError as e:
        job.error = loadconfig.redact(e.message, secrets)
    except AppError as e:
        job.error = loadconfig.redact(e.message, secrets)
    except Exception as e:
        job.error = "Unexpected error: " + loadconfig.redact(loadrun.scrub(e), secrets)
        print(loadconfig.redact(scrub(traceback.format_exc()), secrets), file=sys.stderr)
    finally:
        job.finished_at = utc_now()
        job.status = final


def api_calcfields_push(body):
    """Start the push of an approved run (or resume one: only what is not done is sent; item_ids limits a retry to those items)."""
    with _calc_lock:
        if _calc_push_busy():
            raise AppError("A push is already running. Wait for it or cancel it.", 409)
        if body.get("confirm") is not True:
            raise AppError("Confirm the push before anything is sent.")
        actor = "".join(ch for ch in str(body.get("actor") or "") if ch >= " ").strip()[:40]
        if not actor:
            raise AppError("Enter your initials before pushing: they are recorded.")
        item_ids = body.get("item_ids")
        if item_ids is not None and not (isinstance(item_ids, list) and all(isinstance(x, int) and not isinstance(x, bool) for x in item_ids)):
            raise AppError("The items to retry must be a list of numbers.")
        with db() as conn:
            run_id = _calc_run_id(body)
            try:
                run = calcpush.check_ready(conn, run_id, _calc_form_ids())
            except calcpush.PushError as e:
                raise AppError(e.message, e.status)
        _cf_http(run["environment"], _lt_secrets())          # refuses an environment that is not configured, before anything is queued
        if run["environment"] == "production" and body.get("confirm_phrase") != loadrun.PRODUCTION_PHRASE:
            raise AppError("Production needs a deliberate extra step: type %s exactly." % loadrun.PRODUCTION_PHRASE)
        job = CalcPushJob(run_id, run["environment"], actor, item_ids, STATE["db_path"])
        CALC["job"] = job
    threading.Thread(target=_run_calc_push, args=(job,), daemon=True).start()
    return {"started": True, "job_id": job.id}


def api_calcfields_push_status(_q=None):
    j = CALC["job"]
    if j is None:
        return {"job": None}
    return _lt_out({"job": {"id": j.id, "run_id": j.run_id, "environment": j.env, "actor": j.actor, "status": j.status, "error": j.error, "progress": j.progress, "summary": j.summary,
                            "started_at": j.started_at, "finished_at": j.finished_at}})


def api_calcfields_push_cancel(_body=None):
    j = CALC["job"]
    if not j or j.status != "running":
        raise AppError("Nothing is running.")
    j.cancel.set()
    return {"cancelling": True}



# --------------------------------------------------------------------------
# Migration reports (/reports): what Git-R-Done put into one Planning stage's Workspace, from the database only (src/migrationreports.py). An overview page, and one zip
# with the five Stage 1 ingestion files, the load order report (the same files the Stage 1 page downloads, made by the same functions), the four maps, the type mapping, the names and types export,
# and, when the Workspace has Run everything runs, their runs and steps as CSV and the latest run's report (out/orchestrator/).
# Nothing is sent to Workfront or Airtable; names, IDs, types and counts only, never a record value, and every text passes the secret filter.
# --------------------------------------------------------------------------
def _mr_redact():
    secrets = _lt_secrets()
    return lambda t: scrub(loadconfig.redact(t, secrets))


def _mr_load_order_mode(conn):
    """The link-handling mode whose order equals the saved load order (the one Git-R-Done's table picker uses); Literal when none does."""
    saved = [(r["table_id"], r["load_order_sequence"]) for r in conn.execute("SELECT table_id, load_order_sequence FROM dependency_matrix ORDER BY load_order_sequence")]
    if saved:
        for mode in sorted(MODE_TEXT):
            try:
                if [(m["table_id"], m["load_order_sequence"]) for m in compute_graph(conn, mode)["matrix"]] == saved:
                    return mode
            except AppError:
                break
    return "literal"


def api_reports_setup(_q=None):
    with db() as conn:
        out = {"workspaces": migrationreports.workspaces(conn), "mode": _mr_load_order_mode(conn)}
    out["modes"] = [{"key": k, "name": MODE_TEXT[k][0]} for k in sorted(MODE_TEXT)]
    return _lt_out(out)


def _mr_facts(q):
    """The facts of the stage and Workspace the query names; both must be a pair Git-R-Done loaded into (no other value reaches the database)."""
    stage = loadconfig.planning_stage((q.get("stage") or [""])[0])
    ws = (q.get("workspace_id") or [""])[0].strip()
    cfg, _problem = load_config()
    names = {b.get("baseId"): b.get("name") or "" for b in cfg.get("bases") or [] if b.get("baseId")}
    with db() as conn:
        pairs = migrationreports.workspaces(conn)
        if not any(p["stage"] == stage and p["workspace_id"] == ws for p in pairs):
            raise AppError("No Git-R-Done record type is recorded for the Planning stage %s and Workspace %s. Pick one of the Workspaces listed on the page." % (stage or "(none)", ws or "(none)"))
        facts = migrationreports.collect(conn, stage, ws, names, emergency_out_dir())
        facts["recalc"] = _mr_recalc(conn, stage, ws, [b["base_id"] for b in facts["bases"]])
        facts["names"] = _names(migrationreports.names_facts, conn, [b["base_id"] for b in facts["bases"]])
        return facts


def _mr_recalc(conn, stage, ws, base_ids):
    """The recalculation candidates of every base loaded into the Workspace, with their choices (computed each time; nothing is sent anywhere)."""
    rows, decided = [], False
    for base in sorted(set(base_ids)):
        saved = recalcstore.latest(conn, base)
        decided = decided or bool(saved)
        try:
            got = recalcstore.status(_recalc_rows(conn, base, stage, ws), saved)
        except emergency.EmergencyError:
            got = []
        rows += [dict(r, base_id=base) for r in got]
    opened = [r for r in rows if r.get("saved") and r["decision"] == "rebuild_later" and not r["predates_change"]]
    return {"available": recalcstore.ready(conn), "rows": rows, "open": opened, "counts": recalcstore.counts(rows), "decided": decided}


def _mr_name(stage, ws):
    safe = lambda x: re.sub(r"[^A-Za-z0-9_-]", "", x or "")
    return "Migration-Reports_%s_%s_%s" % (safe(stage), safe(ws), _stamp())


def api_reports_overview(q):
    facts = _mr_facts(q)
    text = migrationreports.overview_html(facts, REPORT_CSS, utc_now(), os.path.basename(STATE["db_path"] or ""), (), _mr_redact())
    headers = {}
    if (q.get("download") or [""])[0]:
        headers["Content-Disposition"] = 'attachment; filename="%s_overview.html"' % _mr_name(facts["stage"], facts["workspace_id"])
    return (text.encode("utf-8"), "text/html; charset=utf-8", headers)


def api_reports_bundle(q):
    """One zip: the overview, the Stage 1 files, the load order report, the maps and the type mapping. Built in memory; nothing is written to disk."""
    facts = _mr_facts(q)
    mode = (q.get("mode") or [""])[0]
    if mode not in MODE_TEXT:
        with db() as conn:
            mode = _mr_load_order_mode(conn)
    redact = _mr_redact()

    def take(folder, fn, query):
        body, _ctype, heads = fn(query)
        return (folder + "/" + re.search(r'filename="([^"]+)"', heads["Content-Disposition"]).group(1), body)
    entries = [take("1_Ingestion", api_export_field_options, {}), take("1_Ingestion", api_export_tables, {}), take("1_Ingestion", api_export_views, {}),
               take("1_Ingestion", api_export_profile, {}), take("1_Ingestion", api_export_attachment_stats, {}),
               take("2_Load_order", api_report_mhtml, {"mode": [mode]})] + migrationreports.map_files(facts, redact) + migrationreports.names_files(facts, redact) + migrationreports.runall_files(facts, redact, runall_out_dir()) + migrationreports.recalc_files(facts, redact)
    notes = []
    for path, _data in entries:
        note = next((n for pat, n in migrationreports.FILE_NOTES if fnmatch.fnmatch(path, pat)), "")
        notes.append((path, note))
    notes.insert(0, migrationreports.FILE_NOTES[0])
    now = datetime.now(timezone.utc)
    page = migrationreports.overview_html(facts, REPORT_CSS, now.strftime("%Y-%m-%d %H:%M UTC"), os.path.basename(STATE["db_path"] or ""), notes, redact)
    entries.insert(0, ("00_Overview.html", page.encode("utf-8")))
    data = migrationreports.zip_bytes(entries, now.timetuple()[:6])
    return (data, "application/zip", {"Content-Disposition": 'attachment; filename="%s.zip"' % _mr_name(facts["stage"], facts["workspace_id"])})


HTML ="text/html; charset=utf-8"
JS = "application/javascript; charset=utf-8"
# Fixed list: a request path maps to one named file under web/ (pages/, js/, css/). Nothing from the request is ever joined into a file path.
STATIC = {"/": ("pages/setup.html", HTML), "/setup": ("pages/setup.html", HTML),
          "/stage1": ("pages/stage1.html", HTML), "/stage2": ("pages/stage2.html", HTML), "/stage3": ("pages/stage3.html", HTML), "/names": ("pages/names.html", HTML), "/datatypes": ("pages/datatypes.html", HTML), "/lookups": ("pages/lookups.html", HTML), "/postman": ("pages/postman.html", HTML), "/load": ("pages/load.html", HTML), "/loadtable": ("pages/loadtable.html", HTML), "/emergency": ("pages/emergency.html", HTML), "/runall": ("pages/runall.html", HTML), "/manualnextsteps": ("pages/manualnextsteps.html", HTML), "/manualnextsteps.js": ("js/manualnextsteps.js", JS), "/rekey": ("pages/rekey.html", HTML), "/fieldselect": ("pages/fieldselect.html", HTML), "/reports": ("pages/reports.html", HTML), "/corefields": ("pages/corefields.html", HTML), "/extractcsv": ("pages/extractcsv.html", HTML),
          "/log": ("pages/log.html", HTML),
          "/calcfields": ("pages/calcfields.html", HTML), "/calcfields.js": ("js/calcfields.js", JS),
          "/style.css": ("css/style.css", "text/css; charset=utf-8"),
          "/common.js": ("js/common.js", JS), "/setup.js": ("js/setup.js", JS),
          "/stage1.js": ("js/stage1.js", JS), "/stage2.js": ("js/stage2.js", JS), "/stage3.js": ("js/stage3.js", JS), "/names.js": ("js/names.js", JS), "/datatypes.js": ("js/datatypes.js", JS), "/lookups.js": ("js/lookups.js", JS), "/postman.js": ("js/postman.js", JS), "/load.js": ("js/load.js", JS), "/loadtable.js": ("js/loadtable.js", JS), "/emergency.js": ("js/emergency.js", JS), "/prune.js": ("js/prune.js", JS), "/recalc.js": ("js/recalc.js", JS), "/runall.js": ("js/runall.js", JS), "/rekey.js": ("js/rekey.js", JS), "/fieldselect.js": ("js/fieldselect.js", JS), "/reports.js": ("js/reports.js", JS), "/corefields.js": ("js/corefields.js", JS), "/extractcsv.js": ("js/extractcsv.js", JS), "/editor-kit.js": ("js/editor-kit.js", JS), "/log.js": ("js/log.js", JS)}
REDIRECTS = {"/index.html": "/"}  # the old single page; Setup is the home page now

GET_ROUTES = {"/api/status": api_status, "/api/fieldselect/setup": api_fieldselect_setup, "/api/fieldselect/overview": api_fieldselect_overview, "/api/db/counts": api_db_counts, "/api/schema": api_schema_view,
              "/api/depgraph": api_depgraph_view, "/api/links/directions": api_link_directions, "/api/records/registry": api_records_registry, "/api/records/view": api_records_view, "/api/core/targets": api_core_targets, "/api/records/attachments": api_records_attachments, "/api/field-writers": api_field_writers, "/api/postman/guide": api_postman_guide, "/api/sandbox-plan": api_sandbox_plan, "/api/postman/collection.json": api_postman_collection, "/api/export/field_writers.csv": api_export_field_writers, "/api/profile/status": api_profile_status, "/api/loadtable/setup": api_loadtable_setup, "/api/loadtable/status": api_loadtable_status,
              "/api/profile/results": api_profile_results, "/api/extract/files": api_extract_files, "/api/attachments/download-report": api_attachment_download_report, "/api/export/attachment_download_report.csv": api_export_attachment_download_report, "/api/calllog": api_calllog, "/api/runbook": api_runbook,
              "/api/report.html": api_report_html, "/api/report.mhtml": api_report_mhtml,
              "/api/export/load_order.csv": api_export_load_order, "/api/export/profile.csv": api_export_profile,
              "/api/export/field_options.csv": api_export_field_options,
              "/api/export/attachment_stats.csv": api_export_attachment_stats, "/api/attachments/stats": api_attachment_stats,
              "/api/export/views.csv": api_export_views, "/api/export/tables.csv": api_export_tables,
              "/api/forms/list": api_forms_list, "/api/forms/spec": api_forms_spec, "/api/forms/usage": api_forms_usage,
              "/api/forms/report.html": api_form_report_html, "/api/forms/report.mhtml": api_form_report_mhtml,
              "/api/forms/report/status": api_form_report_status,
              "/api/export/form_usage.csv": api_export_form_usage, "/api/export/form_links.csv": api_export_form_links,
              "/api/automations/list": api_automations_list, "/api/automations/spec": api_automations_spec,
              "/api/automations/usage": api_automations_usage, "/api/automations/report.html": api_auto_report_html,
              "/api/automations/report.mhtml": api_auto_report_mhtml, "/api/automations/report/status": api_auto_report_status,
              "/api/export/automation_usage.csv": api_export_automation_usage, "/api/export/automation_links.csv": api_export_automation_links,
              "/api/names/review": api_names_review, "/api/datatypes/review": api_datatypes_review, "/api/datatypes/connection-warnings": api_datatypes_connection_warnings, "/api/lookups/review": api_lookups_review, "/api/names/report": api_names_report,
              "/api/names/import-template.csv": api_names_import_template, "/api/names/export.csv": api_names_export,"/api/names/report.html": api_names_report_html, "/api/names/report.mhtml": api_names_report_mhtml,
              "/api/corefields/setup": api_corefields_setup, "/api/corefields/state": api_corefields_state, "/api/corefields/template.csv": api_corefields_template,
              "/api/corefields/crosswalk.csv": api_corefields_crosswalk, "/api/corefields/report": api_corefields_report,
              "/api/calcfields/setup": api_calcfields_setup, "/api/calcfields/forms/template.csv": api_calcfields_forms_template, "/api/calcfields/push/status": api_calcfields_push_status, "/api/calcfields/runs": api_calcfields_runs, "/api/calcfields/report": api_calcfields_report, "/api/calcfields/report.csv": api_calcfields_report_csv,
              "/api/emergency/setup": api_emergency_setup, "/api/emergency/status": api_emergency_status, "/api/emergency/formulas": api_emergency_formulas, "/api/emergency/revisit": api_emergency_revisit, "/api/emergency/failures": api_emergency_failures, "/api/emergency/link-failures": api_emergency_link_failures, "/api/emergency/report": api_emergency_report, "/api/prune/setup": api_prune_setup, "/api/prune/report": api_prune_report, "/api/prune/recalc.csv": api_prune_recalc_csv, "/api/planning/checklist": api_planning_checklist, "/api/manualnextsteps/list": api_manualnextsteps_list, "/api/runall/setup": api_runall_setup, "/api/runall/plan": api_runall_plan, "/api/runall/status": api_runall_status, "/api/runall/report": api_runall_report, "/api/rekey/setup": api_rekey_setup, "/api/rekey/status": api_rekey_status, "/api/rekey/report": api_rekey_report,
              "/api/reports/setup": api_reports_setup, "/api/reports/overview.html": api_reports_overview, "/api/reports/bundle.zip": api_reports_bundle}
POST_ROUTES = {"/api/db/connect": api_db_connect, "/api/db/create": api_db_create, "/api/db/update": api_db_update,
               "/api/schema/ingest": api_schema_ingest, "/api/schema/discard": api_schema_discard, "/api/depgraph/recompute": api_depgraph_recompute, "/api/links/directions/sync": api_link_directions_sync, "/api/records/register": api_records_register, "/api/core/object-type": api_core_object_type, "/api/core/parent": api_core_parent, "/api/field-writers/decide": api_field_writers_decide, "/api/field-writers/validate": api_field_writers_validate, "/api/links/directions/decide": api_link_directions_decide,
               "/api/extract/delete": api_extract_delete, "/api/profile/start": api_profile_start, "/api/profile/cancel": api_profile_cancel,
               "/api/loadtable/check": api_loadtable_check, "/api/loadtable/mapping": api_loadtable_mapping, "/api/loadtable/workspace": api_loadtable_workspace, "/api/loadtable/verify": api_loadtable_verify, "/api/loadtable/start": api_loadtable_start, "/api/loadtable/cancel": api_loadtable_cancel, "/api/corefields/upload": api_corefields_upload, "/api/corefields/environment": api_corefields_environment, "/api/corefields/select": api_corefields_select,
               "/api/calcfields/preflight": api_calcfields_preflight, "/api/calcfields/forms/upload": api_calcfields_forms_upload, "/api/calcfields/form/check": api_calcfields_form_check,
               "/api/calcfields/push": api_calcfields_push, "/api/calcfields/push/cancel": api_calcfields_push_cancel, "/api/calcfields/approve": api_calcfields_approve,
               "/api/corefields/scan": api_corefields_scan, "/api/corefields/create": api_corefields_create, "/api/corefields/reset": api_corefields_reset, "/api/corefields/cancel": api_corefields_cancel,
               "/api/emergency/start": api_emergency_start, "/api/emergency/links": api_emergency_links, "/api/emergency/diagnose": api_emergency_diagnose, "/api/emergency/link-diagnose": api_emergency_link_diagnose, "/api/emergency/reset": api_emergency_reset, "/api/emergency/flush": api_emergency_flush, "/api/emergency/forget": api_emergency_forget, "/api/emergency/cancel": api_emergency_cancel, "/api/prune/workspace": api_prune_workspace, "/api/prune/audit": api_prune_audit, "/api/prune/run": api_prune_run, "/api/prune/recalc": api_prune_recalc, "/api/prune/recalc/save": api_prune_recalc_save, "/api/runall/workspace": api_runall_workspace, "/api/runall/start": api_runall_start, "/api/runall/resume": api_runall_resume, "/api/runall/cancel": api_runall_cancel, "/api/runall/end": api_runall_end, "/api/runall/retry": api_runall_retry, "/api/runall/abandon": api_runall_abandon, "/api/runall/unabandon": api_runall_unabandon, "/api/rekey/check": api_rekey_check, "/api/fieldselect/preview": api_fieldselect_preview, "/api/fieldselect/remove": api_fieldselect_remove, "/api/fieldselect/restore": api_fieldselect_restore, "/api/fieldselect/scan": api_fieldselect_scan, "/api/rekey/run": api_rekey_run, "/api/rekey/cancel": api_rekey_cancel, "/api/extract-csv": api_extract_csv,
               "/api/forms/save": api_forms_save, "/api/forms/preview": api_forms_preview,
               "/api/automations/save": api_automations_save,
               "/api/names/preview": api_names_preview, "/api/datatypes/apply": api_datatypes_apply, "/api/lookups/assign": api_lookups_assign, "/api/lookups/unassign": api_lookups_unassign, "/api/lookups/rename": api_lookups_rename, "/api/lookups/delete": api_lookups_delete, "/api/datatypes/default": api_datatypes_default, "/api/datatypes/connection": api_datatypes_connection,
               "/api/datatypes/clear-invalid": api_datatypes_clear_invalid, "/api/names/settings": api_names_settings,
               "/api/names/tables/approve": api_names_tables_approve, "/api/names/tables/revoke": api_names_tables_revoke,
               "/api/names/tables/scope": api_names_tables_scope, "/api/names/descriptions": api_names_descriptions,
               "/api/names/fields/approve": api_names_fields_approve, "/api/names/fields/status": api_names_fields_status,
               "/api/names/fields/abandon": api_names_fields_abandon, "/api/names/fields/unabandon": api_names_fields_unabandon,
               "/api/names/import": api_names_import, "/api/names/compare": api_names_compare, "/api/select-values": api_select_values,
               "/api/names/groups/create": api_names_groups_create, "/api/names/groups/dissolve": api_names_groups_dissolve}


class Handler(BaseHTTPRequestHandler):
    server_version = "MigrationControl/1.0"

    def log_message(self, fmt, *args):  # keep the console quiet; never print headers
        pass

    def _send(self, status, payload, ctype="application/json; charset=utf-8", headers=None):
        data = payload if isinstance(payload, bytes) else scrub(json.dumps(payload)).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _guard(self, post):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        if host not in ("127.0.0.1", "localhost"):
            self._send(403, {"error": "Requests must use http://127.0.0.1 or http://localhost."})
            return False
        if post:
            origin = self.headers.get("Origin")
            if origin:
                o = urlparse(origin)
                if (o.hostname or "").lower() not in ("127.0.0.1", "localhost") or (o.port or 80) != self.server.server_port:
                    self._send(403, {"error": "Cross-site requests are not allowed."})
                    return False
            if not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
                self._send(415, {"error": "Requests must be JSON."})
                return False
        return True

    def _run(self, fn, arg):
        try:
            result = fn(arg)
            if isinstance(result, tuple):  # (bytes, content type, extra headers): the report downloads
                self._send(200, result[0], result[1], result[2])
            else:
                self._send(200, result)
        except AppError as e:
            self._send(e.status, dict({"error": e.message}, **e.extra))
        except sqlite3.Error as e:
            self._send(500, {"error": "Database error: %s" % scrub(e)})
        except Exception as e:
            print(scrub(traceback.format_exc()), file=sys.stderr)
            self._send(500, {"error": "Unexpected error: %s" % scrub(e)})

    def do_GET(self):
        if not self._guard(False):
            return
        u = urlparse(self.path)
        if u.path in REDIRECTS:
            self._send(302, b"", "text/plain; charset=utf-8", {"Location": REDIRECTS[u.path]})
            return
        if u.path in STATIC:
            name, ctype = STATIC[u.path]
            try:
                with open(os.path.join(BASE_DIR, "web", name), "rb") as f:
                    self._send(200, f.read(), ctype)
            except OSError:
                self._send(404, {"error": "%s is missing from the web folder." % name})
            return
        fn = GET_ROUTES.get(u.path)
        if not fn:
            self._send(404, {"error": "Not found."})
            return
        self._run(fn, parse_qs(u.query))

    def do_POST(self):
        if not self._guard(True):
            return
        fn = POST_ROUTES.get(urlparse(self.path).path)
        if not fn:
            self._send(404, {"error": "Not found."})
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n > MAX_BODY_BYTES:
            self._send(413, {"error": "That upload is too large (limit 25 MB)."})
            return
        try:
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            self._send(400, {"error": "The request was not valid JSON."})
            return
        self._run(fn, body)


def main():
    try:
        httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError:
        print("Port %d is already in use. Close the other program or run: PORT=8800 python server.py" % PORT)
        sys.exit(1)
    httpd.daemon_threads = True
    cfg, problem = load_config()
    print("Airtable migration control plane")
    print("  Open:  http://127.0.0.1:%d" % PORT)
    print("  Token: %s" % ("configured" if cfg["airtable_pat"] else "NOT configured (%s)" % problem))
    print("  Press Ctrl+C to stop.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
