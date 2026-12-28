#!/usr/bin/env python3
"""shop_assistant.py - a WhatsApp employee for a small shop.

A shop in a governorate gets the same twenty questions on WhatsApp every day:
what is on the menu, how much is it, are you open, where are you, and can I order.
This answers them, takes the order, keeps it, and hands the customer to a human
when it does not understand - instead of leaving them on read.

It is rule based on purpose: no model, no API key, no internet. The shop's own
products and prices are the only facts it knows, and it says so when it does not
know something.

Run:
    python3 shop_assistant.py demo
    python3 shop_assistant.py --db shop.db shop init --name "كشري التحرير" --delivery-fee 10
    python3 shop_assistant.py --db shop.db say --phone 01011112222 --text "عايز ٢ كشري"
    python3 shop_assistant.py --db shop.db serve --port 8000
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

__version__ = "1.0.0"

PI = 100


class ShopError(ValueError):
    """Something the shop asked for cannot be done, with a message that says why."""


# ==============================================================================
# ARABIC, THE WAY PEOPLE ACTUALLY TYPE IT
# ==============================================================================

_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789.")
_DIACRITICS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
_LETTERS = (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ٱ", "ا"), ("ى", "ي"),
            ("ئ", "ي"), ("ؤ", "و"), ("ة", "ه"))

#: Egyptian numbers, because "كشري ب خمسه وعشرين" is how an order arrives.
_WORD_NUMBERS = {
    "صفر": 0, "واحد": 1, "واحده": 1, "اتنين": 2, "اثنين": 2, "تلاته": 3, "ثلاثه": 3,
    "اربعه": 4, "خمسه": 5, "سته": 6, "سبعه": 7, "تمانيه": 8, "تسعه": 9, "عشره": 10,
    "عشرين": 20, "تلاتين": 30, "اربعين": 40, "خمسين": 50, "ميه": 100,
}


def normalize(text: str) -> str:
    """Fold a message so spelling variants still match.

    "عايز ٢ كشري" and "عايز 2 كشرى" and "عايز ٢ كِشري" all come out the same.
    """
    if text is None:
        return ""
    text = str(text).translate(_ARABIC_DIGITS)
    text = _DIACRITICS.sub("", text)
    for source, target in _LETTERS:
        text = text.replace(source, target)
    text = re.sub(r"[^\w\s\u0600-\u06FF]", " ", text)
    text = re.sub(r"\s+", " ", text).strip().lower()
    # "الكشري" and "كشري" are the same dish: drop the definite article per word.
    return " ".join(word[2:] if word.startswith("ال") and len(word) > 3 else word
                    for word in text.split())


def words(text: str) -> List[str]:
    return [word for word in normalize(text).split() if word]


def parse_qty(text: str) -> Optional[int]:
    """The quantity in a message: digits first, then Egyptian number words."""
    for token in normalize(text).split():
        if token.isdigit():
            value = int(token)
            if 1 <= value <= 50:
                return value
    for token in normalize(text).split():
        if token in _WORD_NUMBERS:
            value = _WORD_NUMBERS[token]
            if 1 <= value <= 50:
                return value
    return None


def parse_money(text) -> int:
    """Read a price in EGP into piasters."""
    raw = str(text).strip().replace(",", "").replace("ج.م", "").replace("EGP", "").strip()
    if not raw:
        raise ShopError("empty price")
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ShopError("cannot read %r as a price" % (text,)) from None
    if value < 0:
        raise ShopError("a price cannot be negative")
    return int((value * PI).to_integral_value(rounding="ROUND_HALF_UP"))


def format_money(piasters: int) -> str:
    pounds, rest = divmod(int(piasters), PI)
    return "%s.%02d" % (format(pounds, ","), rest)


# ==============================================================================
# WHAT THE CUSTOMER MEANS
# ==============================================================================

GREETINGS = ("سلام", "السلام عليكم", "ازيك", "اهلا", "هاي", "hello", "hi", "صباح الخير", "مساء الخير")
MENU_WORDS = ("منيو", "المنيو", "عندك ايه", "عندكم ايه", "ايه اللي عندك", "menu", "الاصناف", "اكل ايه")
PRICE_WORDS = ("بكام", "بكم", "سعر", "الاسعار", "price", "بكام ده", "بكام دا")
ORDER_WORDS = ("عايز", "عاوز", "اطلب", "محتاج", "هات", "ابعت", "order", "احجز")
STATUS_WORDS = ("طلبي فين", "فين طلبي", "الاوردر", "حالة الطلب", "وصل فين", "status", "طلبي", "اوردرى", "اوردری")
CANCEL_WORDS = ("الغي", "الغاء", "مش عايز", "بلاش", "cancel", "الغيه")
HOURS_WORDS = ("فاتحين", "مواعيد", "بتقفلوا", "بتفتحوا", "امتى", "hours", "شغالين", "مفتوحين")
PLACE_WORDS = ("فين", "العنوان", "مكانكم", "لوكيشن", "address", "location")
HUMAN_WORDS = ("حد يكلمني", "عايز حد", "موظف", "انسان", "بني ادم", "human", "مسؤول", "شكوى", "اشتكي")
THANKS_WORDS = ("شكرا", "متشكر", "تسلم", "thanks", "thank you")
YES_WORDS = ("ايوه", "ايوة", "اه", "تمام", "ماشي", "موافق", "اكيد", "yes", "ok", "اوك", "خلاص", "ايوا")
NO_WORDS = ("لا", "لأ", "مش", "بلاش", "no", "مش عايز")


def detect_intent(text: str) -> str:
    """One label per message. Order matters: cancel beats everything."""
    key = normalize(text)
    if not key:
        return "empty"
    if any(normalize(word) == key or normalize(word) in key for word in CANCEL_WORDS):
        return "cancel"
    if any(normalize(word) in key for word in STATUS_WORDS):
        return "status"
    if any(normalize(word) in key for word in HUMAN_WORDS):
        return "human"
    if any(normalize(word) in key for word in HOURS_WORDS):
        return "hours"
    if any(normalize(word) in key for word in PLACE_WORDS):
        return "place"
    if any(normalize(word) in key for word in PRICE_WORDS):
        return "price"
    if any(normalize(word) in key for word in MENU_WORDS):
        return "menu"
    if any(normalize(word) in key for word in ORDER_WORDS):
        return "order"
    if key in (normalize(word) for word in YES_WORDS):
        return "yes"
    if key in (normalize(word) for word in NO_WORDS):
        return "no"
    if any(normalize(word) in key for word in THANKS_WORDS):
        return "thanks"
    if any(normalize(word) in key for word in GREETINGS):
        return "greeting"
    return "unknown"


# ==============================================================================
# THE DATABASE
# ==============================================================================

SCHEMA = """
CREATE TABLE IF NOT EXISTS shop (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    hours TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    delivery_fee_piasters INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    price_piasters INTEGER NOT NULL,
    aliases TEXT NOT NULL DEFAULT '',
    available INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY,
    phone TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL UNIQUE REFERENCES customers(id),
    state TEXT NOT NULL DEFAULT 'idle',
    draft TEXT NOT NULL DEFAULT '{}',
    misses INTEGER NOT NULL DEFAULT 0,
    handoff INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    items_total_piasters INTEGER NOT NULL,
    delivery_fee_piasters INTEGER NOT NULL,
    total_piasters INTEGER NOT NULL,
    address TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS order_items (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    product_id INTEGER REFERENCES products(id),
    name_snapshot TEXT NOT NULL,
    unit_price_piasters INTEGER NOT NULL,
    qty INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    direction TEXT NOT NULL,
    body TEXT NOT NULL,
    intent TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""

ORDER_STATUSES = ("new", "confirmed", "out_for_delivery", "done", "cancelled")
STATUS_AR = {"new": "جديد", "confirmed": "اتأكد", "out_for_delivery": "مع المندوب",
             "done": "اتسلّم", "cancelled": "اتلغى"}


def now_iso(moment=None) -> str:
    return (moment or datetime.now()).replace(microsecond=0).isoformat(sep=" ")


def connect(path) -> sqlite3.Connection:
    path = Path(path)
    if path.parent and not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(SCHEMA)
    return con


# ==============================================================================
# THE SHOP AND ITS PRODUCTS
# ==============================================================================

@dataclass(frozen=True)
class Shop:
    id: int
    name: str
    hours: str
    address: str
    phone: str
    delivery_fee_piasters: int


@dataclass(frozen=True)
class Product:
    id: int
    name: str
    price_piasters: int
    aliases: str
    available: bool

    @property
    def alias_list(self) -> List[str]:
        return [part.strip() for part in self.aliases.split(",") if part.strip()]


def set_shop(con, name: str, hours: str = "", address: str = "", phone: str = "",
             delivery_fee: str = "0") -> Shop:
    name = (name or "").strip()
    if not name:
        raise ShopError("the shop needs a name")
    try:
        fee = parse_money(delivery_fee) if str(delivery_fee).strip() not in ("", "0") else 0
    except ShopError as error:
        raise ShopError(str(error)) from None
    con.execute("DELETE FROM shop")
    con.execute("INSERT INTO shop (name, hours, address, phone, delivery_fee_piasters, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (name, (hours or "").strip(), (address or "").strip(), (phone or "").strip(),
                 fee, now_iso()))
    con.commit()
    return get_shop(con)


def get_shop(con) -> Shop:
    row = con.execute("SELECT * FROM shop LIMIT 1").fetchone()
    if row is None:
        raise ShopError("no shop yet: run 'shop init --name \"...\"' first")
    return Shop(id=row["id"], name=row["name"], hours=row["hours"], address=row["address"],
                phone=row["phone"], delivery_fee_piasters=row["delivery_fee_piasters"])


def add_product(con, name: str, price: str, aliases: str = "") -> Product:
    name = (name or "").strip()
    if not name:
        raise ShopError("a product needs a name")
    try:
        price_piasters = parse_money(price)
    except ShopError as error:
        raise ShopError(str(error)) from None
    if price_piasters <= 0:
        raise ShopError("a product price must be more than zero")
    get_shop(con)
    try:
        cur = con.execute(
            "INSERT INTO products (name, price_piasters, aliases, created_at) VALUES (?, ?, ?, ?)",
            (name, price_piasters, (aliases or "").strip(), now_iso()))
    except sqlite3.IntegrityError:
        raise ShopError("there is already a product called %r" % name) from None
    con.commit()
    return get_product(con, cur.lastrowid)


def get_product(con, product_id: int) -> Product:
    row = con.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if row is None:
        raise ShopError("no product with id %s" % product_id)
    return Product(id=row["id"], name=row["name"], price_piasters=row["price_piasters"],
                   aliases=row["aliases"], available=bool(row["available"]))


def list_products(con, available_only: bool = True) -> List[Product]:
    sql = "SELECT * FROM products"
    if available_only:
        sql += " WHERE available = 1"
    sql += " ORDER BY id"
    return [Product(id=row["id"], name=row["name"], price_piasters=row["price_piasters"],
                    aliases=row["aliases"], available=bool(row["available"]))
            for row in con.execute(sql)]


def set_product_available(con, product_id: int, available: bool) -> Product:
    get_product(con, product_id)
    con.execute("UPDATE products SET available = ? WHERE id = ?",
                (1 if available else 0, product_id))
    con.commit()
    return get_product(con, product_id)


def match_products(con, text: str) -> List[Product]:
    """Every product the message could mean, best first.

    Three passes: the whole message is a name or an alias, then a name or alias
    appears inside the message, then the words overlap enough.
    """
    key = normalize(text)
    if not key:
        return []
    products = list_products(con)
    exact = [p for p in products
             if key == normalize(p.name) or key in (normalize(a) for a in p.alias_list)]
    if exact:
        return exact
    inside = [p for p in products
              if normalize(p.name) in key
              or any(normalize(alias) in key for alias in p.alias_list)]
    if inside:
        return sorted(inside, key=lambda p: -len(normalize(p.name)))
    wanted = set(words(text))
    scored = []
    for product in products:
        tokens = set(words(product.name)) | {w for alias in product.alias_list for w in words(alias)}
        if not tokens:
            continue
        overlap = len(wanted & tokens)
        if overlap:
            scored.append((overlap / len(tokens), product))
    scored.sort(key=lambda pair: -pair[0])
    return [product for score, product in scored if score >= 0.5]


def extract_items(con, text: str) -> List[Tuple["Product", int]]:
    """Every product the message asks for, with its quantity, in the order written.

    "عايز ٢ كشري وسط وكمان رز بلبن" is one order with two lines. A longer name
    beats a shorter one that starts at the same place, so "كشري كبير" is not
    read as the alias "كشري".
    """
    key = normalize(text)
    candidates = []
    for product in list_products(con):
        for name in [normalize(product.name)] + [normalize(a) for a in product.alias_list]:
            if not name:
                continue
            start = key.find(name)
            if start < 0:
                continue
            qty = 1
            for token in reversed(key[:start].split()[-3:]):
                if token.isdigit() and 1 <= int(token) <= 50:
                    qty = int(token)
                    break
                if token in _WORD_NUMBERS and 1 <= _WORD_NUMBERS[token] <= 50:
                    qty = _WORD_NUMBERS[token]
                    break
            candidates.append((start, len(name), product, qty))
    candidates.sort(key=lambda row: (row[0], -row[1]))
    taken = set()
    accepted: List[Tuple[Product, int]] = []
    for start, length, product, qty in candidates:
        span = set(range(start, start + length))
        if span & taken:
            continue
        if any(existing.id == product.id for existing, _ in accepted):
            continue
        taken |= span
        accepted.append((product, qty))
    return accepted


# ==============================================================================
# THE CONVERSATION
# ==============================================================================

@dataclass
class Reply:
    text: str
    intent: str = ""
    order_code: str = ""
    handoff: bool = False


def _customer(con, phone: str) -> sqlite3.Row:
    phone = (phone or "").strip()
    if not phone:
        raise ShopError("a message needs a phone number")
    row = con.execute("SELECT * FROM customers WHERE phone = ?", (phone,)).fetchone()
    if row is None:
        con.execute("INSERT INTO customers (phone, created_at) VALUES (?, ?)", (phone, now_iso()))
        con.commit()
        row = con.execute("SELECT * FROM customers WHERE phone = ?", (phone,)).fetchone()
    con.execute("INSERT OR IGNORE INTO conversations (customer_id, updated_at) VALUES (?, ?)",
                (row["id"], now_iso()))
    con.commit()
    return row


def _conversation(con, customer_id: int) -> sqlite3.Row:
    row = con.execute("SELECT * FROM conversations WHERE customer_id = ?",
                      (customer_id,)).fetchone()
    if row is None:
        con.execute("INSERT INTO conversations (customer_id, updated_at) VALUES (?, ?)",
                    (customer_id, now_iso()))
        con.commit()
        row = con.execute("SELECT * FROM conversations WHERE customer_id = ?",
                          (customer_id,)).fetchone()
    return row


def _save_state(con, customer_id: int, state: str, draft: dict, misses: int, handoff: bool) -> None:
    con.execute("UPDATE conversations SET state = ?, draft = ?, misses = ?, handoff = ?,"
                " updated_at = ? WHERE customer_id = ?",
                (state, json.dumps(draft, ensure_ascii=False), misses, 1 if handoff else 0,
                 now_iso(), customer_id))
    con.commit()


def _log(con, customer_id: int, direction: str, body: str, intent: str = "") -> None:
    con.execute("INSERT INTO messages (customer_id, direction, body, intent, created_at)"
                " VALUES (?, ?, ?, ?, ?)", (customer_id, direction, body, intent, now_iso()))
    con.commit()


def _menu_text(con) -> str:
    products = list_products(con)
    if not products:
        return "المنيو فاضي دلوقتي، هكلم صاحب المكان يظبطه."
    lines = ["المنيو:"]
    for product in products:
        lines.append("• %s — %s جنيه" % (product.name, format_money(product.price_piasters)))
    shop = get_shop(con)
    if shop.delivery_fee_piasters:
        lines.append("التوصيل: %s جنيه." % format_money(shop.delivery_fee_piasters))
    return "\n".join(lines)


def _code(con) -> str:
    import secrets
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    for _ in range(50):
        code = "".join(secrets.choice(alphabet) for _ in range(4))
        if con.execute("SELECT 1 FROM orders WHERE code = ?", (code,)).fetchone() is None:
            return code
    raise ShopError("could not find a free order code")


def _draft_total(con, items: Sequence[dict]) -> Tuple[int, int, int]:
    items_total = 0
    for item in items:
        product = get_product(con, item["product_id"])
        items_total += product.price_piasters * item["qty"]
    fee = get_shop(con).delivery_fee_piasters
    return items_total, fee, items_total + fee


def _summary(con, items: Sequence[dict]) -> str:
    lines = []
    for item in items:
        product = get_product(con, item["product_id"])
        lines.append("• %s ×%d = %s جنيه" % (
            product.name, item["qty"],
            format_money(product.price_piasters * item["qty"])))
    items_total, fee, total = _draft_total(con, items)
    if fee:
        lines.append("التوصيل: %s جنيه" % format_money(fee))
    lines.append("الإجمالي: %s جنيه" % format_money(total))
    return "\n".join(lines)


def _place_order(con, customer_id: int, items: Sequence[dict], address: str) -> str:
    items_total, fee, total = _draft_total(con, items)
    code = _code(con)
    con.execute("BEGIN")
    try:
        cur = con.execute(
            "INSERT INTO orders (code, customer_id, items_total_piasters, delivery_fee_piasters,"
            " total_piasters, address, status, created_at) VALUES (?, ?, ?, ?, ?, ?, 'new', ?)",
            (code, customer_id, items_total, fee, total, address.strip(), now_iso()))
        order_id = cur.lastrowid
        for item in items:
            product = get_product(con, item["product_id"])
            con.execute(
                "INSERT INTO order_items (order_id, product_id, name_snapshot,"
                " unit_price_piasters, qty) VALUES (?, ?, ?, ?, ?)",
                (order_id, product.id, product.name, product.price_piasters, item["qty"]))
        con.commit()
    except Exception:
        con.rollback()
        raise
    return code


def last_order(con, customer_id: int) -> Optional[sqlite3.Row]:
    return con.execute(
        "SELECT * FROM orders WHERE customer_id = ? ORDER BY id DESC LIMIT 1",
        (customer_id,)).fetchone()


def handle(con, phone: str, text: str, now: Optional[datetime] = None) -> Reply:
    """One incoming message in, one reply out. The whole employee is this function."""
    shop = get_shop(con)
    customer = _customer(con, phone)
    conversation = _conversation(con, customer["id"])
    state = conversation["state"]
    draft = json.loads(conversation["draft"] or "{}")
    misses = conversation["misses"]
    handoff = bool(conversation["handoff"])
    intent = detect_intent(text)
    _log(con, customer["id"], "in", text, intent)

    def answer(reply: Reply, new_state: str = "idle", new_draft: Optional[dict] = None,
               new_misses: int = 0, new_handoff: Optional[bool] = None) -> Reply:
        _log(con, customer["id"], "out", reply.text, reply.intent or intent)
        _save_state(con, customer["id"], new_state, new_draft or {}, new_misses,
                    handoff if new_handoff is None else new_handoff)
        reply.handoff = handoff if new_handoff is None else new_handoff
        return reply

    if state == "address" and intent not in ("cancel", "status", "human"):
        # In this state the message is the address, whatever words it happens to use.
        address = re.sub(r"^\s*(العنوان|عنواني|address)\s*[:：-]?\s*", "", text.strip(),
                         flags=re.I) or text.strip()
        draft["address"] = address
        code = _place_order(con, customer["id"], draft.get("items") or [], draft["address"])
        return answer(Reply("تمام، الأوردر %s اتسجل ✅\nالعنوان: %s\n%s" % (
            code, draft["address"], _summary(con, draft.get("items") or [])),
            "order", code), "idle", {})

    if handoff and intent not in ("status", "cancel"):
        return answer(Reply("وصلتني رسالتك، وحد من الفريق هيرد عليك في أقرب وقت.", "handoff"),
                      state, draft, misses, True)

    if intent == "greeting":
        return answer(Reply("أهلاً بيك في %s 👋\nتحب تشوف المنيو؟ اكتب \"المنيو\"." % shop.name,
                            "greeting"), state, draft)

    if intent == "menu":
        return answer(Reply(_menu_text(con), "menu"), state, draft)

    if intent == "price":
        quoted = extract_items(con, text)
        if not quoted:
            quoted = [(product, 1) for product in match_products(con, text)[:3]]
        if quoted:
            lines = ["%s بـ %s جنيه." % (product.name, format_money(product.price_piasters))
                     for product, _ in quoted]
            return answer(Reply("\n".join(lines), "price"), state, draft)
        return answer(Reply(_menu_text(con), "price"), state, draft)

    if intent == "hours":
        if shop.hours:
            return answer(Reply("مواعيدنا: %s." % shop.hours, "hours"), state, draft)
        return answer(Reply("المواعيد مش مكتوبة عندي، هسأل صاحب المكان.", "hours"), state, draft)

    if intent == "place":
        if shop.address:
            return answer(Reply("مكاننا: %s." % shop.address, "place"), state, draft)
        return answer(Reply("العنوان مش مكتوب عندي، هسأل صاحب المكان.", "place"), state, draft)

    if intent == "human":
        return answer(Reply("تمام، بلغت حد من الفريق وهيرد عليك هنا.", "human"),
                      state, draft, misses, True)

    if intent == "status":
        order = last_order(con, customer["id"])
        if order is None:
            return answer(Reply("مفيش أوردر باسمك لحد دلوقتي. تحب تطلب؟ اكتب \"المنيو\".",
                                "status"), state, draft)
        return answer(Reply("آخر أوردر ليك %s: %s.\n%s" % (
            order["code"], STATUS_AR.get(order["status"], order["status"]),
            "الإجمالي %s جنيه." % format_money(order["total_piasters"])), "status"), state, draft)

    if intent == "cancel":
        order = last_order(con, customer["id"])
        if order is None or order["status"] in ("done", "cancelled"):
            return answer(Reply("مفيش أوردر مفتوح تلغيه.", "cancel"), state, draft)
        con.execute("UPDATE orders SET status = 'cancelled' WHERE id = ?", (order["id"],))
        con.commit()
        return answer(Reply("تمام، ألغيت الأوردر %s." % order["code"], "cancel"), "idle", {})

    if intent == "thanks":
        return answer(Reply("العفو، تحت أمرك في أي وقت.", "thanks"), state, draft)

    # --- ordering: a small state machine -------------------------------------
    if intent == "order" or state in ("qty", "choosing", "confirm", "address"):
        if state == "confirm" and intent == "yes":
            items = draft.get("items") or []
            if shop.delivery_fee_piasters and not draft.get("address"):
                return answer(Reply("ابعتلي العنوان بالتفصيل عشان المندوب يوصلك.", "address"),
                              "address", draft)
            code = _place_order(con, customer["id"], items, draft.get("address", ""))
            return answer(Reply("تمام، الأوردر %s اتسجل ✅\n%s\nهنكلمك لما يخرج." % (
                code, _summary(con, items)), "order", code), "idle", {})

        if state == "confirm" and intent == "no":
            return answer(Reply("خلاص، لغيت الطلب. تحب حاجة تانية؟", "order"), "idle", {})

        if state == "address":
            draft["address"] = re.sub(
                r"^\s*(العنوان|عنواني|address)\s*[:：-]?\s*", "", text.strip(),
                flags=re.I) or text.strip()
            code = _place_order(con, customer["id"], draft.get("items") or [], draft["address"])
            return answer(Reply("تمام، الأوردر %s اتسجل ✅\nالعنوان: %s\n%s" % (
                code, draft["address"], _summary(con, draft.get("items") or [])),
                "order", code), "idle", {})

        if state == "choosing" and draft.get("options"):
            options = [get_product(con, product_id) for product_id in draft["options"]]
            key = normalize(text)
            picked = [p for p in options if normalize(p.name) == key or key in normalize(p.name)]
            if not picked:
                digits = [t for t in key.split() if t.isdigit()]
                if digits and 1 <= int(digits[0]) <= len(options):
                    picked = [options[int(digits[0]) - 1]]
            if picked:
                product = picked[0]
                qty = parse_qty(text) or draft.get("qty") or 1
                items = draft.get("items") or []
                items.append({"product_id": product.id, "qty": qty})
                draft = {"items": items}
                return answer(Reply("تمام:\n%s\nأأكد الأوردر؟ (ايوه / لا)" % _summary(con, items),
                                    "order"), "confirm", draft)

        picked = extract_items(con, text)
        if picked:
            items = list(draft.get("items") or [])
            for product, qty in picked:
                items.append({"product_id": product.id, "qty": qty})
            return answer(Reply("تمام:\n%s\nأأكد الأوردر؟ (ايوه / لا)" % _summary(con, items),
                                "order"), "confirm", {"items": items})

        found = match_products(con, text)
        qty = parse_qty(text)
        if not found:
            misses += 1
            if misses >= 2:
                return answer(Reply("مش عارف أفهم طلبك. هبعت حد من الفريق يرد عليك.", "unknown"),
                              "idle", {}, 0, True)
            return answer(Reply("مش لاقي الصنف ده في المنيو. تحب تشوف المنيو؟\n" + _menu_text(con),
                                "unknown"), "idle", {}, misses)
        if len(found) > 1:
            draft = {"options": [p.id for p in found[:5]], "qty": qty or 1}
            lines = ["عندنا أكتر من حاجة بالاسم ده، تقصد أنهي؟"]
            for index, product in enumerate(found[:5], start=1):
                lines.append("%d) %s — %s جنيه" % (index, product.name,
                                                   format_money(product.price_piasters)))
            return answer(Reply("\n".join(lines), "order"), "choosing", draft)
        product = found[0]
        if qty is None:
            return answer(Reply("تمام، %s. عايز كام؟" % product.name, "order"),
                          "qty", {"options": [product.id]})
        items = (draft.get("items") or [])
        items.append({"product_id": product.id, "qty": qty})
        draft = {"items": items}
        return answer(Reply("تمام:\n%s\nأأكد الأوردر؟ (ايوه / لا)" % _summary(con, items),
                            "order"), "confirm", draft)

    # --- nothing understood ---------------------------------------------------
    misses += 1
    if misses >= 2:
        return answer(Reply("مش عارف أفهم رسالتك. هبعت حد من الفريق يرد عليك.", "unknown"),
                      "idle", {}, 0, True)
    return answer(Reply("مش متأكد إني فهمت. تحب تشوف المنيو، أو تعرف حالة طلبك؟\n"
                        "اكتب \"المنيو\" أو \"طلبي فين\".", "unknown"), state, draft, misses)


# ==============================================================================
# THE WHATSAPP SIDE
# ==============================================================================

def read_cloud_message(payload: dict) -> Optional[Tuple[str, str]]:
    """Pull (from, text) out of a WhatsApp Cloud API webhook payload.

    The shape is the one Meta documents: entry[].changes[].value.messages[].
    Anything else (status callbacks, non-text messages) returns None and is
    ignored, which is what the webhook wants.
    """
    try:
        value = payload["entry"][0]["changes"][0]["value"]
        message = value["messages"][0]
        if message.get("type", "text") != "text":
            return None
        return str(message["from"]), str(message["text"]["body"])
    except (KeyError, IndexError, TypeError):
        return None


def send_cloud_message(to: str, text: str, token: str, phone_id: str,
                       timeout: int = 10) -> dict:
    """Send a reply through the WhatsApp Cloud API.

    Needs WHATSAPP_TOKEN and WHATSAPP_PHONE_ID. This talks to Meta's documented
    endpoint; it has not been run against a live number here, and the README
    says so.
    """
    import urllib.request

    url = "https://graph.facebook.com/v20.0/%s/messages" % phone_id
    body = json.dumps({"messaging_product": "whatsapp", "to": to,
                       "type": "text", "text": {"body": text}}).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Authorization": "Bearer %s" % token,
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def make_handler(db_path: str, token: str = "", phone_id: str = ""):
    """A webhook that turns one WhatsApp message into one reply."""

    class Handler(BaseHTTPRequestHandler):
        server_version = "shop-assistant"

        def log_message(self, fmt, *args):
            pass

        def _json(self, payload: dict, status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path.rstrip("/") in ("", "/health"):
                self._json({"status": "ok", "version": __version__})
                return
            self._json({"error": "not found"}, 404)

        def do_POST(self) -> None:
            if self.path.rstrip("/") != "/webhook":
                self._json({"error": "not found"}, 404)
                return
            length = int(self.headers.get("Content-Length") or 0)
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except ValueError:
                self._json({"error": "body is not JSON"}, 400)
                return
            pair = read_cloud_message(payload)
            if pair is None:
                # A status callback or a non-text message: acknowledge and move on.
                self._json({"replies": []})
                return
            phone, text = pair
            con = connect(db_path)
            try:
                reply = handle(con, phone, text)
            except ShopError as error:
                self._json({"error": str(error)}, 400)
                return
            finally:
                con.close()
            if token and phone_id:
                try:
                    send_cloud_message(phone, reply.text, token, phone_id)
                except Exception as error:  # the reply still belongs in the response
                    self._json({"replies": [{"to": phone, "text": reply.text}],
                                "send_error": str(error)})
                    return
            self._json({"replies": [{"to": phone, "text": reply.text}],
                        "intent": reply.intent, "order": reply.order_code,
                        "handoff": reply.handoff})

    return Handler


def make_server(db_path: str, host: str = "127.0.0.1", port: int = 0,
                token: str = "", phone_id: str = "") -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(db_path, token, phone_id))


# ==============================================================================
# THE COMMAND LINE
# ==============================================================================

def _con(args):
    return connect(args.db)


def cmd_shop(args) -> int:
    con = _con(args)
    if args.action == "init":
        shop = set_shop(con, args.name, hours=args.hours or "", address=args.address or "",
                        phone=args.phone or "", delivery_fee=args.delivery_fee or "0")
        print("Shop ready: %s" % shop.name)
        if shop.delivery_fee_piasters:
            print("  delivery fee %s EGP" % format_money(shop.delivery_fee_piasters))
    else:
        shop = get_shop(con)
        print("%s" % shop.name)
        print("  hours    %s" % (shop.hours or "-"))
        print("  address  %s" % (shop.address or "-"))
        print("  phone    %s" % (shop.phone or "-"))
        print("  delivery %s EGP" % format_money(shop.delivery_fee_piasters))
    con.close()
    return 0


def cmd_product(args) -> int:
    con = _con(args)
    if args.action == "add":
        product = add_product(con, args.name, args.price, args.alias or "")
        print("Added %s at %s EGP" % (product.name, format_money(product.price_piasters)))
    elif args.action == "list":
        for product in list_products(con, available_only=False):
            print("#%-3d %-26s %8s EGP  %s" % (
                product.id, product.name, format_money(product.price_piasters),
                "on" if product.available else "OFF"))
    elif args.action in ("off", "on"):
        found = [p for p in list_products(con, available_only=False)
                 if normalize(p.name) == normalize(args.name or "")]
        if not found:
            raise ShopError("no product called %r" % args.name)
        product = set_product_available(con, found[0].id, args.action == "on")
        print("%s is now %s" % (product.name, "on" if product.available else "off"))
    con.close()
    return 0


def cmd_say(args) -> int:
    con = _con(args)
    reply = handle(con, args.phone, args.text)
    print("customer: %s" % args.text)
    print("shop    : %s" % reply.text.replace("\n", "\n          "))
    if reply.order_code:
        print("          (order %s)" % reply.order_code)
    con.close()
    return 0


def cmd_chat(args) -> int:
    con = _con(args)
    print("Chatting as %s. Ctrl-D or 'exit' to stop." % args.phone)
    while True:
        try:
            text = input("customer: ")
        except (EOFError, KeyboardInterrupt):
            print("")
            break
        if text.strip().lower() in ("exit", "quit"):
            break
        reply = handle(con, args.phone, text)
        print("shop    : %s" % reply.text.replace("\n", "\n          "))
    con.close()
    return 0


def cmd_orders(args) -> int:
    con = _con(args)
    if args.action == "list":
        sql = ("SELECT o.*, c.phone FROM orders o JOIN customers c ON c.id = o.customer_id")
        params: list = []
        if args.status:
            sql += " WHERE o.status = ?"
            params.append(args.status)
        sql += " ORDER BY o.id DESC LIMIT ?"
        params.append(args.limit)
        for row in con.execute(sql, params):
            print("%-6s %-12s %-14s %10s EGP  %s" % (
                row["code"], STATUS_AR.get(row["status"], row["status"]), row["phone"],
                format_money(row["total_piasters"]), row["created_at"]))
    elif args.action == "status":
        row = con.execute("SELECT * FROM orders WHERE code = ?", (args.code,)).fetchone()
        if row is None:
            raise ShopError("no order with code %r" % args.code)
        con.execute("UPDATE orders SET status = ? WHERE id = ?", (args.set, row["id"]))
        con.commit()
        print("Order %s is now %s" % (row["code"], STATUS_AR.get(args.set, args.set)))
    con.close()
    return 0


def cmd_serve(args) -> int:
    server = make_server(args.db, args.host, args.port,
                         token=args.token or "", phone_id=args.phone_id or "")
    print("Webhook on http://%s:%d/webhook (health: /health)" % (args.host, server.server_address[1]))
    if not args.token:
        print("  No WhatsApp token: replies are returned in the HTTP response only.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0


def cmd_demo(args) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    db_path = out / "shop-demo.db"
    if db_path.exists():
        db_path.unlink()
    con = connect(db_path)
    set_shop(con, "كشري التحرير", hours="من ١٠ الصبح لـ ١٢ بالليل",
             address="شارع أحمد عرابي، الفيوم، جنب مسجد النور", phone="01000000001",
             delivery_fee="10")
    add_product(con, "كشري وسط", "45", aliases="كشري,وسط")
    add_product(con, "كشري كبير", "60", aliases="كبير")
    add_product(con, "رز بلبن", "20", aliases="رز,بلبن")
    add_product(con, "مكرونة بالبشاميل", "55", aliases="مكرونة,بشاميل")

    script = [
        ("01011112222", "السلام عليكم"),
        ("01011112222", "عندك ايه؟"),
        ("01011112222", "بكام الكشري الكبير؟"),
        ("01011112222", "فاتحين لحد امتى؟"),
        ("01011112222", "فين مكانكم؟"),
        ("01011112222", "عايز ٢ كشري وسط وكمان رز بلبن"),
        ("01011112222", "ايوه"),
        ("01011112222", "شارع المستشفى العام، الفيوم، عمارة ٧"),
        ("01011112222", "طلبي فين؟"),
        ("01033334444", "عايز ١ مكرونة"),
        ("01033334444", "تمام"),
        ("01033334444", "العنوان: مدينة نصر، شارع عباس العقاد، عمارة ١٢، الدور التالت"),
        ("01055556666", "بتبيعوا بيتزا؟"),
        ("01055556666", "يعني مفيش بيتزا خالص؟"),
    ]
    print("A shop on WhatsApp, on a throwaway database (%s)\n" % db_path)
    for phone, text in script:
        reply = handle(con, phone, text)
        print("%s  %s" % (phone, text))
        print("  -> %s" % reply.text.replace("\n", "\n     "))
        if reply.order_code:
            print("     [order %s]" % reply.order_code)
        print("")
    print("Orders:")
    for row in con.execute("SELECT * FROM orders ORDER BY id"):
        print("  %s  %-10s %10s EGP  %s" % (
            row["code"], STATUS_AR.get(row["status"], row["status"]),
            format_money(row["total_piasters"]), row["address"] or "(no address)"))
    con.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="shop_assistant.py",
        description="A WhatsApp employee for a small shop: answers, takes orders, hands over.")
    parser.add_argument("--version", action="version", version="shop-assistant %s" % __version__)
    parser.add_argument("--db", default="shop.db", help="SQLite file (default: shop.db)")
    sub = parser.add_subparsers(dest="command")

    shop = sub.add_parser("shop", help="set up or show the shop")
    shop.add_argument("action", nargs="?", default="show", choices=["init", "show"])
    shop.add_argument("--name")
    shop.add_argument("--hours")
    shop.add_argument("--address")
    shop.add_argument("--phone")
    shop.add_argument("--delivery-fee", dest="delivery_fee")
    shop.set_defaults(func=cmd_shop)

    product = sub.add_parser("product", help="manage the menu")
    product.add_argument("action", choices=["add", "list", "off", "on"])
    product.add_argument("--name")
    product.add_argument("--price")
    product.add_argument("--alias", help="comma separated other names customers use")
    product.set_defaults(func=cmd_product)

    say = sub.add_parser("say", help="send one message as a customer and print the reply")
    say.add_argument("--phone", required=True)
    say.add_argument("--text", required=True)
    say.set_defaults(func=cmd_say)

    chat = sub.add_parser("chat", help="talk to the shop in the terminal")
    chat.add_argument("--phone", required=True)
    chat.set_defaults(func=cmd_chat)

    orders = sub.add_parser("orders", help="list orders or move one")
    orders.add_argument("action", choices=["list", "status"])
    orders.add_argument("--status", help="filter for list, or the new status for status")
    orders.add_argument("--code", help="order code for status")
    orders.add_argument("--set", help="new status for status")
    orders.add_argument("--limit", type=int, default=30)
    orders.set_defaults(func=cmd_orders)

    serve = sub.add_parser("serve", help="run the WhatsApp webhook")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--token", default="", help="WhatsApp Cloud API token")
    serve.add_argument("--phone-id", dest="phone_id", default="", help="WhatsApp phone number id")
    serve.set_defaults(func=cmd_serve)

    demo = sub.add_parser("demo", help="run a scripted conversation on a throwaway database")
    demo.add_argument("--out", default="out/demo")
    demo.set_defaults(func=cmd_demo)

    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    try:
        return args.func(args)
    except ShopError as error:
        print("Error: %s" % error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
