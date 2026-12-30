import os
import sqlite3
from collections import defaultdict
from pathlib import Path

from .normalize import FIELDS, canonical, fold

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS client_values (
    client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    field TEXT NOT NULL,
    norm TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (client_id, field, norm)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_value ON client_values(field, norm, client_id);
CREATE TABLE IF NOT EXISTS name_tokens (
    token TEXT NOT NULL,
    client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    PRIMARY KEY (token,client_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_name_client ON name_tokens(client_id);
CREATE TABLE IF NOT EXISTS import_jobs (
    fingerprint TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    processed INTEGER NOT NULL DEFAULT 0,
    created INTEGER NOT NULL DEFAULT 0,
    matched INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    error TEXT
) WITHOUT ROWID;
"""
CONTACTS = {"telefono", "correo", "iban"}
IDENTITY = CONTACTS | {"dni", "nombre_completo", "nombre", "apellido", "apellido_1"}
NAME_FIELDS = {"nombre_completo", "nombre", "apellido", "apellido_1"}

def connect(path=None):
    path = Path(path or os.environ.get("MVP_DB", "data/clients.sqlite3"))
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn

def initialize(conn):
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)

def profile(conn, client_id):
    if not conn.execute("SELECT 1 FROM clients WHERE id=?", (client_id,)).fetchone():
        return None
    result = {"id": client_id, **{k: [] for k in FIELDS}}
    for row in conn.execute("SELECT field,value FROM client_values WHERE client_id=? ORDER BY field,norm", (client_id,)):
        result[row["field"]].append(row["value"])
    return result

def normalized_profile(conn, client_id):
    result = defaultdict(set)
    for row in conn.execute("SELECT field,norm FROM client_values WHERE client_id=?", (client_id,)):
        result[row["field"]].add(row["norm"])
    return result

def find_candidate(conn, incoming):
    """Only strong, corroborated matches can automatically join profiles."""
    candidates = defaultdict(set)
    for field in CONTACTS | {"dni"}:
        for norm in incoming.get(field, {}):
            rows = conn.execute("SELECT client_id FROM client_values WHERE field=? AND norm=? LIMIT 51", (field, norm)).fetchall()
            # A common/shared identifier is not reliable evidence.
            if len(rows) <= 50:
                for row in rows:
                    candidates[row[0]].add(field)
    eligible = []
    for cid, hits in candidates.items():
        existing = normalized_profile(conn, cid)
        new_dni = set(incoming.get("dni", {}))
        old_dni = existing["dni"]
        if new_dni and old_dni and new_dni != old_dni:
            continue
        if "dni" in hits and new_dni == old_dni and len(new_dni) == 1:
            eligible.append((2, cid))
            continue
        new_names = set(incoming.get("nombre_completo", {}))
        old_names = existing["nombre_completo"]
        same_name = bool(new_names & old_names)
        if new_names and old_names and not same_name:
            continue
        # A joint IBAN, shared phone or single email is not enough on its own.
        if (same_name and hits & CONTACTS) or len(hits & {"telefono", "correo"}) == 2:
            eligible.append((1, cid))
    if not eligible:
        return None
    best = max(score for score, _ in eligible)
    winners = [cid for score, cid in eligible if score == best]
    return winners[0] if len(winners) == 1 else None

def ingest(conn, incoming):
    if not (incoming.keys() & IDENTITY) or len(incoming.get("dni", {})) > 1:
        return "skipped"
    cid = find_candidate(conn, incoming)
    status = "matched" if cid is not None else "created"
    if cid is None:
        cid = conn.execute("INSERT INTO clients DEFAULT VALUES").lastrowid
    conn.executemany("INSERT OR IGNORE INTO client_values(client_id,field,norm,value) VALUES(?,?,?,?)",
                     ((cid, field, norm, value) for field, vals in incoming.items() for norm, value in vals.items()))
    conn.executemany("INSERT OR IGNORE INTO name_tokens(token,client_id) VALUES(?,?)",
                     ((token, cid) for field in NAME_FIELDS for norm in incoming.get(field, {})
                      for token in norm.split()))
    return status

def search(conn, query, field="all", region="ES", after=0, limit=30):
    if field != "all" and field not in FIELDS:
        raise ValueError("Campo desconocido")
    query = query.strip()
    if not 2 <= len(query) <= 512:
        raise ValueError("Introduce entre 2 y 512 caracteres")
    ids = set()
    fields = FIELDS if field == "all" else (field,)
    for key in fields:
        item = canonical(key, query, region)
        if not item:
            continue
        norm = item[0]
        if key in {"nombre_completo", "nombre", "apellido", "apellido_1", "calle", "calle_1", "banco", "pais"}:
            # Prefix range can use the index, avoiding a full wildcard scan.
            rows = conn.execute(
                "SELECT DISTINCT client_id FROM client_values WHERE field=? AND norm>=? AND norm<? AND client_id>? ORDER BY client_id LIMIT ?",
                (key, norm, norm + "\U0010ffff", after, limit + 1))
        else:
            rows = conn.execute("SELECT client_id FROM client_values WHERE field=? AND norm=? AND client_id>? ORDER BY client_id LIMIT ?",
                                (key, norm, after, limit + 1))
        ids.update(row[0] for row in rows)
    if field == "all" or field in NAME_FIELDS:
        tokens = list(dict.fromkeys(fold(query).split()))
        if tokens and len(tokens) <= 8:
            placeholders = ",".join("?" for _ in tokens)
            rows = conn.execute(f"""SELECT client_id FROM name_tokens
                  WHERE token IN ({placeholders}) AND client_id>?
                  GROUP BY client_id HAVING COUNT(*)=? ORDER BY client_id LIMIT ?""",
                  (*tokens, after, len(tokens), limit+1))
            ids.update(row[0] for row in rows)
    ordered = sorted(ids)
    return {"results": [profile(conn, cid) for cid in ordered[:limit]],
            "next": ordered[limit - 1] if len(ordered) > limit else None}

def merge(conn, keep, other):
    if keep == other:
        raise ValueError("Selecciona dos fichas diferentes")
    if not profile(conn, keep) or not profile(conn, other):
        raise ValueError("Ficha no encontrada")
    a = normalized_profile(conn, keep)["dni"]
    b = normalized_profile(conn, other)["dni"]
    if a and b and a != b:
        raise ValueError("DNI incompatibles: no se pueden unir")
    conn.execute("""INSERT OR IGNORE INTO client_values(client_id,field,norm,value)
                    SELECT ?,field,norm,value FROM client_values WHERE client_id=?""", (keep, other))
    conn.execute("INSERT OR IGNORE INTO name_tokens(token,client_id) SELECT token,? FROM name_tokens WHERE client_id=?", (keep, other))
    conn.execute("DELETE FROM clients WHERE id=?", (other,))
    return profile(conn, keep)

def stats(conn):
    # Aggregates over the small operational job table, not a scan of all client values.
    jobs = conn.execute("""SELECT status, count(*) AS jobs, sum(processed) AS processed,
                           sum(created) AS created, sum(matched) AS matched, sum(skipped) AS skipped
                           FROM import_jobs GROUP BY status""").fetchall()
    return {"jobs": [dict(j) for j in jobs],
            "errors": [r[0] for r in conn.execute("SELECT DISTINCT error FROM import_jobs WHERE status='failed' LIMIT 10")]}
