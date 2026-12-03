"""Pure helpers: money parsing, text normalisation, PII masking, CSV-injection guard, encryption."""
import base64
import hashlib
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from cryptography.fernet import Fernet, InvalidToken

ZERO_DECIMAL = {"JPY", "UGX", "RWF", "KRW", "VND"}


def minor_exponent(currency):
    return 0 if currency.upper() in ZERO_DECIMAL else 2


def to_minor(value, currency="KES"):
    """Parse a money string/number into signed integer minor units. Raises ValueError on garbage."""
    if value is None:
        raise ValueError("empty amount")
    if isinstance(value, (int,)) and not isinstance(value, bool):
        d = Decimal(value)
    elif isinstance(value, float):
        d = Decimal(str(value))
    else:
        s = str(value).strip()
        if s == "":
            raise ValueError("empty amount")
        neg = False
        if s.startswith("(") and s.endswith(")"):
            neg, s = True, s[1:-1]
        s = re.sub(r"[A-Za-z$€£\s\u00a0]", "", s).replace(",", "")
        if s.endswith("-"):
            neg, s = True, s[:-1]
        if not re.fullmatch(r"[+-]?\d+(\.\d+)?", s):
            raise ValueError("invalid amount %r" % value)
        d = Decimal(s)
        if neg:
            d = -d
    try:
        q = (d * (10 ** minor_exponent(currency))).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise ValueError("invalid amount")
    return int(q)


def fmt_minor(minor, currency="KES"):
    e = minor_exponent(currency)
    sign = "-" if minor < 0 else ""
    m = abs(int(minor))
    if e == 0:
        return "%s%d" % (sign, m)
    return "%s%d.%02d" % (sign, m // 100, m % 100)


def norm_text(s):
    return re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9 ]", " ", (s or "").upper())).strip()


def norm_ref(s):
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


_PHONE = re.compile(r"(?<!\d)(?:\+?254|0)?[17]\d{8}(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_LONGNUM = re.compile(r"\d{6,}")


def mask_pii(text):
    """Mask phone numbers, e-mails and long digit runs (account / ID numbers) before external AI use."""
    if not text:
        return ""
    t = _EMAIL.sub("[EMAIL]", text)
    t = _PHONE.sub(lambda m: m.group(0)[:3] + "****" + m.group(0)[-2:], t)
    t = _LONGNUM.sub(lambda m: m.group(0)[:2] + "*" * (len(m.group(0)) - 4) + m.group(0)[-2:], t)
    return t


def mask_msisdn(s):
    s = re.sub(r"\D", "", str(s or ""))
    return (s[:5] + "****" + s[-3:]) if len(s) >= 9 else "****"


_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def csv_safe(v):
    """Neutralise spreadsheet formula injection in text cells (numbers pass through untouched)."""
    if isinstance(v, str) and v and v[0] in _FORMULA:
        return "'" + v
    return v


def sha256_hex(data):
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()


def _fernet(secret):
    key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
    return Fernet(key)


def encrypt_secret(plain, secret):
    return _fernet(secret).encrypt(plain.encode()).decode()


def decrypt_secret(token, secret):
    try:
        return _fernet(secret).decrypt(token.encode()).decode()
    except InvalidToken:
        raise ValueError("cannot decrypt secret (wrong APP_ENCRYPTION_KEY?)")
