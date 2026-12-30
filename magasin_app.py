# -*- coding: utf-8 -*-
"""
برنامج تسيير محل الأواني المنزلية — ملف واحد
- المتطلبات: Python 3.9+ و PySide6:  pip install PySide6
- التشغيل:    python magasin_app.py
- أول تشغيل:  المستخدم admin وكلمة السر admin (غيّرها من الإعدادات)
"""
import csv
import hashlib
import hmac
import html as H
import os
import shutil
import sqlite3
import sys
from datetime import date, datetime, timedelta

from PySide6.QtCore import QDate, QMarginsF, QSizeF, Qt, QUrl
from PySide6.QtGui import (QColor, QDesktopServices, QImage, QPageLayout, QPageSize,
                           QPainter, QTextDocument, QTextOption)
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDateEdit, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QPushButton, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

# ============================================================== المسارات والثوابت
APP_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
DB_PATH = os.path.join(APP_DIR, "magasin.db")
BACKUP_DIR = os.path.join(APP_DIR, "sauvegardes")
OUT_DIR = os.path.join(APP_DIR, "documents")

MOVE_LABELS = {"purchase": "شراء / استلام", "sale": "بيع", "cancel": "إلغاء فاتورة",
               "adjust": "تسوية جرد", "damage": "كسر / تلف", "opening": "رصيد افتتاحي"}
LABEL_SIZES = {"38×21 mm (5 في الصف)": (5, 38, 21), "48×30 mm (4 في الصف)": (4, 48, 30),
               "66×37 mm (3 في الصف)": (3, 66, 37)}
DEFAULT_SETTINGS = {"shop_name": "محل الأواني المنزلية", "phone": "", "address": "", "nif": "",
                    "rc": "", "nis": "", "ai": "", "currency": "دج", "footer": "شكراً لزيارتكم"}
SHOP_FIELDS = [("shop_name", "اسم المحل"), ("phone", "الهاتف"), ("address", "العنوان"), ("nif", "NIF"),
               ("nis", "NIS"), ("rc", "السجل التجاري RC"), ("ai", "رقم المادة AI"),
               ("currency", "العملة"), ("footer", "عبارة أسفل الفاتورة")]
PRODUCT_FIELDS = [("barcode", "الباركود"), ("name", "الاسم"), ("category", "الفئة"),
                  ("cost", "سعر الشراء"), ("price", "سعر البيع"), ("min_stock", "الحد الأدنى للمخزون")]
