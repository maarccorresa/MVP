import csv
import fcntl
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

from .importers import EXTENSIONS, ImportFormatError, records
from .normalize import normalize
from .store import connect, initialize, ingest

BATCH = 1000

def import_options(path):
    config = Path(os.environ.get("MVP_CONFIG", "config"))
    sidecar = config / (path.name + ".map.json")
    mapping = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.is_file() else {}
    bankfile = config / "banks.json"
    banks = json.loads(bankfile.read_text(encoding="utf-8")) if bankfile.is_file() else {}
    return mapping, banks

def fingerprint(path, mapping, banks, region):
    h = hashlib.sha256()
    h.update(json.dumps([mapping, banks, region], sort_keys=True).encode())
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()

def safe_error(exc):
    # Only the reader's fixed messages may be stored; no source values.
    if isinstance(exc, ImportFormatError):
        return str(exc)
    if isinstance(exc, UnicodeError):
        return "Codificación incorrecta; indica encoding en el mapeo."
    if isinstance(exc, csv.Error):
        return "Texto delimitado incorrecto; revisa separadores y comillas."
    if isinstance(exc, json.JSONDecodeError):
        return "JSON incorrecto; revisa la estructura del archivo."
    if isinstance(exc, sqlite3.DatabaseError):
        return "Error de base de datos SQLite; verifica el formato y el espacio disponible."
    if isinstance(exc, OSError):
        return "No se pudo leer el archivo."
    return "Formato, contenido o mapeo incompatible. Revisa las instrucciones del README."

def import_file(conn, path, mapping=None, banks=None, region="ES"):
    path = Path(path)
    mapping = mapping or {}
    banks = banks or {}
    key = fingerprint(path, mapping, banks, region)
    job = conn.execute("SELECT * FROM import_jobs WHERE fingerprint=?", (key,)).fetchone()
    if job and job["status"] == "done":
        return dict(job)
    with conn:
        conn.execute("""INSERT INTO import_jobs(fingerprint,status) VALUES(?,'running')
                        ON CONFLICT(fingerprint) DO UPDATE SET status='running',error=NULL""", (key,))
    start = job["processed"] if job else 0
    batch = []
    def flush():
        if not batch:
            return
        counts = {"created": 0, "matched": 0, "skipped": 0}
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            for entry in batch:
                counts[ingest(conn, entry)] += 1
            conn.execute("""UPDATE import_jobs SET processed=processed+?,created=created+?,
                          matched=matched+?,skipped=skipped+? WHERE fingerprint=?""",
                         (len(batch), counts["created"], counts["matched"], counts["skipped"], key))
        batch.clear()
    try:
        for i, row in enumerate(records(path, mapping)):
            if i < start:
                continue
            batch.append(normalize(row, mapping.get("fields"), mapping.get("region", region), banks))
            if len(batch) >= BATCH:
                flush()
        flush()
        with conn:
            conn.execute("UPDATE import_jobs SET status='done' WHERE fingerprint=?", (key,))
    except Exception as exc:
        # A previously committed batch remains consistent with its checkpoint.
        with conn:
            conn.execute("UPDATE import_jobs SET status='failed',error=? WHERE fingerprint=?", (safe_error(exc), key))
    return dict(conn.execute("SELECT * FROM import_jobs WHERE fingerprint=?", (key,)).fetchone())

def watch():
    root = Path(os.environ.get("MVP_IMPORTS", "imports"))
    db = Path(os.environ.get("MVP_DB", "data/clients.sqlite3"))
    conn = connect(db)
    # One writer worker; prevents competing job checkpoints.
    with db.with_suffix(".worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        initialize(conn)
        observed = {}
        handled = {}
        while True:
            if os.environ.get("MVP_AUTO_IMPORT", "1") != "1":
                time.sleep(3)
                continue
            for path in sorted(root.glob("*")):
                if path.suffix.lower() not in EXTENSIONS or path.is_symlink() or not path.is_file():
                    continue
                try:
                    stat = path.stat()
                    stamp = (stat.st_size, stat.st_mtime_ns)
                    # Process only files unchanged across polling cycles.
                    if observed.get(path) != stamp:
                        observed[path] = stamp
                        continue
                    mapping, banks = import_options(path)
                    region = os.environ.get("MVP_REGION", "ES")
                    setting = json.dumps([mapping, banks, region], sort_keys=True)
                    signature = (stamp, setting)
                    if handled.get(path) == signature:
                        continue
                    result = import_file(conn, path, mapping, banks, region)
                    handled[path] = signature
                    print("Import:", result["status"], "rows:", result["processed"], flush=True)
                except Exception:
                    # No path, exception details, or record values in logs.
                    print("Import configuration/read error; check local files.", flush=True)
            time.sleep(3)
