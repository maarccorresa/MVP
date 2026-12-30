import ipaddress
import re
import unicodedata
from collections import defaultdict

FIELDS = ("nombre_completo", "nombre", "apellido", "apellido_1", "telefono",
          "correo", "dni", "calle", "calle_1", "pais", "banco", "iban", "ip")

def fold(value):
    return " ".join("".join(c for c in unicodedata.normalize("NFKD", str(value))
                            if not unicodedata.combining(c)).casefold().split())

def header(value):
    return re.sub(r"[^a-z0-9]", "", fold(value))

ALIASES = {
    "nombre_completo": "nombrecompleto fullname full_name cliente customername nombrecliente nombreyapellidos",
    "nombre": "nombre name firstname givenname first_name",
    "apellido": "apellido lastname surname primerapellido surname1 apellidopaterno",
    "apellido_1": "apellido2 segundoapellido surname2 secondlastname apellidomaterno",
    "telefono": "telefono telefonos telefon tel phone phones mobile movil celular telephone phonenumber",
    "correo": "correo correos email emails mail correoelectronico emailaddress",
    "dni": "dni nie nif documento documentnumber nationalid numerodocumento",
    "calle": "calle street address direccion domicilio address1 calleprincipal",
    "calle_1": "calle1 calle2 street2 address2 direccion2 direccion1",
    "pais": "pais country countrycode countryname",
    "banco": "banco bank bankname entidadbancaria",
    "iban": "iban ibans ibannumber numeroiban cuentaiban bankiban",
    "ip": "ip ips ipaddress direccionip ipv4 ipv6",
}
LOOKUP = {header(a): k for k, words in ALIASES.items() for a in words.split()}
COUNTRIES = {"es": "España", "esp": "España", "espana": "España", "spain": "España",
             "fr": "Francia", "france": "Francia", "francia": "Francia",
             "pt": "Portugal", "portugal": "Portugal", "gb": "Reino Unido",
             "uk": "Reino Unido", "united kingdom": "Reino Unido",
             "us": "Estados Unidos", "usa": "Estados Unidos", "united states": "Estados Unidos",
             "de": "Alemania", "germany": "Alemania", "alemania": "Alemania",
             "it": "Italia", "italy": "Italia", "italia": "Italia"}
DNI_LETTERS = "TRWAGMYFPDXBNJZSQVHLCKE"
IBAN_LENGTHS = {"ES": 24, "FR": 27, "PT": 25, "DE": 22, "IT": 27, "GB": 22,
                "BE": 16, "NL": 18, "IE": 22, "CH": 21, "AT": 20}
PHONE_RULES = {"es": ("34", 9), "espana": ("34", 9), "spain": ("34", 9),
               "pt": ("351", 9), "portugal": ("351", 9),
               "us": ("1", 10), "estados unidos": ("1", 10),
               "fr": ("33", 9), "francia": ("33", 9)}

def field_map(keys, overrides=None):
    keys = list(keys)
    normalized = {header(k) for k in keys}
    result = {}
    for k in keys:
        h = header(k)
        if h == "apellido1":
            result[k] = "apellido_1" if "apellido" in normalized and "apellido2" not in normalized else "apellido"
        elif h in LOOKUP:
            result[k] = LOOKUP[h]
        elif k in FIELDS:
            result[k] = k
    for k, target in (overrides or {}).items():
        if target is None:
            result.pop(k, None)
        elif target in FIELDS:
            result[k] = target
        else:
            raise ValueError("Campo de mapeo desconocido")
    return result

def values(raw, field):
    if isinstance(raw, (list, tuple)):
        for item in raw:
            yield from values(item, field)
    elif isinstance(raw, (str, int)) and not isinstance(raw, bool):
        s = str(raw).strip()
        if field in {"telefono", "correo", "dni", "iban", "ip"}:
            yield from (part.strip() for part in re.split(r"[;|,\n]+", s))
        else:
            yield s

def canonical(field, raw, region="ES"):
    s = " ".join(str(raw).strip().split())
    if not s or len(s) > 512 or fold(s) in {"null", "none", "n/a", "nan", "-", "undefined"}:
        return None
    if field == "telefono":
        if not re.fullmatch(r"[+0-9 ().-]+", s):
            return None
        s = re.sub(r"[ ().-]", "", s)
        if s.startswith("00"):
            s = "+" + s[2:]
        if not s.startswith("+"):
            rule = PHONE_RULES.get(fold(region))
            if not rule or not s.isascii() or not s.isdigit():
                return None
            prefix, length = rule
            if len(s) == length:
                s = "+" + prefix + s
            elif s.startswith(prefix) and len(s) == len(prefix) + length:
                s = "+" + s
            else:
                return None
        if not re.fullmatch(r"\+[1-9][0-9]{6,14}", s) or (s.startswith("+34") and len(s) != 12):
            return None
    elif field == "correo":
        s = s.casefold()
        if not re.fullmatch(r"[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+", s):
            return None
    elif field == "dni":
        s = re.sub(r"[ .-]", "", s).upper()
        if re.fullmatch(r"[0-9]{8}[A-Z]", s):
            n = int(s[:8])
        elif re.fullmatch(r"[XYZ][0-9]{7}[A-Z]", s):
            n = int(str("XYZ".index(s[0])) + s[1:8])
        else:
            return None
        if DNI_LETTERS[n % 23] != s[-1]:
            return None
    elif field == "iban":
        s = re.sub(r"[ -]", "", s).upper()
        if not re.fullmatch(r"[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}", s):
            return None
        if s[:2] in IBAN_LENGTHS and len(s) != IBAN_LENGTHS[s[:2]]:
            return None
        digits = "".join(str(ord(c) - 55) if c.isalpha() else c for c in s[4:] + s[:4])
        if int(digits) % 97 != 1:
            return None
    elif field == "ip":
        try:
            s = str(ipaddress.ip_address(s))
        except ValueError:
            return None
    elif field == "pais":
        s = COUNTRIES.get(fold(s), s)
    return (fold(s), s)

def normalize(row, overrides=None, region="ES", banks=None):
    mapped = field_map(row.keys(), overrides)
    out = defaultdict(dict)
    for key, target in mapped.items():
        if target == "pais":
            for value in values(row.get(key), target):
                item = canonical(target, value)
                if item:
                    out[target][item[0]] = item[1]
    if len(out["pais"]) == 1:
        region = next(iter(out["pais"].values()))
    for key, target in mapped.items():
        for value in values(row.get(key), target):
            item = canonical(target, value, region)
            if item:
                out[target][item[0]] = item[1]
    if not out["nombre_completo"] and len(out["nombre"]) == 1 and len(out["apellido"]) == 1 and len(out["apellido_1"]) <= 1:
        full = " ".join(next(iter(out[k].values())) for k in ("nombre", "apellido", "apellido_1") if out[k])
        out["nombre_completo"][fold(full)] = full
    for iban in out["iban"].values():
        if iban.startswith("ES") and banks and iban[4:8] in banks:
            item = canonical("banco", banks[iban[4:8]])
            if item:
                out["banco"][item[0]] = item[1]
    return {k: v for k, v in out.items() if v}
