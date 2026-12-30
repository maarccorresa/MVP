"""Streaming readers. SQL is parsed as text, never executed."""
import csv
import json
import re
import sqlite3
from pathlib import Path

from .normalize import field_map

EXTENSIONS = {".csv", ".tsv", ".txt", ".json", ".jsonl", ".ndjson", ".sql", ".db", ".sqlite", ".sqlite3"}
MAX_RECORD = 16 * 1024 * 1024
csv.field_size_limit(MAX_RECORD)

def delimited(path, mapping):
    with path.open(encoding=mapping.get("encoding", "utf-8-sig"), newline="") as stream:
        sample = stream.read(32768)
        stream.seek(0)
        if not sample.strip():
            return
        delimiter = mapping.get("delimiter")
        if not delimiter:
            try:
                delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
            except csv.Error:
                delimiter = ","
        reader = csv.reader(stream, delimiter=delimiter, strict=True)
        if mapping.get("header", True):
            columns = next(reader, [])
        else:
            columns = mapping.get("columns", [])
        if not columns or len(set(columns)) != len(columns):
            raise ValueError("Cabeceras ausentes o repetidas")
        if not field_map(columns, mapping.get("fields")):
            raise ValueError("Sin columnas reconocidas; configura el mapeo")
        for row in reader:
            if not row or not any(row):
                continue
            if len(row) != len(columns):
                raise ValueError("Número de columnas inesperado")
            yield dict(zip(columns, row))

def json_array(stream):
    """Read an array after its opening bracket, bounded by one record."""
    decoder = json.JSONDecoder()
    buf = ""
    eof = False
    def fill():
        nonlocal buf, eof
        chunk = stream.read(65536)
        eof = not chunk
        buf += chunk
        if len(buf) > MAX_RECORD:
            raise ValueError("Registro JSON demasiado grande")
    def trim():
        nonlocal buf
        while True:
            buf = buf.lstrip()
            if buf or eof:
                return
            fill()
    trim()
    if buf.startswith("]"):
        buf = buf[1:]
    else:
        while True:
            trim()
            while True:
                try:
                    value, end = decoder.raw_decode(buf)
                    break
                except json.JSONDecodeError:
                    if eof:
                        raise ValueError("JSON incompleto") from None
                    fill()
            if not isinstance(value, dict):
                raise ValueError("Se esperaba un objeto por registro")
            buf = buf[end:]
            yield value
            trim()
            if buf.startswith("]"):
                buf = buf[1:]
                break
            if not buf.startswith(","):
                raise ValueError("Separador JSON incorrecto")
            buf = buf[1:]
    trim()
    if buf:
        raise ValueError("Datos después del array JSON")

def json_records(path, mapping):
    with path.open(encoding=mapping.get("encoding", "utf-8-sig")) as stream:
        if path.suffix.lower() in {".jsonl", ".ndjson"}:
            for line in stream:
                if not line.strip():
                    continue
                if len(line) > MAX_RECORD:
                    raise ValueError("Registro JSON demasiado grande")
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError("Se esperaba un objeto por línea")
                yield row
            return
        first = stream.read(1)
        while first and first.isspace():
            first = stream.read(1)
        if not first:
            return
        if first == "[":
            yield from json_array(stream)
        elif first == "{":
            # Small wrapped arrays are supported; large exports must use arrays or JSONL.
            raw = first + stream.read(MAX_RECORD)
            if len(raw) >= MAX_RECORD:
                raise ValueError("JSON envolvente grande: convierte a JSONL o array")
            obj = json.loads(raw)
            key = mapping.get("json_key")
            if key:
                records = obj.get(key)
                if not isinstance(records, list):
                    raise ValueError("Clave JSON no contiene un array")
            else:
                records = [obj]
            for row in records:
                if not isinstance(row, dict):
                    raise ValueError("Registro JSON no válido")
                yield row
        else:
            raise ValueError("Formato JSON no reconocido")

def sqlite_records(path, mapping):
    # Read-only; no user SQL is executed, only generated SELECT statements.
    uri = path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA trusted_schema=OFF")
        tables = conn.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%' AND sql NOT LIKE 'CREATE VIRTUAL TABLE%'")
        names = [row[0] for row in tables]
        selected = mapping.get("table")
        if selected and selected not in names:
            raise ValueError("Tabla no encontrada")
        for name in names:
            if selected and name != selected:
                continue
            quoted = '"' + name.replace('"', '""') + '"'
            cursor = conn.execute(f"SELECT * FROM {quoted}")
            if not field_map([col[0] for col in cursor.description], mapping.get("fields")):
                continue
            for row in cursor:
                yield dict(row)
    finally:
        conn.close()

