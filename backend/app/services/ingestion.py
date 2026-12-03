"""F1-F3: CSV/XLSX ingestion, canonical normalisation and idempotent imports.

Idempotency layers
  1. FILE level  : UNIQUE(org, source, sha256(file bytes)) - re-uploading the same file returns the original batch.
  2. ROW level   : UNIQUE(org, source, natural_key) with INSERT .. ON CONFLICT DO NOTHING - overlapping statements
                   never create duplicate transactions. natural_key = sha256(source|ref|utc time|amount|account|narration
                   |occurrence#) where occurrence# distinguishes genuinely identical rows inside ONE file.
Amounts are signed integer minor units (+ money in / - money out). Raw rows (incl. rejected ones) are retained.
"""
import csv
import io
import os
import re
import zipfile
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from flask import current_app
from sqlalchemy import insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from .. import audit, db
from ..models import ImportBatch, RawRow, Source, Transaction, utcnow
from ..security import ApiError
from ..utils import norm_ref, norm_text, sha256_hex, to_minor

ALLOWED_EXT = (".csv", ".xlsx")
MAX_XLSX_UNCOMPRESSED = 150 * 1024 * 1024  # decompression-bomb guard for .xlsx (zip) uploads
COLUMN_KEYS = {"ext_ref", "date", "amount", "credit", "debit", "counterparty", "narration", "account_ref", "currency"}
DEFAULT_DATE_FORMATS = ["%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S",
                        "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d-%b-%Y"]

TEMPLATES = {
    "mpesa": {"columns": {"ext_ref": "Receipt No.", "date": "Completion Time", "credit": "Paid In", "debit": "Withdrawn",
                          "counterparty": "Details", "narration": "Details"},
              "counterparty_regex": r"-\s*(.+)$", "timezone": "Africa/Nairobi",
              "date_formats": ["%d-%m-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M:%S"]},
    "bank": {"columns": {"ext_ref": "Reference", "date": "Date", "credit": "Credit", "debit": "Debit",
                         "counterparty": "Counterparty", "narration": "Description", "account_ref": "Account"},
             "timezone": "Africa/Nairobi", "date_formats": ["%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"]},
    "ledger": {"columns": {"ext_ref": "Reference", "date": "Date", "amount": "Amount", "counterparty": "Customer",
                           "narration": "Narration", "account_ref": "Account"},
               "timezone": "Africa/Nairobi", "date_formats": ["%Y-%m-%d", "%d/%m/%Y"]},
}

_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_REVERSAL = re.compile(r"\brevers(al|ed|e)\b", re.I)
_FEE = re.compile(r"\b(charge|charges|fee|fees|commission|levy|excise)\b", re.I)


def clean(s, maxlen):
    return _CTRL.sub("", str(s if s is not None else "")).strip()[:maxlen]


def validate_mapping(mapping, source_type):
    """Validate & normalise a mapping_json document. Raises ApiError(422)."""
    if mapping in (None, {}):
        mapping = TEMPLATES[source_type]
    if not isinstance(mapping, dict) or not isinstance(mapping.get("columns"), dict):
        raise ApiError("validation_error", "mapping_json must contain a 'columns' object", 422)
    cols = mapping["columns"]
    unknown = set(cols) - COLUMN_KEYS
    if unknown:
        raise ApiError("validation_error", "Unknown mapping column key(s): %s" % ", ".join(sorted(unknown)), 422)
    if not all(isinstance(v, str) and v.strip() for v in cols.values()):
        raise ApiError("validation_error", "Mapping column names must be non-empty strings", 422)
    if "date" not in cols:
        raise ApiError("validation_error", "Mapping requires a 'date' column", 422)
    if "amount" not in cols and not ("credit" in cols or "debit" in cols):
        raise ApiError("validation_error", "Mapping requires 'amount' or 'credit'/'debit' columns", 422)
    out = {"columns": {k: v.strip() for k, v in cols.items()},
           "timezone": mapping.get("timezone", "Africa/Nairobi"),
           "date_formats": mapping.get("date_formats") or DEFAULT_DATE_FORMATS}
    try:
        ZoneInfo(out["timezone"])
    except Exception:
        raise ApiError("validation_error", "Unknown timezone in mapping", 422)
    if not isinstance(out["date_formats"], list) or not all(isinstance(f, str) for f in out["date_formats"]):
        raise ApiError("validation_error", "date_formats must be a list of strptime formats", 422)
    rx = mapping.get("counterparty_regex")
    if rx:
        if not isinstance(rx, str) or len(rx) > 100 or re.search(r"[+*}]\)?[+*{]", rx):
            raise ApiError("validation_error", "counterparty_regex rejected (too long or nested quantifiers)", 422)
        try:
            re.compile(rx)
        except re.error:
            raise ApiError("validation_error", "counterparty_regex is not a valid regular expression", 422)
        out["counterparty_regex"] = rx
    return out