PARTY_FIELDS = [("name", "الاسم"), ("phone", "الهاتف"), ("address", "العنوان")]
CUSTOMER_FIELDS = PARTY_FIELDS + [("credit_limit", "سقف الدين (0 = بلا سقف)")]
EXPENSE_FIELDS = [("date", "التاريخ (YYYY-MM-DD)"), ("category", "النوع (إيجار، كهرباء، أجور…)"),
                  ("amount", "المبلغ"), ("note", "ملاحظة")]

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS products(id INTEGER PRIMARY KEY, barcode TEXT UNIQUE, name TEXT NOT NULL,
    category TEXT DEFAULT '', cost REAL DEFAULT 0, price REAL DEFAULT 0, min_stock REAL DEFAULT 0, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS stock_movements(id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id),
    type TEXT NOT NULL, qty REAL NOT NULL, unit_cost REAL DEFAULT 0, ref TEXT DEFAULT '', date TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS customers(id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT DEFAULT '',
    address TEXT DEFAULT '', credit_limit REAL DEFAULT 0, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS sales(id INTEGER PRIMARY KEY, invoice_no TEXT UNIQUE, customer_id INTEGER REFERENCES customers(id),
    date TEXT NOT NULL, subtotal REAL, discount REAL DEFAULT 0, total REAL, paid REAL, note TEXT DEFAULT '',
    cancelled INTEGER DEFAULT 0, user_id INTEGER);
CREATE TABLE IF NOT EXISTS sale_items(id INTEGER PRIMARY KEY, sale_id INTEGER NOT NULL REFERENCES sales(id),
    product_id INTEGER REFERENCES products(id), name TEXT, qty REAL, price REAL, cost REAL);
CREATE TABLE IF NOT EXISTS payments(id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id),
    amount REAL NOT NULL, date TEXT NOT NULL, note TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS expenses(id INTEGER PRIMARY KEY, date TEXT NOT NULL, category TEXT, amount REAL NOT NULL, note TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, full_name TEXT DEFAULT '',
    pw TEXT NOT NULL, role TEXT DEFAULT 'cashier', active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS audit_log(id INTEGER PRIMARY KEY, date TEXT, user TEXT, action TEXT, details TEXT);
CREATE TABLE IF NOT EXISTS suppliers(id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT DEFAULT '',
    address TEXT DEFAULT '', active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS purchases(id INTEGER PRIMARY KEY, supplier_id INTEGER REFERENCES suppliers(id),
    date TEXT NOT NULL, total REAL, paid REAL, ref TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS supplier_payments(id INTEGER PRIMARY KEY, supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
    amount REAL NOT NULL, date TEXT NOT NULL, note TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS ix_sales_date ON sales(date);
CREATE INDEX IF NOT EXISTS ix_items_sale ON sale_items(sale_id);
CREATE INDEX IF NOT EXISTS ix_moves_prod ON stock_movements(product_id);
DROP VIEW IF EXISTS v_products;
CREATE VIEW v_products AS
    SELECT p.*, COALESCE((SELECT SUM(qty) FROM stock_movements m WHERE m.product_id=p.id),0) AS stock
    FROM products p;
DROP VIEW IF EXISTS v_customers;
CREATE VIEW v_customers AS
    SELECT c.*,
      COALESCE((SELECT SUM(total-paid) FROM sales s WHERE s.customer_id=c.id AND s.cancelled=0),0)
      - COALESCE((SELECT SUM(amount) FROM payments y WHERE y.customer_id=c.id),0) AS balance
    FROM customers c;
DROP VIEW IF EXISTS v_suppliers;
CREATE VIEW v_suppliers AS
    SELECT s.*,
      COALESCE((SELECT SUM(total-paid) FROM purchases p WHERE p.supplier_id=s.id),0)
      - COALESCE((SELECT SUM(amount) FROM supplier_payments y WHERE y.supplier_id=s.id),0) AS balance
    FROM suppliers s;
"""

# ============================================================== أدوات عامة
_AR = {ord(a): b for a, b in zip("٠١٢٣٤٥٦٧٨٩", "0123456789")}
_AR.update({ord("٫"): ".", ord(","): ".", ord("٬"): None, ord(" "): None})


def num(s, default=0.0):
    """يحوّل النص (حتى بالأرقام العربية) إلى رقم."""
    try:
        return float(str(s).translate(_AR) or 0)
    except ValueError:
        return default


def fmt(x):
    """رقم بفاصل آلاف ومعزول من اليسار إلى اليمين حتى لا ينقلب في الواجهة العربية."""
    s = f"{(x or 0):,.2f}".replace(",", "\u202f")
    return f"\u2066{s}\u2069"

def fmtq(x):
    x = x or 0
    return str(int(x)) if abs(x - round(x)) < 1e-9 else f"{x:.2f}"


def pct(part, whole):
    return f"{(part / whole * 100 if whole else 0):.1f}"


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def hash_pw(pw, salt=None):
    salt = salt or os.urandom(16).hex()
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200_000).hex()
    return f"{salt}${h}"


def check_pw(pw, stored):
    return hmac.compare_digest(hash_pw(pw, stored.split("$", 1)[0]), stored)


# ============================================================== باركود Code128 (بدون مكتبات)
PATTERNS = """
212222 222122 222221 121223 121322 131222 122213 122312 132212 221213
221312 231212 112232 122132 122231 113222 123122 123221 223211 221132
221231 213212 223112 312131 311222 321122 321221 312212 322112 322211
212123 212321 232121 111323 131123 131321 112313 132113 132311 211313
231113 231311 112133 112331 132131 113123 113321 133121 313121 211331
231131 213113 213311 213131 311123 311321 331121 312113 312311 332111
314111 221411 431111 111224 111422 121124 121421 141122 141221 112214
112412 122114 122411 142112 142211 241211 221114 413111 241112 134111
111242 121142 121241 114212 124112 124211 411212 421112 421211 212141
214121 412121 111143 111341 131141 114113 114311 411113 411311 113141
114131 311141 411131 211412 211214 211232 2331112
""".split()
START_B, STOP = 104, 106


def code128_widths(text):
    data = []
    for ch in text:
        v = ord(ch) - 32
        if not 0 <= v <= 94:
            raise ValueError(f"محرف غير مدعوم في الباركود: {ch}")
        data.append(v)
    check = (START_B + sum(i * v for i, v in enumerate(data, 1))) % 103
    widths = []
    for v in [START_B, *data, check, STOP]:
        widths += [int(c) for c in PATTERNS[v]]
    return widths


def barcode_image(text):
    """صورة QImage للباركود مع مناطق صامتة."""
    widths = code128_widths(text)
    quiet, k = 10, 4
    total = sum(widths) + 2 * quiet
    img = QImage(total * k, 100, QImage.Format.Format_RGB32)
    img.fill(Qt.GlobalColor.white)
    p = QPainter(img)
    x = quiet * k
    for i, w in enumerate(widths):
        if i % 2 == 0:  # الفهارس الزوجية أشرطة سوداء
            p.fillRect(x, 0, w * k, 100, Qt.GlobalColor.black)
        x += w * k
    p.end()
    return img


# ============================================================== القوالب HTML
def invoice_html(db, sid, kind="real", size="a4"):
    """kind: real | proforma | simple | 58 | 80 — size: a4 أو 58 أو 80 (وصل)."""
    st = db.settings()
    s, items = db.sale_full(sid)
    e = H.escape
    ticket = size != "a4"
    fs = {"58": "8pt", "80": "9pt"}.get(size, "11pt")
    title = "وصل بيع" if ticket else {"real": "فاتورة", "proforma": "فاتورة افتراضية (Proforma)",
                                      "simple": "فاتورة شكلية"}[kind]
    legal = " | ".join(f"{lbl}: {e(st[k])}" for k, lbl in
                       (("nif", "NIF"), ("nis", "NIS"), ("rc", "RC"), ("ai", "AI")) if st.get(k))
    rows = "".join(
        f"<tr><td>{i}</td><td align=right>{e(it['name'])}</td><td>{fmtq(it['qty'])}</td>"
        f"<td>{fmt(it['price'])}</td><td>{fmt(it['qty'] * it['price'])}</td></tr>"
        for i, it in enumerate(items, 1))
    rest = s["total"] - s["paid"]
    disc = (f"<tr><td colspan=4 align=center>الخصم</td><td>{fmt(s['discount'])}</td></tr>"
            if s["discount"] else "")
    debt = (f"<tr><td colspan=4 align=center>الباقي (دين)</td><td>{fmt(rest)}</td></tr>"
            if rest > 0.005 else "")
    cust = e(s["cname"]) + (f" — {e(s['cphone'])}" if s["cphone"] else "")
    cancelled = "<h3 align=center><font color='red'>فاتورة ملغاة</font></h3>" if s["cancelled"] else ""
    note = ("<p align=center><i>وثيقة مبدئية وليست فاتورة نهائية</i></p>"
            if not ticket and kind == "proforma" else "")
    sign = "<p align=left>الختم والإمضاء: ____________</p>" if not ticket and kind == "real" else ""
    phone = f"هاتف: {e(st['phone'])}" if st["phone"] else ""
    return f"""<html dir="rtl"><head><meta charset="utf-8"></head>
<body dir="rtl" style="font-family:Arial;font-size:{fs}">
<h2 align=center>{e(st['shop_name'])}</h2>
<p align=center>{e(st['address'])} {phone}<br><small>{legal}</small></p><hr>
<h3 align=center>{title} — {e(s['invoice_no'])}</h3>{cancelled}
<p>التاريخ: {e(s['date'][:16])}<br>الزبون: {cust}<br>البائع: {e(s['seller'])}</p>
<table width="100%" cellspacing="0" cellpadding="3" border="1">
<tr bgcolor="#dddddd"><th>#</th><th>البيان</th><th>الكمية</th><th>السعر</th><th>المبلغ</th></tr>
{rows}
<tr><td colspan=4 align=center><b>المجموع</b></td><td>{fmt(s['subtotal'])}</td></tr>
{disc}
<tr><td colspan=4 align=center><b>الصافي ({e(st['currency'])})</b></td><td><b>{fmt(s['total'])}</b></td></tr>
<tr><td colspan=4 align=center>المدفوع</td><td>{fmt(s['paid'])}</td></tr>
{debt}
</table>{note}{sign}
<p align=center>{e(st['footer'])}</p></body></html>"""


def labels_html(st, products, copies, cols, w_mm, h_mm, res):
    """ملصقات: اسم + باركود (صورة) + رقم + ثمن. تُضاف الصور إلى res."""
    e = H.escape
    cur = e(st.get("currency", ""))
    items = [p for p in products for _ in range(copies)]
    cell_px = int(w_mm * 3.78)
    img_w, img_h = int(cell_px * 0.9), int(h_mm * 3.78 * 0.45)
    rows = []
    for i in range(0, len(items), cols):
        tds = []
        for p in items[i:i + cols]:
            code = p["barcode"] or f"{p['id']:08d}"
            name = "bc_" + code.encode().hex()
            res[name] = barcode_image(code)
            tds.append(
                f'<td width="{cell_px}" align=center valign=middle style="border:1px dashed #999">'
                f'<div style="font-size:7pt"><b>{e(p["name"][:34])}</b></div>'
                f'<img src="{name}" width="{img_w}" height="{img_h}"/>'
                f'<div style="font-size:6pt">{e(code)}</div>'
                f'<div style="font-size:10pt"><b>{fmtq(p["price"])} {cur}</b></div></td>')
        tds += ["<td></td>"] * (cols - len(tds))
        rows.append("<tr>" + "".join(tds) + "</tr>")
    return (f'<html dir="rtl"><head><meta charset="utf-8"></head><body dir="rtl">'
            f'<table width="100%" cellspacing="2" cellpadding="2">{"".join(rows)}</table></body></html>')


def report_html(st, title, period, headers, rows):
    e = H.escape
    th = "".join(f"<th>{e(str(c))}</th>" for c in headers)
    trs = "".join("<tr>" + "".join(f"<td>{e(str(v))}</td>" for v in r) + "</tr>" for r in rows)
    return f"""<html dir="rtl"><head><meta charset="utf-8"></head><body dir="rtl" style="font-family:Arial;font-size:10pt">
<h2 align=center>{e(st['shop_name'])}</h2><h3 align=center>{e(title)}</h3>
<p align=center>{e(period)}</p>
<table width="100%" cellspacing="0" cellpadding="4" border="1"><tr bgcolor="#dfe9f5">{th}</tr>{trs}</table>
<p align=center>طُبع في {datetime.now():%Y-%m-%d %H:%M}</p></body></html>"""


# ============================================================== الطباعة و PDF
def make_printer(page, pdf_path=None, margin=None):
    """page: 'a4' أو عرض الوصل بالملم كنص: '58' / '80'."""
    pr = QPrinter(QPrinter.PrinterMode.HighResolution)
    if pdf_path:
        pr.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        pr.setOutputFileName(pdf_path)
    if page == "a4":
        pr.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
        margin = 10 if margin is None else margin
    else:
        pr.setPageSize(QPageSize(QSizeF(float(page), 297.0), QPageSize.Unit.Millimeter))
        margin = 3 if margin is None else margin
    pr.setPageMargins(QMarginsF(margin, margin, margin, margin), QPageLayout.Unit.Millimeter)
    return pr


def render(html_text, pr, res=None):
    doc = QTextDocument()
    opt = QTextOption(Qt.AlignmentFlag.AlignRight)
    opt.setTextDirection(Qt.LayoutDirection.RightToLeft)
    doc.setDefaultTextOption(opt)
    for name, img in (res or {}).items():
        doc.addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), img)
    doc.setHtml(html_text)
    doc.print_(pr)


def open_pdf(html_text, name, page="a4", res=None, margin=None):
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, name + ".pdf")
    render(html_text, make_printer(page, path, margin), res)
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))
    return path


def print_now(html_text, page, parent, res=None, margin=None):
    pr = make_printer(page, None, margin)
    if QPrintDialog(pr, parent).exec() == QDialog.DialogCode.Accepted:
        render(html_text, pr, res)


def export_pdf(db, title, period, headers, rows):
    html_text = report_html(db.settings(), title, period, headers, rows)
    return open_pdf(html_text, f"rapport_{datetime.now():%Y%m%d_%H%M%S}", "a4")


def export_csv(parent, title, headers, rows):
    path, _ = QFileDialog.getSaveFileName(parent, "حفظ CSV", f"{title}.csv", "CSV (*.csv)")
    if path:
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(headers)
            w.writerows(rows)
        QMessageBox.information(parent, "تم", "تم التصدير. يمكن فتح الملف في Excel")


# ============================================================== طبقة البيانات
class DB:
    REPORTS = ["ملخص الفترة", "الأرباح حسب اليوم", "الأكثر مبيعاً", "الأكثر ربحاً", "المبيعات حسب الفئة",
               "أفضل الزبائن", "المصاريف حسب النوع", "ديون الزبائن", "ديون الموردين", "المخزون المنخفض",
               "قيمة المخزون", "المخزون الراكد (90 يوماً)"]

    def __init__(self, path=DB_PATH):
        self.path = path
        self.user = None
        self.con = sqlite3.connect(path)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA foreign_keys=ON")
        self.con.executescript(SCHEMA)
        cols = [r[1] for r in self.con.execute("PRAGMA table_info(sales)")]
        if "user_id" not in cols:
            self.con.execute("ALTER TABLE sales ADD COLUMN user_id INTEGER")
        for k, v in DEFAULT_SETTINGS.items():
            self.con.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
        if not self.con.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            self.con.execute("INSERT INTO users(username,full_name,pw,role) VALUES(?,?,?,?)",
                             ("admin", "المدير", hash_pw("admin"), "admin"))
        self.con.commit()

    # ---- أدوات الاستعلام
    def q(self, sql, a=()):
        return self.con.execute(sql, a).fetchall()

    def one(self, sql, a=()):
        r = self.q(sql, a)
        return r[0] if r else None

    def val(self, sql, a=()):
        r = self.con.execute(sql, a).fetchone()
        return r[0] if r and r[0] is not None else 0

    def x(self, sql, a=()):
        with self.con:
            return self.con.execute(sql, a).lastrowid

    def _audit(self, action, details=""):
        self.con.execute("INSERT INTO audit_log(date,user,action,details) VALUES(?,?,?,?)",
                         (now(), self.user["username"] if self.user else "", action, details))

    # ---- الإعدادات
    def settings(self):
        return {r["key"]: r["value"] for r in self.q("SELECT * FROM settings")}

    def save_settings(self, d):
        with self.con:
            for k, v in d.items():
                self.con.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (k, v))

    # ---- المستخدمون
    def authenticate(self, username, pw):
        r = self.one("SELECT * FROM users WHERE username=? AND active=1", (username,))
        return r if r and check_pw(pw, r["pw"]) else None

    def users(self):
        return self.q("SELECT * FROM users WHERE active=1 ORDER BY username")

    def add_user(self, v):
        if not v["username"].strip():
            raise ValueError("اسم المستخدم مطلوب")
        if len(v["password"]) < 4:
            raise ValueError("كلمة السر قصيرة (4 أحرف على الأقل)")
        try:
            return self.x("INSERT INTO users(username,full_name,pw,role) VALUES(?,?,?,?)",
                          (v["username"].strip(), v["full_name"].strip(), hash_pw(v["password"]),
                           "admin" if v["role"].strip() == "admin" else "cashier"))
        except sqlite3.IntegrityError:
            raise ValueError("اسم المستخدم مستعمل")

    def set_password(self, uid, pw):
        if len(pw) < 4:
            raise ValueError("كلمة السر قصيرة (4 أحرف على الأقل)")
        self.x("UPDATE users SET pw=? WHERE id=?", (hash_pw(pw), uid))

    # ---- المنتجات والمخزون
    def products_all(self):
        return self.q("SELECT * FROM v_products WHERE active=1 ORDER BY name")

    def search_products(self, text="", limit=500):
        """بحث ذكي: كل كلمة يجب أن تطابق الاسم أو الفئة أو الباركود."""
        sql, a = "SELECT * FROM v_products WHERE active=1", []
        for w in text.split():
            sql += " AND (name LIKE ? OR barcode LIKE ? OR category LIKE ?)"
            a += [f"%{w}%"] * 3
        return self.q(sql + " ORDER BY name LIMIT ?", a + [limit])

    def product(self, pid):
        return self.one("SELECT * FROM v_products WHERE id=?", (pid,))

    def save_product(self, v, pid=None):
        name = v["name"].strip()
        if not name:
            raise ValueError("اسم المنتج مطلوب")
        vals = (v["barcode"].strip() or None, name, v["category"].strip(),
                num(v["cost"]), num(v["price"]), num(v["min_stock"]))
        try:
            with self.con:
                if pid:
                    self.con.execute("UPDATE products SET barcode=?,name=?,category=?,cost=?,price=?,min_stock=? WHERE id=?",
                                     vals + (pid,))
                else:
                    pid = self.con.execute("INSERT INTO products(barcode,name,category,cost,price,min_stock) VALUES(?,?,?,?,?,?)",
                                           vals).lastrowid
                    opening = num(v.get("opening", 0))
                    if opening:
                        self.con.execute("INSERT INTO stock_movements(product_id,type,qty,unit_cost,date) VALUES(?,?,?,?,?)",
                                         (pid, "opening", opening, num(v["cost"]), now()))
        except sqlite3.IntegrityError:
            raise ValueError("هذا الباركود مستعمل لمنتج آخر")
        return pid

    def delete_product(self, pid):
        self.x("UPDATE products SET active=0, barcode=NULL WHERE id=?", (pid,))

    def _move(self, pid, qty, mtype, unit_cost=0.0, ref=""):
        """يُستدعى داخل معاملة. الشراء يحدّث متوسط التكلفة المرجّح."""
        if mtype == "purchase" and qty > 0 and unit_cost > 0:
            p = self.product(pid)
            st = p["stock"]
            new_cost = (st * p["cost"] + qty * unit_cost) / (st + qty) if st > 0 else unit_cost
            self.con.execute("UPDATE products SET cost=? WHERE id=?", (round(new_cost, 4), pid))
        self.con.execute("INSERT INTO stock_movements(product_id,type,qty,unit_cost,ref,date) VALUES(?,?,?,?,?,?)",
                         (pid, mtype, qty, unit_cost, ref, now()))

    def move_stock(self, pid, qty, mtype, unit_cost=0.0, ref=""):
        with self.con:
            self._move(pid, qty, mtype, unit_cost, ref)

    def stocktake(self, pid, actual):
        p = self.product(pid)
        diff = actual - p["stock"]
        if abs(diff) > 1e-9:
            self.move_stock(pid, diff, "adjust", p["cost"], "جرد")

    def movements(self, pid):
        return self.q("SELECT * FROM stock_movements WHERE product_id=? ORDER BY id DESC", (pid,))

    # ---- الزبائن
    def customers(self, text=""):
        sql, a = "SELECT * FROM v_customers WHERE active=1", []
        if text:
            sql += " AND (name LIKE ? OR phone LIKE ?)"
            a = [f"%{text}%"] * 2
        return self.q(sql + " ORDER BY name", a)

    def customer(self, cid):
        return self.one("SELECT * FROM v_customers WHERE id=?", (cid,))

    def save_customer(self, v, cid=None):
        if not v["name"].strip():
            raise ValueError("اسم الزبون مطلوب")
        vals = (v["name"].strip(), v["phone"].strip(), v["address"].strip(), num(v["credit_limit"]))
        if cid:
            self.x("UPDATE customers SET name=?,phone=?,address=?,credit_limit=? WHERE id=?", vals + (cid,))
            return cid
        return self.x("INSERT INTO customers(name,phone,address,credit_limit) VALUES(?,?,?,?)", vals)

    def delete_customer(self, cid):
        if abs(self.customer(cid)["balance"]) > 0.005:
            raise ValueError("لا يمكن حذف زبون عليه دين غير مسدد")
        self.x("UPDATE customers SET active=0 WHERE id=?", (cid,))

    def add_payment(self, cid, amount, note=""):
        if amount <= 0:
            raise ValueError("المبلغ يجب أن يكون أكبر من صفر")
        self.x("INSERT INTO payments(customer_id,amount,date,note) VALUES(?,?,?,?)", (cid, amount, now(), note))

    def customer_statement(self, cid):
        rows = self.q("""
            SELECT date, 'فاتورة '||invoice_no AS what, total-paid AS debit, 0 AS credit FROM sales
              WHERE customer_id=? AND cancelled=0 AND total-paid>0.005
            UNION ALL SELECT date, 'تسديد '||note, 0, amount FROM payments WHERE customer_id=?
            ORDER BY 1""", (cid, cid))
        return self._running(rows)

    # ---- الموردون والمشتريات
    def suppliers(self, text=""):
        return self.q("SELECT * FROM v_suppliers WHERE active=1 AND name LIKE ? ORDER BY name", (f"%{text}%",))

    def supplier(self, sid):
        return self.one("SELECT * FROM v_suppliers WHERE id=?", (sid,))

    def save_supplier(self, v, sid=None):
        if not v["name"].strip():
            raise ValueError("اسم المورد مطلوب")
        vals = (v["name"].strip(), v["phone"].strip(), v["address"].strip())
        if sid:
            self.x("UPDATE suppliers SET name=?,phone=?,address=? WHERE id=?", vals + (sid,))
            return sid
        return self.x("INSERT INTO suppliers(name,phone,address) VALUES(?,?,?)", vals)

    def delete_supplier(self, sid):
        if abs(self.supplier(sid)["balance"]) > 0.005:
            raise ValueError("لا يمكن حذف مورد عليه دين غير مسدد")
        self.x("UPDATE suppliers SET active=0 WHERE id=?", (sid,))

    def receive(self, sid, pid, qty, cost, paid, ref=""):
        total = qty * cost
        if total <= 0:
            raise ValueError("قيمة الاستلام يجب أن تكون أكبر من صفر")
        paid = min(max(paid, 0), total)
        with self.con:
            cur = self.con.execute("INSERT INTO purchases(supplier_id,date,total,paid,ref) VALUES(?,?,?,?,?)",
                                   (sid, now(), total, paid, ref))
            self._move(pid, qty, "purchase", cost, ref or f"شراء #{cur.lastrowid}")
            self._audit("شراء", f"#{cur.lastrowid} المجموع={total}")

    def pay_supplier(self, sid, amount, note=""):
        if amount <= 0:
            raise ValueError("المبلغ يجب أن يكون أكبر من صفر")
        self.x("INSERT INTO supplier_payments(supplier_id,amount,date,note) VALUES(?,?,?,?)",
               (sid, amount, now(), note))

    def supplier_statement(self, sid):
        rows = self.q("""
            SELECT date, 'شراء '||ref AS what, total-paid AS debit, 0 AS credit FROM purchases
              WHERE supplier_id=? AND total-paid>0.005
            UNION ALL SELECT date, 'تسديد '||note, 0, amount FROM supplier_payments WHERE supplier_id=?
            ORDER BY 1""", (sid, sid))
        return self._running(rows)

    @staticmethod
    def _running(rows):
        out, bal = [], 0.0
        for r in rows:
            bal += r["debit"] - r["credit"]
            out.append((r["date"], r["what"], r["debit"], r["credit"], bal))
        return out

    # ---- البيع
    def create_sale(self, items, cid, discount, paid, allow_negative=False):
        if not items:
            raise ValueError("الفاتورة فارغة")
        subtotal = sum(i["qty"] * i["price"] for i in items)
        discount = min(max(discount, 0), subtotal)
        total = subtotal - discount
        paid = min(max(paid, 0), total)
        with self.con:
            if not allow_negative:
                for i in items:
                    st = self.product(i["pid"])["stock"]
                    if i["qty"] > st + 1e-9:
                        raise ValueError(f"المخزون غير كافٍ: {i['name']} (المتوفر {fmtq(st)})")
            year = datetime.now().year
            n = self.con.execute("SELECT COUNT(*) FROM sales WHERE substr(date,1,4)=?", (str(year),)).fetchone()[0] + 1
            inv = f"F-{year}-{n:05d}"
            sid = self.con.execute(
                "INSERT INTO sales(invoice_no,customer_id,date,subtotal,discount,total,paid,user_id) VALUES(?,?,?,?,?,?,?,?)",
                (inv, cid, now(), subtotal, discount, total, paid,
                 self.user["id"] if self.user else None)).lastrowid
            for i in items:
                self.con.execute("INSERT INTO sale_items(sale_id,product_id,name,qty,price,cost) VALUES(?,?,?,?,?,?)",
                                 (sid, i["pid"], i["name"], i["qty"], i["price"], i["cost"]))
                self._move(i["pid"], -i["qty"], "sale", i["cost"], inv)
            self._audit("بيع", inv)
        return sid

    def cancel_sale(self, sid):
        with self.con:
            s = self.one("SELECT * FROM sales WHERE id=?", (sid,))
            if s["cancelled"]:
                raise ValueError("الفاتورة ملغاة من قبل")
            self.con.execute("UPDATE sales SET cancelled=1 WHERE id=?", (sid,))
            for it in self.q("SELECT * FROM sale_items WHERE sale_id=?", (sid,)):
                self._move(it["product_id"], it["qty"], "cancel", it["cost"], s["invoice_no"])
            self._audit("إلغاء فاتورة", s["invoice_no"])

    def sales(self, d1, d2):
        return self.q("""SELECT s.*, COALESCE(c.name,'زبون عابر') AS cname, COALESCE(u.full_name,u.username,'') AS seller
                         FROM sales s LEFT JOIN customers c ON c.id=s.customer_id LEFT JOIN users u ON u.id=s.user_id
                         WHERE date(s.date) BETWEEN ? AND ? ORDER BY s.id DESC""", (d1, d2))

    def sale_full(self, sid):
        s = self.one("""SELECT s.*, COALESCE(c.name,'زبون عابر') AS cname, COALESCE(c.phone,'') AS cphone,
                        COALESCE(u.full_name,u.username,'') AS seller
                        FROM sales s LEFT JOIN customers c ON c.id=s.customer_id LEFT JOIN users u ON u.id=s.user_id
                        WHERE s.id=?""", (sid,))
        return s, self.q("SELECT * FROM sale_items WHERE sale_id=?", (sid,))

    # ---- المصاريف
    def expenses(self, d1, d2):
        return self.q("SELECT * FROM expenses WHERE date BETWEEN ? AND ? ORDER BY date DESC, id DESC", (d1, d2))

    def add_expense(self, v):
        try:
            datetime.strptime(v["date"].strip(), "%Y-%m-%d")
        except ValueError:
            raise ValueError("صيغة التاريخ غير صحيحة (YYYY-MM-DD)")
        if num(v["amount"]) <= 0:
            raise ValueError("المبلغ يجب أن يكون أكبر من صفر")
        self.x("INSERT INTO expenses(date,category,amount,note) VALUES(?,?,?,?)",
               (v["date"].strip(), v["category"].strip(), num(v["amount"]), v["note"].strip()))

    def delete_expense(self, eid):
        self.x("DELETE FROM expenses WHERE id=?", (eid,))

    # ---- الأرباح والملخصات
    def summary(self, d1, d2):
        W = "s.cancelled=0 AND date(s.date) BETWEEN ? AND ?"
        P = (d1, d2)
        r = self.one(f"""SELECT COUNT(*) n, COALESCE(SUM(total),0) t, COALESCE(SUM(paid),0) p,
                         COALESCE(SUM(discount),0) d FROM sales s WHERE {W}""", P)
        cost = self.val(f"""SELECT COALESCE(SUM(si.qty*si.cost),0) FROM sale_items si
                            JOIN sales s ON s.id=si.sale_id WHERE {W}""", P)
        exp = self.val("SELECT COALESCE(SUM(amount),0) FROM expenses WHERE date(date) BETWEEN ? AND ?", P)
        coll = self.val("SELECT COALESCE(SUM(amount),0) FROM payments WHERE date(date) BETWEEN ? AND ?", P)
        gross = r["t"] - cost
        return dict(count=r["n"], total=r["t"], discount=r["d"], cost=cost, gross=gross,
                    expenses=exp, net=gross - exp, cash=r["p"], new_debt=r["t"] - r["p"], collected=coll)

    def profit_by_day(self, d1, d2):
        sales = {r[0]: r[1] for r in self.q(
            "SELECT date(date) d, SUM(total) FROM sales WHERE cancelled=0 AND date(date) BETWEEN ? AND ? GROUP BY d",
            (d1, d2))}
        gross = {r[0]: r[1] for r in self.q("""SELECT date(s.date) d, SUM(si.qty*(si.price-si.cost))
                 FROM sale_items si JOIN sales s ON s.id=si.sale_id
                 WHERE s.cancelled=0 AND date(s.date) BETWEEN ? AND ? GROUP BY d""", (d1, d2))}
        exp = {r[0]: r[1] for r in self.q(
            "SELECT date(date) d, SUM(amount) FROM expenses WHERE date(date) BETWEEN ? AND ? GROUP BY d", (d1, d2))}
        days = sorted(set(sales) | set(gross) | set(exp), reverse=True)
        return [(d, sales.get(d, 0), gross.get(d, 0), exp.get(d, 0), gross.get(d, 0) - exp.get(d, 0))
                for d in days]

    def kpis(self):
        t = date.today().isoformat()
        s = self.summary(t, t)
        cust = sum(max(c["balance"], 0) for c in self.customers())
        sup = sum(max(x["balance"], 0) for x in self.suppliers())
        stock = self.val("SELECT COALESCE(SUM(stock*cost),0) FROM v_products WHERE active=1 AND stock>0")
        return dict(sales=s["total"], profit=s["gross"], cust_debt=cust, sup_debt=sup, stock=stock)

    def report(self, name, d1, d2):
        """يرجع (العناوين، الصفوف)."""
        P = (d1, d2)
        if name == "ملخص الفترة":
            s = self.summary(d1, d2)
            rows = [("عدد الفواتير", s["count"]), ("إجمالي المبيعات", fmt(s["total"])),
                    ("الخصومات", fmt(s["discount"])),
                    ("متوسط الفاتورة", fmt(s["total"] / s["count"] if s["count"] else 0)),
                    ("تكلفة البضاعة المباعة", fmt(s["cost"])), ("الربح الإجمالي", fmt(s["gross"])),
                    ("هامش الربح %", pct(s["gross"], s["total"])), ("المصاريف", fmt(s["expenses"])),
                    ("صافي الربح", fmt(s["net"])), ("المقبوض عند البيع", fmt(s["cash"])),
                    ("تسديدات الديون المقبوضة", fmt(s["collected"])), ("الديون الجديدة", fmt(s["new_debt"]))]
            return ["البند", "القيمة"], rows
        if name == "الأرباح حسب اليوم":
            return (["اليوم", "المبيعات", "الربح الإجمالي", "المصاريف", "الصافي"],
                    [(d, fmt(a), fmt(g), fmt(x), fmt(n)) for d, a, g, x, n in self.profit_by_day(d1, d2)])
        if name in ("الأكثر مبيعاً", "الأكثر ربحاً"):
            order = "SUM(si.qty)" if name == "الأكثر مبيعاً" else "SUM(si.qty*(si.price-si.cost))"
            rows = self.q(f"""SELECT si.name n, SUM(si.qty) q, SUM(si.qty*si.price) s, SUM(si.qty*(si.price-si.cost)) g
                              FROM sale_items si JOIN sales s ON s.id=si.sale_id
                              WHERE s.cancelled=0 AND date(s.date) BETWEEN ? AND ?
                              GROUP BY si.product_id, si.name ORDER BY {order} DESC LIMIT 100""", P)
            return (["المنتج", "الكمية", "المبيعات", "الربح", "الهامش %"],
                    [(r["n"], fmtq(r["q"]), fmt(r["s"]), fmt(r["g"]), pct(r["g"], r["s"])) for r in rows])
        if name == "المبيعات حسب الفئة":
            rows = self.q("""SELECT COALESCE(NULLIF(p.category,''),'بدون فئة') c, SUM(si.qty) q,
                             SUM(si.qty*si.price) s, SUM(si.qty*(si.price-si.cost)) g
                             FROM sale_items si JOIN sales s ON s.id=si.sale_id LEFT JOIN products p ON p.id=si.product_id
                             WHERE s.cancelled=0 AND date(s.date) BETWEEN ? AND ? GROUP BY c ORDER BY s DESC""", P)
            return ["الفئة", "الكمية", "المبيعات", "الربح"], [(r["c"], fmtq(r["q"]), fmt(r["s"]), fmt(r["g"])) for r in rows]
        if name == "أفضل الزبائن":
            rows = self.q("""SELECT COALESCE(c.name,'زبون عابر') n, COUNT(*) k, SUM(s.total) t, MAX(date(s.date)) lastd
                             FROM sales s LEFT JOIN customers c ON c.id=s.customer_id
                             WHERE s.cancelled=0 AND date(s.date) BETWEEN ? AND ?
                             GROUP BY s.customer_id ORDER BY t DESC LIMIT 100""", P)
            return (["الزبون", "عدد الفواتير", "المشتريات", "آخر شراء"],
                    [(r["n"], r["k"], fmt(r["t"]), r["lastd"]) for r in rows])
        if name == "المصاريف حسب النوع":
            rows = self.q("""SELECT COALESCE(category,'') c, COUNT(*) k, SUM(amount) a FROM expenses
                             WHERE date(date) BETWEEN ? AND ? GROUP BY c ORDER BY a DESC""", P)
            return ["النوع", "العدد", "المبلغ"], [(r["c"] or "بدون نوع", r["k"], fmt(r["a"])) for r in rows]
        if name == "ديون الزبائن":
            debtors = [c for c in self.customers() if c["balance"] > 0.005]
            rows = [(c["name"], c["phone"], fmt(c["balance"])) for c in debtors]
            rows.append(("الإجمالي", "", fmt(sum(c["balance"] for c in debtors))))
            return ["الزبون", "الهاتف", "الدين"], rows
        if name == "ديون الموردين":
            debts = [s for s in self.suppliers() if s["balance"] > 0.005]
            rows = [(s["name"], s["phone"], fmt(s["balance"])) for s in debts]
            rows.append(("الإجمالي", "", fmt(sum(s["balance"] for s in debts))))
            return ["المورد", "الهاتف", "المستحق عليّ"], rows
        if name == "المخزون المنخفض":
            return (["المنتج", "الفئة", "المتوفر", "الحد الأدنى"],
                    [(p["name"], p["category"], fmtq(p["stock"]), fmtq(p["min_stock"]))
                     for p in self.products_all() if p["stock"] <= p["min_stock"]])
        if name == "قيمة المخزون":
            items = [p for p in self.products_all() if p["stock"] > 0]
            rows = [(p["name"], p["category"], fmtq(p["stock"]), fmt(p["stock"] * p["cost"]),
                     fmt(p["stock"] * p["price"])) for p in items]
            rows.append(("الإجمالي", "", "", fmt(sum(p["stock"] * p["cost"] for p in items)),
                         fmt(sum(p["stock"] * p["price"] for p in items))))
            return ["المنتج", "الفئة", "الكمية", "بسعر التكلفة", "بسعر البيع"], rows
        if name == "المخزون الراكد (90 يوماً)":
            limit = (date.today() - timedelta(days=90)).isoformat()
            rows = []
            for p in self.products_all():
                if p["stock"] <= 0:
                    continue
                last = self.one("""SELECT MAX(date(s.date)) d FROM sale_items si JOIN sales s ON s.id=si.sale_id
                                   WHERE si.product_id=? AND s.cancelled=0""", (p["id"],))["d"]
                if (last or "0000") < limit:
                    rows.append((p["name"], fmtq(p["stock"]), fmt(p["stock"] * p["cost"]), last or "لم يُبع أبداً"))
            return ["المنتج", "المتوفر", "قيمة التكلفة", "آخر بيع"], rows
        raise KeyError(name)

    # ---- النسخ الاحتياطي والاسترجاع
    def backup(self, folder):
        os.makedirs(folder, exist_ok=True)
        dest = os.path.join(folder, f"magasin_{datetime.now():%Y-%m-%d_%H%M%S}.db")
        b = sqlite3.connect(dest)
        with b:
            self.con.backup(b)
        b.close()
        return dest

    def daily_backup(self):
        """نسخة يومية تلقائية، وتُحفظ آخر 30 نسخة فقط."""
        os.makedirs(BACKUP_DIR, exist_ok=True)
        prefix = f"magasin_{date.today():%Y-%m-%d}"
        files = sorted(f for f in os.listdir(BACKUP_DIR) if f.endswith(".db"))
        if not any(f.startswith(prefix) for f in files):
            self.backup(BACKUP_DIR)
            files = sorted(f for f in os.listdir(BACKUP_DIR) if f.endswith(".db"))
        for old in files[:-30]:
            os.remove(os.path.join(BACKUP_DIR, old))

    def restore(self, src):
        """يستبدل قاعدة البيانات بالنسخة المختارة بعد نسخة أمان. يلزم إعادة التشغيل."""
        test = sqlite3.connect(src)
        try:
            test.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
        finally:
            test.close()
        self.backup(BACKUP_DIR)
        self.con.close()
        shutil.copy2(src, self.path)


# ============================================================== عناصر الواجهة المساعدة
QSS = """
QWidget { background:#f4f7fb; color:#1f2d3d; font-size:11pt; }
QLabel#kpi { background:#1f6feb; color:white; padding:10px; border-radius:8px; font-weight:bold; }
QPushButton { background:#ffffff; border:1px solid #c8d3e0; border-radius:6px; padding:7px 14px; }
QPushButton:hover { background:#e8f0fe; }
QPushButton#primary { background:#16a085; color:white; border:none; font-weight:bold; padding:12px; }
QLineEdit, QComboBox, QDateEdit { background:white; border:1px solid #c8d3e0; border-radius:6px; padding:6px; }
QTableWidget { background:white; alternate-background-color:#f1f6fc; gridline-color:#e3e9f1;
               border:1px solid #c8d3e0; border-radius:6px; }
QHeaderView::section { background:#dce9f7; padding:6px; border:none; font-weight:bold; }
QTabBar::tab { padding:10px 18px; background:#dce9f7; border-top-left-radius:6px;
               border-top-right-radius:6px; margin-left:2px; }
QTabBar::tab:selected { background:#1f6feb; color:white; }
"""


def make_table(headers):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    t.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    t.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
    t.setAlternatingRowColors(True)
    t.verticalHeader().setVisible(False)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    return t


def fill(t, rows):
    """rows = [(المفتاح, (قيم...))] أو [(المفتاح, (قيم...), لون_النص)]"""
    t.setRowCount(len(rows))
    for i, r in enumerate(rows):
        key, vals = r[0], r[1]
        color = r[2] if len(r) > 2 else None
        for j, v in enumerate(vals):
            it = QTableWidgetItem(str(v))
            it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if j == 0:
                it.setData(Qt.ItemDataRole.UserRole, key)
            if color:
                it.setForeground(QColor(color))
            t.setItem(i, j, it)


def cur_key(t):
    r = t.currentRow()
    return t.item(r, 0).data(Qt.ItemDataRole.UserRole) if r >= 0 else None


def warn(parent, text):
    QMessageBox.warning(parent, "تنبيه", text)


def info(parent, text):
    QMessageBox.information(parent, "معلومة", text)


def confirm(parent, text):
    return QMessageBox.question(parent, "تأكيد", text) == QMessageBox.StandardButton.Yes


class Form(QDialog):
    def __init__(self, parent, title, fields, values=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(380)
        lay = QFormLayout(self)
        self.w = {}
        values = values or {}
        for key, label in fields:
            v = values.get(key)
            txt = fmtq(v) if isinstance(v, (int, float)) else ("" if v is None else str(v))
            e = QLineEdit(txt)
            if key == "password":
                e.setEchoMode(QLineEdit.EchoMode.Password)
            lay.addRow(label + ":", e)
            self.w[key] = e
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)

    def values(self):
        return {k: e.text() for k, e in self.w.items()}


def ask(parent, title, fields, values=None):
    d = Form(parent, title, fields, values)
    return d.values() if d.exec() == QDialog.DialogCode.Accepted else None


class DateRange(QWidget):
    """فترة زمنية: قائمة جاهزة أو تاريخ يدوي."""

    def __init__(self, on_change, default_index=2):
        super().__init__()
        self.on_change = on_change
        self._busy = True
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.preset = QComboBox()
        self.preset.addItems(["اليوم", "هذا الأسبوع", "هذا الشهر", "هذه السنة", "كل الفترات"])
        self.preset.setCurrentIndex(default_index)
        self.d1, self.d2 = QDateEdit(), QDateEdit()
        for d in (self.d1, self.d2):
            d.setCalendarPopup(True)
            d.setDisplayFormat("yyyy-MM-dd")
        lay.addWidget(QLabel("الفترة:"))
        lay.addWidget(self.preset)
        lay.addWidget(QLabel("من:"))
        lay.addWidget(self.d1)
        lay.addWidget(QLabel("إلى:"))
        lay.addWidget(self.d2)
        self._set_dates(default_index)
        self.preset.currentIndexChanged.connect(self._on_preset)
        self.d1.dateChanged.connect(self._manual)
        self.d2.dateChanged.connect(self._manual)
        self._busy = False

    def _set_dates(self, i):
        t = QDate.currentDate()
        if i == 0:
            a = b = t
        elif i == 1:
            a, b = t.addDays(-(t.dayOfWeek() - 1)), t
        elif i == 2:
            a, b = QDate(t.year(), t.month(), 1), t
        elif i == 3:
            a, b = QDate(t.year(), 1, 1), t
        else:
            a, b = QDate(2000, 1, 1), QDate(2100, 12, 31)
        self._busy = True
        self.d1.setDate(a)
        self.d2.setDate(b)
        self._busy = False

    def _on_preset(self, i):
        self._set_dates(i)
        self.on_change()

    def _manual(self, *_):
        if not self._busy:
            self.on_change()

    def get(self):
        return self.d1.date().toString("yyyy-MM-dd"), self.d2.date().toString("yyyy-MM-dd")


class TableView(QDialog):
    """نافذة عرض جدول مع تصدير PDF و CSV."""

    def __init__(self, parent, db, title, headers, rows):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(900, 600)
        self.db, self.title, self.headers, self.rows = db, title, headers, rows
        lay = QVBoxLayout(self)
        self.t = make_table(headers)
        fill(self.t, [(i, r) for i, r in enumerate(rows)])
        lay.addWidget(self.t)
        bar = QHBoxLayout()
        for txt, fn in (("📄 PDF", self.pdf), ("📊 CSV (Excel)", self.csv)):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            bar.addWidget(b)
        bar.addStretch()
        lay.addLayout(bar)

    def pdf(self):
        export_pdf(self.db, self.title, "", self.headers, self.rows)

    def csv(self):
        export_csv(self, self.title, self.headers, self.rows)


# ============================================================== تسجيل الدخول
class Login(QDialog):
    def __init__(self, db):
        super().__init__()
        self.db, self.user = db, None
        self.setWindowTitle("تسجيل الدخول")
        self.setMinimumWidth(340)
        lay = QFormLayout(self)
        self.u, self.p = QLineEdit(), QLineEdit()
        self.p.setEchoMode(QLineEdit.EchoMode.Password)
        lay.addRow("اسم المستخدم:", self.u)
        lay.addRow("كلمة السر:", self.p)
        b = QPushButton("دخول")
        b.setObjectName("primary")
        b.clicked.connect(self.try_login)
        self.p.returnPressed.connect(self.try_login)
        lay.addRow(b)
        lay.addRow(QLabel("أول تشغيل: admin / admin"))

    def try_login(self):
        u = self.db.authenticate(self.u.text().strip(), self.p.text())
        if u:
            self.user = u
            self.accept()
        else:
            QMessageBox.warning(self, "خطأ", "اسم المستخدم أو كلمة السر غير صحيحة")


# ============================================================== تبويب البيع
class PosTab(QWidget):
    KINDS = [("وصل 80 مم", "80"), ("وصل 58 مم", "58"), ("فاتورة حقيقية A4", "real"),
             ("فاتورة افتراضية A4", "proforma"), ("فاتورة شكلية A4", "simple")]

    def __init__(self, win):
        super().__init__()
        self.win, self.db = win, win.db
        self.cart, self.paid_auto = [], True

        left = QVBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("🔍 امسح الباركود أو اكتب اسم المنتج ثم Enter")
        self.search.setMinimumHeight(42)
        self.results = make_table(["المنتج", "السعر", "المخزون"])
        self.search.textChanged.connect(self.search_changed)
        self.search.returnPressed.connect(self.enter)
        self.results.itemDoubleClicked.connect(lambda *_: self.add_selected())
        left.addWidget(self.search)
        left.addWidget(self.results)

        right = QVBoxLayout()
        self.cart_t = make_table(["المنتج", "الكمية", "السعر", "المجموع"])
        self.cust = QComboBox()
        self.disc, self.paid = QLineEdit("0"), QLineEdit("0")
        self.disc.textEdited.connect(lambda *_: self.recalc())
        self.paid.textEdited.connect(self.paid_typed)
        self.kind = QComboBox()
        self.kind.addItems([k[0] for k in self.KINDS])
        self.total_lbl = QLabel()
        self.total_lbl.setStyleSheet("font-size:18pt;font-weight:bold;color:#1f6feb")
        self.rest_lbl = QLabel()
        self.rest_lbl.setStyleSheet("color:#c0392b;font-weight:bold")

        btns = QHBoxLayout()
        for txt, fn in (("＋", lambda: self.bump(1)), ("−", lambda: self.bump(-1)),
                        ("حذف", self.remove), ("تعديل السعر", self.edit_price),
                        ("فاتورة جديدة", self.clear)):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            btns.addWidget(b)
        form = QFormLayout()
        form.addRow("الزبون:", self.cust)
        form.addRow("الخصم:", self.disc)
        form.addRow("المدفوع:", self.paid)
        form.addRow("نوع الوصل:", self.kind)
        ok = QPushButton("✔ تأكيد البيع")
        ok.setObjectName("primary")
        ok.clicked.connect(self.confirm)
        right.addWidget(self.cart_t)
        right.addLayout(btns)
        right.addLayout(form)
        right.addWidget(self.total_lbl)
        right.addWidget(self.rest_lbl)
        right.addWidget(ok)

        lay = QHBoxLayout(self)
        lay.addLayout(left, 1)
        lay.addLayout(right, 1)
        self.refresh()

    def refresh(self):
        cur = self.cust.currentData()
        self.cust.clear()
        self.cust.addItem("زبون عابر", None)
        for c in self.db.customers():
            self.cust.addItem(c["name"], c["id"])
        idx = self.cust.findData(cur) if cur is not None else 0
        self.cust.setCurrentIndex(max(idx, 0))
        self.search_changed(self.search.text())

    def search_changed(self, text):
        rows = self.db.search_products(text.strip()) if text.strip() else []
        fill(self.results, [(r["id"], (r["name"], fmt(r["price"]), fmtq(r["stock"])),
                             "#c62828" if r["stock"] <= 0 else None) for r in rows])

    def enter(self):
        t = self.search.text().strip()
        if not t:
            return
        hit = self.db.one("SELECT id FROM products WHERE active=1 AND barcode=?", (t,))
        if hit:
            self.add(hit["id"])
        elif self.results.rowCount():
            self.add(self.results.item(0, 0).data(Qt.ItemDataRole.UserRole))
        else:
            return info(self, "لا يوجد منتج مطابق")
        self.search.clear()

    def add_selected(self):
        k = cur_key(self.results)
        if k is not None:
            self.add(k)

    def add(self, pid):
        for it in self.cart:
            if it["pid"] == pid:
                it["qty"] += 1
                break
        else:
            p = self.db.product(pid)
            self.cart.append(dict(pid=pid, name=p["name"], qty=1.0, price=p["price"], cost=p["cost"]))
        self.paid_auto = True
        self.redraw()

    def redraw(self):
        fill(self.cart_t, [(i, (it["name"], fmtq(it["qty"]), fmt(it["price"]),
                                fmt(it["qty"] * it["price"]))) for i, it in enumerate(self.cart)])
        self.recalc()

    def bump(self, d):
        i = cur_key(self.cart_t)
        if i is None:
            return
        self.cart[i]["qty"] += d
        if self.cart[i]["qty"] <= 0:
            del self.cart[i]
        self.redraw()

    def remove(self):
        i = cur_key(self.cart_t)
        if i is not None:
            del self.cart[i]
            self.redraw()

    def edit_price(self):
        i = cur_key(self.cart_t)
        if i is None:
            return
        v, ok = QInputDialog.getDouble(self, "السعر", self.cart[i]["name"], self.cart[i]["price"], 0, 1e12, 2)
        if ok:
            self.cart[i]["price"] = v
            self.redraw()

    def totals(self):
        sub = sum(i["qty"] * i["price"] for i in self.cart)
        disc = min(max(num(self.disc.text()), 0), sub)
        return sub, disc, sub - disc

    def recalc(self):
        _, _, total = self.totals()
        if self.paid_auto:
            self.paid.setText(f"{total:.2f}")
        self.total_lbl.setText(f"الصافي: {fmt(total)} دج")
        diff = total - num(self.paid.text())
        self.rest_lbl.setText(f"دين: {fmt(diff)} دج" if diff > 0.005 else
                              (f"الباقي للزبون: {fmt(-diff)} دج" if diff < -0.005 else ""))

    def paid_typed(self, *_):
        self.paid_auto = False
        self.recalc()

    def clear(self):
        self.cart, self.paid_auto = [], True
        self.disc.setText("0")
        self.paid.setText("0")
        self.cust.setCurrentIndex(0)
        self.redraw()

    def confirm(self):
        if not self.cart:
            return warn(self, "الفاتورة فارغة")
        _, disc, total = self.totals()
        paid_entered = num(self.paid.text())
        paid = min(paid_entered, total)
        cid = self.cust.currentData()
        if total - paid > 0.005:
            if cid is None:
                return warn(self, "البيع بالدين يتطلب اختيار زبون مسجّل")
            c = self.db.customer(cid)
            if c["credit_limit"] > 0 and c["balance"] + (total - paid) > c["credit_limit"]:
                if not confirm(self, f"سيتجاوز الدين السقف المسموح ({fmt(c['credit_limit'])}). متابعة؟"):
                    return
        short = [i["name"] for i in self.cart if i["qty"] > self.db.product(i["pid"])["stock"] + 1e-9]
        neg = False
        if short:
            if not confirm(self, "الكمية أكبر من المخزون في:\n" + "\n".join(short) + "\n\nمتابعة؟"):
                return
            neg = True
        try:
            sid = self.db.create_sale(self.cart, cid, disc, paid, allow_negative=neg)
        except ValueError as ex:
            return QMessageBox.critical(self, "خطأ", str(ex))

        change = paid_entered - total
        if change > 0.005:
            info(self, f"أعد للزبون: {fmt(change)} دج")
        self.clear()
        self.win.refresh()

        code = self.KINDS[self.kind.currentIndex()][1]
        size = code if code in ("58", "80") else "a4"
        if confirm(self, "طباعة الوصل / الفاتورة الآن؟"):
            print_now(invoice_html(self.db, sid, code, size), size, self)


# ============================================================== المخزون والملصقات
class ProductsTab(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win, self.db = win, win.db
        lay = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("بحث بالاسم أو الفئة أو الباركود (يمكن كتابة عدة كلمات)")
        self.search.textChanged.connect(lambda *_: self.refresh())
        self.info = QLabel()
        self.t = make_table(["الباركود", "المنتج", "الفئة", "المخزون", "الحد الأدنى", "سعر الشراء", "سعر البيع"])
        lay.addWidget(self.search)
        lay.addWidget(self.info)
        lay.addWidget(self.t)
        bar = QHBoxLayout()
        for txt, fn in (("➕ إضافة", self.add), ("✏ تعديل", self.edit), ("📥 استلام بضاعة", self.receive),
                        ("⚠ كسر / تلف", self.damage), ("🔢 تسوية جرد", self.stocktake),
                        ("📜 حركات المنتج", self.history), ("🏷 طباعة ملصقات", self.labels),
                        ("🗑 حذف", self.delete)):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            bar.addWidget(b)
        lay.addLayout(bar)
        self.refresh()

    def refresh(self):
        rows = self.db.search_products(self.search.text().strip())
        fill(self.t, [(r["id"], (r["barcode"] or "", r["name"], r["category"], fmtq(r["stock"]),
                                 fmtq(r["min_stock"]), fmt(r["cost"]), fmt(r["price"])),
                       "#c62828" if r["stock"] <= r["min_stock"] else None) for r in rows])
        val = sum(r["stock"] * r["cost"] for r in rows if r["stock"] > 0)
        self.info.setText(f"{len(rows)} منتج | قيمة المخزون بالتكلفة: {fmt(val)} | الأحمر = تحت الحد الأدنى")

    def _save(self, v, pid=None):
        try:
            self.db.save_product(v, pid)
        except ValueError as ex:
            return warn(self, str(ex))
        self.win.refresh()

    def add(self):
        v = ask(self, "منتج جديد", PRODUCT_FIELDS + [("opening", "الكمية الحالية في المحل")], {"opening": "0"})
        if v:
            self._save(v)

    def edit(self):
        pid = cur_key(self.t)
        if pid is None:
            return warn(self, "اختر منتجاً أولاً")
        v = ask(self, "تعديل منتج", PRODUCT_FIELDS, dict(self.db.product(pid)))
        if v:
            self._save(v, pid)

    def delete(self):
        pid = cur_key(self.t)
        if pid is not None and confirm(self, "حذف هذا المنتج؟ (تبقى فواتيره القديمة محفوظة)"):
            self.db.delete_product(pid)
            self.win.refresh()

    def receive(self):
        pid = cur_key(self.t)
        if pid is None:
            return warn(self, "اختر منتجاً أولاً")
        p = self.db.product(pid)
        sups = self.db.suppliers()
        if not sups:
            v = ask(self, "مورد جديد", PARTY_FIELDS)
            if not v:
                return
            try:
                self.db.save_supplier(v)
            except ValueError as ex:
                return warn(self, str(ex))
            sups = self.db.suppliers()
        names = [s["name"] for s in sups]
        name, ok = QInputDialog.getItem(self, "المورد", "اختر المورد:", names, 0, False)
        if not ok:
            return
        sup = sups[names.index(name)]
        v = ask(self, f"استلام: {p['name']}", [("qty", "الكمية المستلمة"), ("cost", "سعر الشراء للوحدة")],
                {"cost": p["cost"]})
        if not v:
            return
        qty, cost = num(v["qty"]), num(v["cost"])
        if qty <= 0:
            return warn(self, "الكمية يجب أن تكون أكبر من صفر")
        paid, ok = QInputDialog.getDouble(self, "الدفع", f"المبلغ المدفوع للمورد (الإجمالي {fmt(qty * cost)}):",
                                          qty * cost, 0, 1e12, 2)
        if not ok:
            return
        try:
            self.db.receive(sup["id"], pid, qty, cost, paid, ref=sup["name"])
        except ValueError as ex:
            return warn(self, str(ex))
        self.win.refresh()

    def damage(self):
        pid = cur_key(self.t)
        if pid is None:
            return warn(self, "اختر منتجاً أولاً")
        v = ask(self, "كسر / تلف", [("qty", "الكمية التالفة"), ("note", "ملاحظة")])
        if v and num(v["qty"]) > 0:
            self.db.move_stock(pid, -num(v["qty"]), "damage", self.db.product(pid)["cost"], v["note"])
            self.win.refresh()

    def stocktake(self):
        pid = cur_key(self.t)
        if pid is None:
            return warn(self, "اختر منتجاً أولاً")
        p = self.db.product(pid)
        v = ask(self, "تسوية جرد", [("actual", f"الكمية الفعلية في الرف (المسجّل: {fmtq(p['stock'])})")],
                {"actual": fmtq(p["stock"])})
        if v:
            self.db.stocktake(pid, num(v["actual"]))
            self.win.refresh()

    def history(self):
        pid = cur_key(self.t)
        if pid is None:
            return warn(self, "اختر منتجاً أولاً")
        rows = [(m["date"], MOVE_LABELS.get(m["type"], m["type"]), fmtq(m["qty"]), m["ref"])
                for m in self.db.movements(pid)]
        TableView(self, self.db, "حركات: " + self.db.product(pid)["name"],
                  ["التاريخ", "النوع", "الكمية", "مرجع"], rows).exec()

    def labels(self):
        pid = cur_key(self.t)
        prods = [self.db.product(pid)] if pid is not None else self.db.search_products(self.search.text().strip())
        if not prods:
            return warn(self, "لا توجد منتجات للطباعة")
        choice, ok = QInputDialog.getItem(self, "مقاس الملصق", "اختر المقاس:", list(LABEL_SIZES), 0, False)
        if not ok:
            return
        copies, ok = QInputDialog.getInt(self, "عدد النسخ", "عدد النسخ لكل منتج:", 1, 1, 500)
        if not ok:
            return
        cols, w, h = LABEL_SIZES[choice]
        res = {}
        html_text = labels_html(self.db.settings(), prods, copies, cols, w, h, res)
        open_pdf(html_text, f"ملصقات_{datetime.now():%Y%m%d_%H%M%S}", "a4", res, margin=5)


# ============================================================== الزبائن
class CustomersTab(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win, self.db = win, win.db
        lay = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("بحث بالاسم أو الهاتف")
        self.search.textChanged.connect(lambda *_: self.refresh())
        self.info = QLabel()
        self.t = make_table(["الزبون", "الهاتف", "العنوان", "سقف الدين", "الدين الحالي"])
        lay.addWidget(self.search)
        lay.addWidget(self.info)
        lay.addWidget(self.t)
        bar = QHBoxLayout()
        for txt, fn in (("➕ إضافة زبون", self.add), ("✏ تعديل", self.edit), ("💰 تسديد دين", self.pay),
                        ("📜 كشف حساب", self.statement), ("🗑 حذف", self.delete)):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            bar.addWidget(b)
        lay.addLayout(bar)
        self.refresh()

    def refresh(self):
        rows = self.db.customers(self.search.text().strip())
        fill(self.t, [(r["id"], (r["name"], r["phone"], r["address"], fmt(r["credit_limit"]), fmt(r["balance"])),
                       "#c62828" if r["balance"] > 0.005 else None) for r in rows])
        self.info.setText(f"{len(rows)} زبون | مجموع الديون: {fmt(sum(max(r['balance'], 0) for r in rows))}")

    def add(self):
        v = ask(self, "زبون جديد", CUSTOMER_FIELDS, {"credit_limit": 0})
        if v:
            try:
                self.db.save_customer(v)
            except ValueError as ex:
                return warn(self, str(ex))
            self.win.refresh()

    def edit(self):
        cid = cur_key(self.t)
        if cid is None:
            return warn(self, "اختر زبوناً أولاً")
        v = ask(self, "تعديل زبون", CUSTOMER_FIELDS, dict(self.db.customer(cid)))
        if v:
            try:
                self.db.save_customer(v, cid)
            except ValueError as ex:
                return warn(self, str(ex))
            self.win.refresh()

    def delete(self):
        cid = cur_key(self.t)
        if cid is None or not confirm(self, "حذف هذا الزبون؟"):
            return
        try:
            self.db.delete_customer(cid)
        except ValueError as ex:
            return warn(self, str(ex))
        self.win.refresh()

    def pay(self):
        cid = cur_key(self.t)
        if cid is None:
            return warn(self, "اختر زبوناً أولاً")
        c = self.db.customer(cid)
        v = ask(self, "تسديد دين", [("amount", "المبلغ المسدَّد"), ("note", "ملاحظة")],
                {"amount": fmtq(max(c["balance"], 0))})
        if v:
            try:
                self.db.add_payment(cid, num(v["amount"]), v["note"])
            except ValueError as ex:
                return warn(self, str(ex))
            self.win.refresh()

    def statement(self):
        cid = cur_key(self.t)
        if cid is None:
            return warn(self, "اختر زبوناً أولاً")
        rows = [(d, w, fmt(a), fmt(b2), fmt(bal)) for d, w, a, b2, bal in self.db.customer_statement(cid)]
        TableView(self, self.db, "كشف حساب: " + self.db.customer(cid)["name"],
                  ["التاريخ", "البيان", "عليه", "له (تسديد)", "الرصيد"], rows).exec()


# ============================================================== الموردون
class SuppliersTab(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win, self.db = win, win.db
        lay = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("بحث باسم المورد")
        self.search.textChanged.connect(lambda *_: self.refresh())
        self.info = QLabel()
        self.t = make_table(["المورد", "الهاتف", "العنوان", "المستحق عليّ"])
        lay.addWidget(self.search)
        lay.addWidget(self.info)
        lay.addWidget(self.t)
        bar = QHBoxLayout()
        for txt, fn in (("➕ إضافة مورد", self.add), ("✏ تعديل", self.edit), ("💰 تسديد للمورد", self.pay),
                        ("📜 كشف حساب", self.statement), ("🗑 حذف", self.delete)):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            bar.addWidget(b)
        lay.addLayout(bar)
        self.refresh()

    def refresh(self):
        rows = self.db.suppliers(self.search.text().strip())
        fill(self.t, [(r["id"], (r["name"], r["phone"], r["address"], fmt(r["balance"])),
                       "#c62828" if r["balance"] > 0.005 else None) for r in rows])
        self.info.setText(f"{len(rows)} مورد | مجموع المستحقات: {fmt(sum(max(r['balance'], 0) for r in rows))}")

    def add(self):
        v = ask(self, "مورد جديد", PARTY_FIELDS)
        if v:
            try:
                self.db.save_supplier(v)
            except ValueError as ex:
                return warn(self, str(ex))
            self.win.refresh()

    def edit(self):
        sid = cur_key(self.t)
        if sid is None:
            return warn(self, "اختر مورداً أولاً")
        v = ask(self, "تعديل مورد", PARTY_FIELDS, dict(self.db.supplier(sid)))
        if v:
            try:
                self.db.save_supplier(v, sid)
            except ValueError as ex:
                return warn(self, str(ex))
            self.win.refresh()

    def pay(self):
        sid = cur_key(self.t)
        if sid is None:
            return warn(self, "اختر مورداً أولاً")
        s = self.db.supplier(sid)
        v = ask(self, "تسديد للمورد", [("amount", "المبلغ المدفوع"), ("note", "ملاحظة")],
                {"amount": fmtq(max(s["balance"], 0))})
        if v:
            try:
                self.db.pay_supplier(sid, num(v["amount"]), v["note"])
            except ValueError as ex:
                return warn(self, str(ex))
            self.win.refresh()

    def statement(self):
        sid = cur_key(self.t)
        if sid is None:
            return warn(self, "اختر مورداً أولاً")
        rows = [(d, w, fmt(a), fmt(b2), fmt(bal)) for d, w, a, b2, bal in self.db.supplier_statement(sid)]
        TableView(self, self.db, "كشف حساب مورد: " + self.db.supplier(sid)["name"],
                  ["التاريخ", "البيان", "عليّ", "تسديد", "الرصيد"], rows).exec()

    def delete(self):
        sid = cur_key(self.t)
        if sid is None or not confirm(self, "حذف هذا المورد؟"):
            return
        try:
            self.db.delete_supplier(sid)
        except ValueError as ex:
            return warn(self, str(ex))
        self.win.refresh()


# ============================================================== الفواتير
class SalesTab(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win, self.db = win, win.db
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.period = DateRange(self.refresh)
        self.info = QLabel()
        top.addWidget(self.period, 1)
        top.addWidget(self.info)
        lay.addLayout(top)
        self.t = make_table(["رقم الفاتورة", "التاريخ", "الزبون", "البائع", "الصافي", "المدفوع", "الدين", "الحالة"])
        lay.addWidget(self.t)
        bar = QHBoxLayout()
        self.kind = QComboBox()
        self.kind.addItems([k[0] for k in PosTab.KINDS])
        b1 = QPushButton("📄 معاينة PDF")
        b1.clicked.connect(self.preview)
        b2 = QPushButton("🖨 طباعة")
        b2.clicked.connect(self.print_)
        b3 = QPushButton("❌ إلغاء الفاتورة")
        b3.clicked.connect(self.cancel)
        bar.addWidget(QLabel("النوع:"))
        bar.addWidget(self.kind)
        bar.addWidget(b1)
        bar.addWidget(b2)
        bar.addStretch()
        bar.addWidget(b3)
        lay.addLayout(bar)
        self.refresh()

    def refresh(self):
        d1, d2 = self.period.get()
        rows = self.db.sales(d1, d2)
        fill(self.t, [(r["id"], (r["invoice_no"], r["date"][:16], r["cname"], r["seller"], fmt(r["total"]),
                                 fmt(r["paid"]), fmt(r["total"] - r["paid"]),
                                 "ملغاة" if r["cancelled"] else "سارية"),
                       "#8a8f98" if r["cancelled"] else None) for r in rows])
        ok = [r for r in rows if not r["cancelled"]]
        self.info.setText(f"{len(ok)} فاتورة | المبيعات: {fmt(sum(r['total'] for r in ok))}")

    def _target(self):
        sid = cur_key(self.t)
        if sid is None:
            warn(self, "اختر فاتورة أولاً")
            return None
        code = PosTab.KINDS[self.kind.currentIndex()][1]
        size = code if code in ("58", "80") else "a4"
        return sid, code, size

    def preview(self):
        t = self._target()
        if t:
            sid, code, size = t
            inv = self.db.sale_full(sid)[0]["invoice_no"]
            open_pdf(invoice_html(self.db, sid, code, size), f"{inv}_{code}", size)

    def print_(self):
        t = self._target()
        if t:
            sid, code, size = t
            print_now(invoice_html(self.db, sid, code, size), size, self)

    def cancel(self):
        sid = cur_key(self.t)
        if sid is None:
            return warn(self, "اختر فاتورة أولاً")
        if not confirm(self, "إلغاء الفاتورة وإرجاع البضاعة إلى المخزون؟\n(لا يمكن التراجع)"):
            return
        try:
            self.db.cancel_sale(sid)
        except ValueError as ex:
            return warn(self, str(ex))
        self.win.refresh()


# ============================================================== المصاريف
class ExpensesTab(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win, self.db = win, win.db
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.period = DateRange(self.refresh)
        self.info = QLabel()
        top.addWidget(self.period, 1)
        top.addWidget(self.info)
        lay.addLayout(top)
        self.t = make_table(["التاريخ", "النوع", "المبلغ", "ملاحظة"])
        lay.addWidget(self.t)
        bar = QHBoxLayout()
        for txt, fn in (("➕ إضافة مصروف", self.add), ("🗑 حذف", self.delete)):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            bar.addWidget(b)
        bar.addStretch()
        lay.addLayout(bar)
        self.refresh()

    def refresh(self):
        d1, d2 = self.period.get()
        rows = self.db.expenses(d1, d2)
        fill(self.t, [(r["id"], (r["date"], r["category"], fmt(r["amount"]), r["note"])) for r in rows])
        self.info.setText(f"المجموع: {fmt(sum(r['amount'] for r in rows))} دج")

    def add(self):
        v = ask(self, "مصروف جديد", EXPENSE_FIELDS, {"date": date.today().isoformat()})
        if v:
            try:
                self.db.add_expense(v)
            except ValueError as ex:
                return warn(self, str(ex))
            self.win.refresh()

    def delete(self):
        eid = cur_key(self.t)
        if eid is None or not confirm(self, "حذف هذا المصروف؟"):
            return
        self.db.delete_expense(eid)
        self.win.refresh()


# ============================================================== التقارير
class ReportsTab(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win, self.db = win, win.db
        self.headers, self.rows = [], []
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.name = QComboBox()
        self.name.addItems(DB.REPORTS)
        self.name.currentIndexChanged.connect(lambda *_: self.refresh())
        self.period = DateRange(self.refresh)
        top.addWidget(QLabel("التقرير:"))
        top.addWidget(self.name, 1)
        lay.addLayout(top)
        lay.addWidget(self.period)
        self.t = make_table([])
        lay.addWidget(self.t)
        bar = QHBoxLayout()
        b1 = QPushButton("📄 تصدير PDF")
        b1.clicked.connect(self.pdf)
        b2 = QPushButton("📊 تصدير CSV (Excel)")
        b2.clicked.connect(self.csv)
        bar.addWidget(b1)
        bar.addWidget(b2)
        bar.addStretch()
        lay.addLayout(bar)
        self.refresh()

    def refresh(self, *_):
        d1, d2 = self.period.get()
        try:
            self.headers, self.rows = self.db.report(self.name.currentText(), d1, d2)
        except Exception as ex:
            return warn(self, f"تعذّر إنشاء التقرير: {ex}")
        self.t.clear()
        self.t.setColumnCount(len(self.headers))
        self.t.setHorizontalHeaderLabels(self.headers)
        fill(self.t, [(i, r) for i, r in enumerate(self.rows)])

    def _title(self):
        d1, d2 = self.period.get()
        return self.name.currentText(), f"من {d1} إلى {d2}"

    def pdf(self):
        title, period = self._title()
        html_text = report_html(self.db.settings(), title, period, self.headers, self.rows)
        open_pdf(html_text, f"rapport_{datetime.now():%Y%m%d_%H%M%S}", "a4")

    def csv(self):
        export_csv(self, self._title()[0], self.headers, self.rows)


# ============================================================== الإعدادات والمستخدمون
class SettingsTab(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win, self.db = win, win.db
        lay = QVBoxLayout(self)

        shop = QHBoxLayout()
        b = QPushButton("✏ تعديل معلومات المحل (تظهر على الفواتير)")
        b.clicked.connect(self.edit_shop)
        shop.addWidget(b)
        shop.addStretch()
        lay.addLayout(shop)

        lay.addWidget(QLabel("<b>المستخدمون</b>"))
        self.users = make_table(["اسم المستخدم", "الاسم الكامل", "الدور"])
        lay.addWidget(self.users)
        ub = QHBoxLayout()
        for txt, fn in (("➕ مستخدم جديد", self.add_user), ("🔑 تغيير كلمة سري", self.change_pw)):
            bt = QPushButton(txt)
            bt.clicked.connect(fn)
            ub.addWidget(bt)
        ub.addStretch()
        lay.addLayout(ub)

        lay.addWidget(QLabel("<b>النسخ الاحتياطي</b>"))
        lay.addWidget(QLabel("يُنشأ نسخ يومي تلقائياً عند فتح البرنامج (آخر 30 نسخة) داخل مجلد sauvegardes."))
        bb = QHBoxLayout()
        b1 = QPushButton("💾 نسخة احتياطية الآن (إلى فلاشة أو مجلد)")
        b1.clicked.connect(self.backup)
        b2 = QPushButton("♻ استرجاع من نسخة")
        b2.clicked.connect(self.restore)
        bb.addWidget(b1)
        bb.addWidget(b2)
        bb.addStretch()
        lay.addLayout(bb)
        lay.addStretch()
        self.refresh()

    def refresh(self):
        us = self.db.users()
        fill(self.users, [(u["id"], (u["username"], u["full_name"],
                                     "مدير" if u["role"] == "admin" else "بائع")) for u in us])

    def _is_admin(self):
        if self.db.user["role"] != "admin":
            warn(self, "هذه العملية للمدير فقط")
            return False
        return True

    def edit_shop(self):
        if not self._is_admin():
            return
        v = ask(self, "معلومات المحل", SHOP_FIELDS, self.db.settings())
        if v:
            self.db.save_settings({k: v[k].strip() for k in v})
            self.win.refresh()

    def add_user(self):
        if not self._is_admin():
            return
        v = ask(self, "مستخدم جديد", [("username", "اسم المستخدم"), ("full_name", "الاسم الكامل"),
                                      ("password", "كلمة السر"), ("role", "الدور: admin أو cashier")],
                {"role": "cashier"})
        if v:
            try:
                self.db.add_user(v)
            except ValueError as ex:
                return warn(self, str(ex))
            self.refresh()

    def change_pw(self):
        v = ask(self, "تغيير كلمة السر", [("password", "كلمة السر الجديدة")])
        if v:
            try:
                self.db.set_password(self.db.user["id"], v["password"])
            except ValueError as ex:
                return warn(self, str(ex))
            info(self, "تم تغيير كلمة السر")

    def backup(self):
        folder = QFileDialog.getExistingDirectory(self, "اختر مجلد الحفظ (مثلاً الفلاشة)")
        if folder:
            info(self, "تم إنشاء النسخة:\n" + self.db.backup(folder))

    def restore(self):
        if not self._is_admin():
            return
        path, _ = QFileDialog.getOpenFileName(self, "اختر ملف النسخة", "", "SQLite (*.db)")
        if path and confirm(self, "سيتم استبدال البيانات الحالية بالنسخة المختارة.\n"
                                  "تُحفظ نسخة أمان تلقائياً. متابعة؟"):
            try:
                self.db.restore(path)
            except Exception as ex:
                return warn(self, f"فشل الاسترجاع: {ex}")
            info(self, "تم الاسترجاع. أعد تشغيل البرنامج.")
            QApplication.instance().quit()


# ============================================================== النافذة الرئيسية
class Main(QMainWindow):
    def __init__(self, db):
        super().__init__()
        self.db = db
        self.setWindowTitle(f"برنامج تسيير المحل — {db.user['full_name'] or db.user['username']}")
        self.resize(1250, 800)
        root = QWidget()
        self.setCentralWidget(root)
        lay = QVBoxLayout(root)
        self.kpi = QLabel()
        self.kpi.setObjectName("kpi")
        self.kpi.setWordWrap(True)
        self.tab_widget = QTabWidget()
        self.modules = [PosTab(self), SalesTab(self), ProductsTab(self), CustomersTab(self),
                        SuppliersTab(self), ExpensesTab(self), ReportsTab(self), SettingsTab(self)]
        names = ["🛒 البيع", "🧾 الفواتير", "📦 المخزون والملصقات", "👥 الزبائن", "🚚 الموردون",
                 "💸 المصاريف", "📊 التقارير", "⚙ الإعدادات"]
        for w, n in zip(self.modules, names):
            self.tab_widget.addTab(w, n)
        lay.addWidget(self.kpi)
        lay.addWidget(self.tab_widget)
        self.refresh()

    def refresh(self):
        k = self.db.kpis()
        self.kpi.setText(
            f"مبيعات اليوم: {fmt(k['sales'])}   |   ربح اليوم: {fmt(k['profit'])}   |   "
            f"ديون الزبائن: {fmt(k['cust_debt'])}   |   ديون الموردين: {fmt(k['sup_debt'])}   |   "
            f"قيمة المخزون: {fmt(k['stock'])}")
        for m in self.modules:
            if hasattr(m, "refresh"):
                m.refresh()


def main():
    app = QApplication(sys.argv)
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    app.setStyleSheet(QSS)
    db = DB()
    try:
        db.daily_backup()
    except OSError:
        pass
    login = Login(db)
    if login.exec() != QDialog.DialogCode.Accepted:
        return 0
    db.user = login.user
    win = Main(db)
    win.showMaximized()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())