IDENT = r'(?:`[^`]+`|"[^"]+"|\[[^\]]+\]|[A-Za-z_][\w$]*)'
INSERT = re.compile(r'^\s*INSERT\s+INTO\s+(' + IDENT + r'(?:\.' + IDENT + r')?)(?:\s*\(([^()]*)\))?\s+VALUES\s*', re.I)
SQL_TOKEN = re.compile(r"\s*(?:(?P<string>'(?:''|\\.|[^'\\])*')|(?P<number>[+-]?\d+(?:\.\d+)?)|(?P<null>NULL\b)|(?P<symbol>[(),]))", re.I | re.S)

def sql_statements(stream):
    buf = []
    quote = False
    escaped = False
    for line in stream:
        if not buf and (not line.strip() or line.lstrip().startswith(("--", "#"))):
            continue
        for char in line:
            buf.append(char)
            if len(buf) > MAX_RECORD:
                raise ValueError("Sentencia SQL demasiado grande; exporta por lotes menores")
            if escaped:
                escaped = False
            elif quote and char == "\\":
                escaped = True
            elif char == "'":
                quote = not quote
            elif char == ";" and not quote:
                yield "".join(buf[:-1])
                buf.clear()
        if buf and len(buf) < 4096 and not "".join(buf).strip():
            buf.clear()
    if quote:
        raise ValueError("Cadena SQL incompleta")
    if buf and "".join(buf).strip():
        yield "".join(buf)

def sql_records(path, mapping):
    seen = False
    with path.open(encoding=mapping.get("encoding", "utf-8-sig")) as stream:
        for statement in sql_statements(stream):
            # Ignore ordinary DDL/transaction statements and comments without executing them.
            statement = re.sub(r"^\s*(?:/\*.*?\*/\s*|--[^\n]*\n\s*)*", "", statement, flags=re.S)
            match = INSERT.match(statement)
            if not match:
                if re.match(r"\s*(INSERT|COPY|REPLACE)\b", statement, re.I):
                    raise ValueError("Formato INSERT/COPY no soportado")
                continue
            table = match[1].split(".")[-1].strip('`"[]')
            if mapping.get("table") and table != mapping["table"]:
                continue
            columns = ([c.strip().strip('`"[]') for c in match[2].split(",")]
                       if match[2] else mapping.get("columns"))
            if not columns:
                raise ValueError("INSERT sin columnas: indica columns en el mapeo")
            if not field_map(columns, mapping.get("fields")):
                continue
            seen = True
            body = statement[match.end():].strip()
            pos = 0
            def token():
                nonlocal pos
                t = SQL_TOKEN.match(body, pos)
                if not t:
                    raise ValueError("Valor SQL no soportado")
                pos = t.end()
                return t
            while pos < len(body):
                if token()["symbol"] != "(":
                    raise ValueError("Tupla SQL esperada")
                row = []
                while True:
                    item = token()
                    if item["string"] is not None:
                        val = item["string"][1:-1].replace("''", "'")
                        if mapping.get("mysql_backslash", False):
                            val = re.sub(r"\\(.)", lambda m: {"n": "\n", "r": "\r", "t": "\t", "0": "\x00"}.get(m[1], m[1]), val)
                        elif "\\" in val:
                            raise ValueError("Indica mysql_backslash para escapes del volcado")
                        row.append(val)
                    elif item["number"] is not None:
                        row.append(item["number"])
                    elif item["null"] is not None:
                        row.append(None)
                    else:
                        raise ValueError("Valor SQL no soportado")
                    sep = token()["symbol"]
                    if sep == ")":
                        break
                    if sep != ",":
                        raise ValueError("Separador SQL incorrecto")
                if len(row) != len(columns):
                    raise ValueError("Número de columnas SQL inesperado")
                yield dict(zip(columns, row))
                if pos < len(body) and token()["symbol"] != ",":
                    raise ValueError("Separador SQL incorrecto")
    if not seen:
        raise ValueError("No hay INSERT con columnas reconocidas")

def records(path, mapping=None):
    path = Path(path)
    mapping = mapping or {}
    ext = path.suffix.lower()
    if ext in {".csv", ".tsv", ".txt"}:
        yield from delimited(path, mapping)
    elif ext in {".json", ".jsonl", ".ndjson"}:
        yield from json_records(path, mapping)
    elif ext in {".db", ".sqlite", ".sqlite3"}:
        yield from sqlite_records(path, mapping)
    elif ext == ".sql":
        yield from sql_records(path, mapping)
    else:
        raise ValueError("Formato no soportado")