# ------------------------------------------------------------------ parsing
def parse_file(filename, data, max_rows):
    """Return (headers, [(row_number, {header: str})]). Raises ApiError for unusable files."""
    ext = os.path.splitext(filename.lower())[1]
    if ext not in ALLOWED_EXT:
        raise ApiError("unsupported_file", "Only .csv and .xlsx files are accepted", 415)
    if not data:
        raise ApiError("empty_file", "The uploaded file is empty", 422)
    rows = []
    if ext == ".xlsx":
        if data[:2] != b"PK" or not zipfile.is_zipfile(io.BytesIO(data)):
            raise ApiError("invalid_file", "File content is not a valid .xlsx workbook", 422)
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                total = sum(i.file_size for i in zf.infolist())
                if total > MAX_XLSX_UNCOMPRESSED or len(zf.infolist()) > 500:
                    raise ApiError("file_too_large", "Workbook expands to an unsafe size (decompression-bomb guard)", 413)
        except zipfile.BadZipFile:
            raise ApiError("invalid_file", "File content is not a valid .xlsx workbook", 422)
        from openpyxl import load_workbook
        try:
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            ws = wb.active
            it = ws.iter_rows(values_only=True)
            raw_headers = next(it, None)
            if raw_headers is None:
                raise ApiError("empty_file", "The workbook has no rows", 422)
            headers = [clean(h, 200) for h in raw_headers]
            for i, vals in enumerate(it, start=2):
                if all(v in (None, "") for v in vals):
                    continue
                rows.append((i, {h: v for h, v in zip(headers, vals) if h}))
                if len(rows) > max_rows:
                    raise ApiError("too_many_rows", "File exceeds the %d row limit" % max_rows, 413)
        except ApiError:
            raise
        except Exception:
            raise ApiError("invalid_file", "The workbook could not be read", 422)
        return [h for h in headers if h], rows
    if b"\x00" in data[:4096]:
        raise ApiError("invalid_file", "File content is not text CSV", 422)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    sample = text[:4096]
    try:
        delim = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        delim = ","
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    try:
        raw_headers = next(reader)
    except StopIteration:
        raise ApiError("empty_file", "The CSV has no rows", 422)
    headers = [clean(h, 200) for h in raw_headers]
    for i, vals in enumerate(reader, start=2):
        if not any(v.strip() for v in vals):
            continue
        rows.append((i, {h: v for h, v in zip(headers, vals) if h}))
        if len(rows) > max_rows:
            raise ApiError("too_many_rows", "File exceeds the %d row limit" % max_rows, 413)
    return [h for h in headers if h], rows


# ------------------------------------------------------------------ normalisation
def _parse_date(v, formats, tz):
    if isinstance(v, datetime):
        dt = v
    elif hasattr(v, "year") and not isinstance(v, str):  # date
        dt = datetime(v.year, v.month, v.day)
    else:
        s = str(v or "").strip()
        if not s:
            raise ValueError("missing date")
        dt = None
        for f in formats:
            try:
                dt = datetime.strptime(s, f)
                break
            except ValueError:
                continue
        if dt is None:
            raise ValueError("unparseable date %r" % s[:40])
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc)


def _cell(row, mapping, key):
    col = mapping["columns"].get(key)
    return row.get(col) if col else None


def normalise_row(row, mapping, default_currency):
    """Map a raw row to canonical fields or raise ValueError(message)."""
    tz = ZoneInfo(mapping["timezone"])
    occurred = _parse_date(_cell(row, mapping, "date"), mapping["date_formats"], tz)
    cur = clean(_cell(row, mapping, "currency") or default_currency, 3).upper() or default_currency
    if len(cur) != 3 or not cur.isalpha():
        raise ValueError("invalid currency")
    if "amount" in mapping["columns"]:
        amount = to_minor(_cell(row, mapping, "amount"), cur)
    else:
        cr, dr = _cell(row, mapping, "credit"), _cell(row, mapping, "debit")
        cr_m = to_minor(cr, cur) if str(cr if cr is not None else "").strip() else 0
        dr_m = to_minor(dr, cur) if str(dr if dr is not None else "").strip() else 0
        if cr_m == 0 and dr_m == 0:
            raise ValueError("no amount (credit and debit are both empty)")
        amount = abs(cr_m) - abs(dr_m)
    if amount == 0:
        raise ValueError("zero amount")
    narration = clean(_cell(row, mapping, "narration"), 1000)
    cp = clean(_cell(row, mapping, "counterparty"), 400)
    rx = mapping.get("counterparty_regex")
    if rx and cp:
        m = re.search(rx, cp)
        cp = m.group(1).strip() if m and m.groups() else ""
    ext_ref = clean(_cell(row, mapping, "ext_ref"), 120)
    kind = "reversal" if _REVERSAL.search(narration) else ("fee" if _FEE.search(narration) else "normal")
    return {"ext_ref": ext_ref, "amount_minor": amount, "currency": cur, "occurred_at": occurred,
            "counterparty": cp[:200], "narration": narration, "account_ref": clean(_cell(row, mapping, "account_ref"), 120),
            "kind": kind}


def natural_key_base(source_id, f):
    return "|".join([str(source_id), norm_ref(f["ext_ref"]), f["occurred_at"].strftime("%Y-%m-%dT%H:%M:%S"),
                     str(f["amount_minor"]), norm_text(f["account_ref"]), norm_text(f["narration"])])


def _json_safe(row):
    out = {}
    for k, v in row.items():
        out[str(k)] = v.isoformat() if hasattr(v, "isoformat") else (v if isinstance(v, (str, int, float, bool)) or v is None else str(v))
    return out


def batch_summary(b, duplicate_file=False):
    return {"batch_id": b.id, "status": b.status, "filename": b.filename, "total_rows": b.total_rows,
            "accepted": b.accepted_rows, "rejected": b.rejected_rows, "duplicates": b.duplicate_rows,
            "warnings": b.warning_count, "errors": (b.errors_json or [])[:50], "duplicate_file": duplicate_file}


def _store_file(org_id, content_hash, filename, data):
    base = os.path.join(current_app.config["UPLOAD_DIR"], str(org_id))
    os.makedirs(base, mode=0o700, exist_ok=True)
    ext = os.path.splitext(filename.lower())[1]
    path = os.path.join(base, content_hash + ext)
    if not os.path.exists(path):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
    return path


def import_file(org_id, source, user_id, filename, data, is_demo=False, actor_email="system"):
    """Import one statement/ledger file. Caller owns the transaction. Returns a summary dict."""
    from werkzeug.utils import secure_filename
    cfg = current_app.config
    filename = secure_filename(filename or "upload") or "upload"
    if len(data) > cfg["MAX_UPLOAD_MB"] * 1024 * 1024:
        raise ApiError("file_too_large", "File exceeds %d MB" % cfg["MAX_UPLOAD_MB"], 413)
    if not source.is_active:
        raise ApiError("source_inactive", "This source is inactive", 409)
    content_hash = sha256_hex(data)
    existing = db.session.execute(select(ImportBatch).where(
        ImportBatch.org_id == org_id, ImportBatch.source_id == source.id,
        ImportBatch.content_hash == content_hash)).scalar_one_or_none()
    if existing:
        return batch_summary(existing, duplicate_file=True)

    mapping = validate_mapping(source.mapping_json, source.source_type)
    headers, rows = parse_file(filename, data, cfg["MAX_IMPORT_ROWS"])
    hdr_set = {h.lower() for h in headers}
    needed = [mapping["columns"][k] for k in ("date", "amount", "credit", "debit") if k in mapping["columns"]]
    missing = [c for c in needed if c.lower() not in hdr_set]
    if missing:
        raise ApiError("mapping_mismatch", "Required column(s) not found in file: %s" % ", ".join(missing), 422,
                       {"missing_columns": missing, "file_columns": headers})
    # case-insensitive header resolution
    canon = {h.lower(): h for h in headers}
    mapping = dict(mapping)
    mapping["columns"] = {k: canon.get(v.lower(), v) for k, v in mapping["columns"].items()}

    storage_path = _store_file(org_id, content_hash, filename, data)
    batch = ImportBatch(org_id=org_id, source_id=source.id, uploaded_by=user_id, filename=filename,
                        content_hash=content_hash, storage_path=storage_path, status="processing", is_demo=is_demo,
                        total_rows=len(rows))
    sp = db.session.begin_nested()
    try:
        db.session.add(batch)
        db.session.flush()
        sp.commit()
    except IntegrityError:  # concurrent identical upload won the race
        sp.rollback()
        existing = db.session.execute(select(ImportBatch).where(
            ImportBatch.org_id == org_id, ImportBatch.source_id == source.id,
            ImportBatch.content_hash == content_hash)).scalar_one()
        return batch_summary(existing, duplicate_file=True)

    errors, raw_rows, txns, seen = [], [], [], {}
    warn = 0
    for rn, row in rows:
        try:
            f = normalise_row(row, mapping, source.currency)
            if f["currency"] != source.currency:
                warn += 1
            base = natural_key_base(source.id, f)
            n = seen.get(base, 0)
            seen[base] = n + 1
            f["natural_key"] = sha256_hex("%s#%d" % (base, n))
            raw_rows.append({"org_id": org_id, "batch_id": batch.id, "row_number": rn, "raw_json": _json_safe(row), "error": None})
            f["raw_json"] = _json_safe(row)
            txns.append(f)
        except ValueError as e:
            msg = str(e)[:200]
            raw_rows.append({"org_id": org_id, "batch_id": batch.id, "row_number": rn, "raw_json": _json_safe(row), "error": msg})
            if len(errors) < 200:
                errors.append({"row": rn, "error": msg})
    rejected = sum(1 for r in raw_rows if r["error"])
    if not txns:
        raise ApiError("no_valid_rows", "No valid rows found in the file", 422,
                       {"errors": errors[:50], "rejected": rejected})

    for i in range(0, len(raw_rows), 1000):
        db.session.execute(insert(RawRow), raw_rows[i:i + 1000])
    now = utcnow()
    inserted = 0
    for i in range(0, len(txns), 500):
        chunk = [dict(t, org_id=org_id, source_id=source.id, batch_id=batch.id, reconciliation_status="unmatched",
                      is_demo=is_demo, created_at=now) for t in txns[i:i + 500]]
        res = db.session.execute(pg_insert(Transaction).values(chunk).on_conflict_do_nothing(
            constraint="uq_txn_natural_key").returning(Transaction.id))
        inserted += len(res.all())
    batch.accepted_rows = inserted
    batch.duplicate_rows = len(txns) - inserted
    batch.rejected_rows = rejected
    batch.warning_count = warn
    batch.errors_json = errors
    batch.status = "completed" if rejected == 0 else "completed_with_errors"
    audit.log(org_id, "import.completed", "import_batch", batch.id,
              after={"filename": filename, "source_id": source.id, "accepted": inserted, "rejected": rejected,
                     "duplicates": batch.duplicate_rows, "sha256": content_hash}, actor_id=user_id, actor_email=actor_email)
    from . import webhooks
    webhooks.emit(org_id, "import.completed", {"batch_id": batch.id, "source_id": source.id, "accepted": inserted,
                                               "rejected": rejected, "duplicates": batch.duplicate_rows})
    return batch_summary(batch)
