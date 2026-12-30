# -*- coding: utf-8 -*-
"""
برنامج تسيير محل أواني منزلية
- يعمل بدون انترنت، مستخدم واحد، محل واحد
- يحتاج Python 3.8+ فقط (Tkinter و SQLite مدمجان، لا حاجة لتثبيت أي شيء)
التشغيل:  python magasin.py
"""
import csv
import html
import os
import shutil
import sqlite3
import sys
import webbrowser
from datetime import date, datetime, timedelta

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk
except ImportError:  # يسمح باختبار منطق البرنامج بدون واجهة
    tk = ttk = messagebox = simpledialog = filedialog = None

APP_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
DB_PATH = os.path.join(APP_DIR, "magasin.db")
BACKUP_DIR = os.path.join(APP_DIR, "sauvegardes")
INVOICE_DIR = os.path.join(APP_DIR, "factures")

MOVE_LABELS = {
    "purchase": "شراء / استلام", "sale": "بيع", "cancel": "إلغاء فاتورة",
    "adjust": "تسوية جرد", "damage": "كسر / تلف", "opening": "رصيد افتتاحي",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS products(
    id INTEGER PRIMARY KEY, barcode TEXT UNIQUE, name TEXT NOT NULL, category TEXT DEFAULT '',
    cost REAL DEFAULT 0, price REAL DEFAULT 0, min_stock REAL DEFAULT 0, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS stock_movements(
    id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id),
    type TEXT NOT NULL, qty REAL NOT NULL, unit_cost REAL DEFAULT 0, ref TEXT DEFAULT '', date TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS customers(
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT DEFAULT '', address TEXT DEFAULT '',
    credit_limit REAL DEFAULT 0, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS sales(
    id INTEGER PRIMARY KEY, invoice_no TEXT UNIQUE, customer_id INTEGER REFERENCES customers(id),
    date TEXT NOT NULL, subtotal REAL, discount REAL DEFAULT 0, total REAL, paid REAL,
    note TEXT DEFAULT '', cancelled INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS sale_items(
    id INTEGER PRIMARY KEY, sale_id INTEGER NOT NULL REFERENCES sales(id),
    product_id INTEGER REFERENCES products(id), name TEXT, qty REAL, price REAL, cost REAL);
CREATE TABLE IF NOT EXISTS payments(
    id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id),
    amount REAL NOT NULL, date TEXT NOT NULL, note TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS expenses(
    id INTEGER PRIMARY KEY, date TEXT NOT NULL, category TEXT, amount REAL NOT NULL, note TEXT DEFAULT '');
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
"""

DEFAULT_SETTINGS = {
    "shop_name": "محل الأواني المنزلية", "phone": "", "address": "",
    "nif": "", "rc": "", "nis": "", "ai": "",
    "currency": "دج", "footer": "شكراً لزيارتكم",
}

_T = {ord(a): b for a, b in zip("٠١٢٣٤٥٦٧٨٩", "0123456789")}
_T.update({ord("٫"): ".", ord(","): ".", ord("٬"): "", ord(" "): ""})


def num(s, default=0.0):
    """تحويل نص (حتى بالأرقام العربية) إلى رقم."""
    try:
        return float(str(s).translate(_T) or 0)
    except ValueError:
        return default


def fmt(x):
    return f"{(x or 0):,.2f}".replace(",", " ")


def fmtq(x):
    x = x or 0
    return str(int(x)) if abs(x - round(x)) < 1e-9 else f"{x:.2f}"


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ======================================================================
#                              طبقة البيانات
# ======================================================================
class DB:
    def __init__(self, path=DB_PATH):
        self.con = sqlite3.connect(path)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA foreign_keys=ON")
        self.con.executescript(SCHEMA)
        for k, v in DEFAULT_SETTINGS.items():
            self.con.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
        self.con.commit()

    def q(self, sql, a=()):
        return self.con.execute(sql, a).fetchall()

    def x(self, sql, a=()):
        with self.con:
            return self.con.execute(sql, a).lastrowid

    # ---- الإعدادات
    def settings(self):
        return {r["key"]: r["value"] for r in self.q("SELECT * FROM settings")}

    def set_setting(self, k, v):
        self.x("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (k, v))

    # ---- المنتجات والمخزون
    def products(self, text=""):
        sql, a = "SELECT * FROM v_products WHERE active=1", []
        if text:
            sql += " AND (name LIKE ? OR barcode LIKE ? OR category LIKE ?)"
            a = [f"%{text}%"] * 3
        return self.q(sql + " ORDER BY name", a)

    def product(self, pid):
        r = self.q("SELECT * FROM v_products WHERE id=?", (pid,))
        return r[0] if r else None

    def categories(self):
        return [r[0] for r in self.q("SELECT DISTINCT category FROM products WHERE active=1 AND category<>'' ORDER BY 1")]

    def save_product(self, d, pid=None):
        if not d["name"].strip():
            raise ValueError("اسم المنتج مطلوب")
        barcode = d["barcode"].strip() or None
        vals = (barcode, d["name"].strip(), d["category"].strip(), num(d["cost"]), num(d["price"]), num(d["min_stock"]))
        try:
            with self.con:
                if pid:
                    self.con.execute("UPDATE products SET barcode=?,name=?,category=?,cost=?,price=?,min_stock=? WHERE id=?",
                                     vals + (pid,))
                else:
                    pid = self.con.execute(
                        "INSERT INTO products(barcode,name,category,cost,price,min_stock) VALUES(?,?,?,?,?,?)", vals).lastrowid
                    opening = num(d.get("opening", 0))
                    if opening:
                        self.con.execute(
                            "INSERT INTO stock_movements(product_id,type,qty,unit_cost,date) VALUES(?,?,?,?,?)",
                            (pid, "opening", opening, num(d["cost"]), now()))
        except sqlite3.IntegrityError:
            raise ValueError("هذا الباركود مستعمل لمنتج آخر")
        return pid

    def delete_product(self, pid):
        self.x("UPDATE products SET active=0, barcode=NULL WHERE id=?", (pid,))

    def move_stock(self, pid, qty, mtype, unit_cost=0.0, ref=""):
        """qty موجبة = دخول، سالبة = خروج. الشراء يحدّث متوسط التكلفة المرجّح."""
        with self.con:
            p = self.product(pid)
            if mtype == "purchase" and unit_cost > 0 and qty > 0:
                st = p["stock"]
                new_cost = (st * p["cost"] + qty * unit_cost) / (st + qty) if st > 0 else unit_cost
                self.con.execute("UPDATE products SET cost=? WHERE id=?", (round(new_cost, 4), pid))
            self.con.execute(
                "INSERT INTO stock_movements(product_id,type,qty,unit_cost,ref,date) VALUES(?,?,?,?,?,?)",
                (pid, mtype, qty, unit_cost, ref, now()))

    def set_stock(self, pid, actual):
        diff = actual - self.product(pid)["stock"]
        if abs(diff) > 1e-9:
            self.move_stock(pid, diff, "adjust")
        return diff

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
        r = self.q("SELECT * FROM v_customers WHERE id=?", (cid,))
        return r[0] if r else None

    def save_customer(self, d, cid=None):
        if not d["name"].strip():
            raise ValueError("اسم الزبون مطلوب")
        vals = (d["name"].strip(), d["phone"].strip(), d["address"].strip(), num(d["credit_limit"]))
        if cid:
            self.x("UPDATE customers SET name=?,phone=?,address=?,credit_limit=? WHERE id=?", vals + (cid,))
            return cid
        return self.x("INSERT INTO customers(name,phone,address,credit_limit) VALUES(?,?,?,?)", vals)

    def delete_customer(self, cid):
        c = self.customer(cid)
        if abs(c["balance"]) > 0.005:
            raise ValueError("لا يمكن حذف زبون عليه رصيد غير مسدد")
        self.x("UPDATE customers SET active=0 WHERE id=?", (cid,))

    def add_payment(self, cid, amount, note=""):
        if amount <= 0:
            raise ValueError("المبلغ يجب أن يكون أكبر من صفر")
        self.x("INSERT INTO payments(customer_id,amount,date,note) VALUES(?,?,?,?)", (cid, amount, now(), note))

    def statement(self, cid):
        rows = self.q("""
            SELECT date, 'فاتورة '||invoice_no AS what, total-paid AS debit, 0 AS credit FROM sales
              WHERE customer_id=? AND cancelled=0 AND total-paid>0.005
            UNION ALL SELECT date, 'تسديد '||COALESCE(note,''), 0, amount FROM payments WHERE customer_id=?
            ORDER BY 1""", (cid, cid))
        out, bal = [], 0.0
        for r in rows:
            bal += r["debit"] - r["credit"]
            out.append((r["date"], r["what"], r["debit"], r["credit"], bal))
        return out

    # ---- المبيعات
    def create_sale(self, items, customer_id, discount, paid, note="", allow_negative=False):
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
                "INSERT INTO sales(invoice_no,customer_id,date,subtotal,discount,total,paid,note) VALUES(?,?,?,?,?,?,?,?)",
                (inv, customer_id, now(), subtotal, discount, total, paid, note)).lastrowid
            for i in items:
                self.con.execute("INSERT INTO sale_items(sale_id,product_id,name,qty,price,cost) VALUES(?,?,?,?,?,?)",
                                 (sid, i["pid"], i["name"], i["qty"], i["price"], i["cost"]))
                self.con.execute(
                    "INSERT INTO stock_movements(product_id,type,qty,unit_cost,ref,date) VALUES(?,?,?,?,?,?)",
                    (i["pid"], "sale", -i["qty"], i["cost"], inv, now()))
        return sid

    def cancel_sale(self, sid):
        with self.con:
            s = self.con.execute("SELECT * FROM sales WHERE id=?", (sid,)).fetchone()
            if s["cancelled"]:
                raise ValueError("الفاتورة ملغاة من قبل")
            self.con.execute("UPDATE sales SET cancelled=1 WHERE id=?", (sid,))
            for it in self.con.execute("SELECT * FROM sale_items WHERE sale_id=?", (sid,)).fetchall():
                self.con.execute(
                    "INSERT INTO stock_movements(product_id,type,qty,unit_cost,ref,date) VALUES(?,?,?,?,?,?)",
                    (it["product_id"], "cancel", it["qty"], it["cost"], s["invoice_no"], now()))

    def sales(self, d1, d2):
        return self.q("""SELECT s.*, COALESCE(c.name,'زبون عابر') AS cname FROM sales s
                         LEFT JOIN customers c ON c.id=s.customer_id
                         WHERE date(s.date) BETWEEN ? AND ? ORDER BY s.id DESC""", (d1, d2))

    def sale_full(self, sid):
        s = self.q("""SELECT s.*, COALESCE(c.name,'زبون عابر') AS cname, c.phone AS cphone, c.address AS caddr
                      FROM sales s LEFT JOIN customers c ON c.id=s.customer_id WHERE s.id=?""", (sid,))[0]
        return s, self.q("SELECT * FROM sale_items WHERE sale_id=?", (sid,))

    # ---- المصاريف
    def expenses(self, d1, d2):
        return self.q("SELECT * FROM expenses WHERE date BETWEEN ? AND ? ORDER BY date DESC, id DESC", (d1, d2))

    def add_expense(self, d, category, amount, note):
        if amount <= 0:
            raise ValueError("المبلغ يجب أن يكون أكبر من صفر")
        self.x("INSERT INTO expenses(date,category,amount,note) VALUES(?,?,?,?)", (d, category, amount, note))

    # ---- التقارير
    def report(self, name, d1, d2):
        P = (d1, d2)
        W = "s.cancelled=0 AND date(s.date) BETWEEN ? AND ?"
        if name == "ملخص الفترة":
            r = self.q(f"SELECT COUNT(*) n, COALESCE(SUM(total),0) t, COALESCE(SUM(paid),0) p, "
                       f"COALESCE(SUM(discount),0) d FROM sales s WHERE {W}", P)[0]
            cost = self.q(f"SELECT COALESCE(SUM(si.qty*si.cost),0) FROM sale_items si JOIN sales s ON s.id=si.sale_id WHERE {W}", P)[0][0]
            exp = self.q("SELECT COALESCE(SUM(amount),0) FROM expenses WHERE date BETWEEN ? AND ?", P)[0][0]
            pay = self.q("SELECT COALESCE(SUM(amount),0) FROM payments WHERE date(date) BETWEEN ? AND ?", P)[0][0]
            gross = r["t"] - cost
            rows = [("عدد الفواتير", r["n"]), ("إجمالي المبيعات", fmt(r["t"])), ("إجمالي الخصومات", fmt(r["d"])),
                    ("متوسط الفاتورة", fmt(r["t"] / r["n"] if r["n"] else 0)),
                    ("تكلفة البضاعة المباعة", fmt(cost)), ("الربح الإجمالي", fmt(gross)),
                    ("هامش الربح %", f"{(gross / r['t'] * 100 if r['t'] else 0):.1f}"),
                    ("المصاريف", fmt(exp)), ("صافي الربح", fmt(gross - exp)),
                    ("المقبوض عند البيع", fmt(r["p"])), ("تسديدات الديون المقبوضة", fmt(pay)),
                    ("الديون الجديدة", fmt(r["t"] - r["p"]))]
            return ["البند", "القيمة"], rows
        if name == "المبيعات اليومية":
            rows = self.q(f"SELECT date(s.date), COUNT(*), SUM(total), SUM(discount) FROM sales s WHERE {W} "
                          f"GROUP BY 1 ORDER BY 1 DESC", P)
            return ["اليوم", "عدد الفواتير", "المبيعات", "الخصومات"], [(r[0], r[1], fmt(r[2]), fmt(r[3])) for r in rows]
        if name == "ساعات الذروة":
            rows = self.q(f"SELECT strftime('%H',s.date)||':00', COUNT(*), SUM(total) FROM sales s WHERE {W} GROUP BY 1 ORDER BY 2 DESC", P)
            return ["الساعة", "عدد الفواتير", "المبيعات"], [(r[0], r[1], fmt(r[2])) for r in rows]

        def prod_rows(order):
            rows = self.q(f"""SELECT si.name, SUM(si.qty), SUM(si.qty*si.price), SUM(si.qty*(si.price-si.cost))
                              FROM sale_items si JOIN sales s ON s.id=si.sale_id WHERE {W}
                              GROUP BY si.product_id, si.name ORDER BY {order} DESC LIMIT 100""", P)
            return ["المنتج", "الكمية", "المبيعات", "الربح", "الهامش %"], [
                (r[0], fmtq(r[1]), fmt(r[2]), fmt(r[3]), f"{(r[3] / r[2] * 100 if r[2] else 0):.1f}") for r in rows]
        if name == "الأكثر مبيعاً (كمية)":
            return prod_rows(2)
        if name == "الأكثر ربحاً":
            return prod_rows(4)
        if name == "المبيعات حسب الفئة":
            rows = self.q(f"""SELECT COALESCE(NULLIF(p.category,''),'بدون فئة'), SUM(si.qty), SUM(si.qty*si.price),
                              SUM(si.qty*(si.price-si.cost)) FROM sale_items si JOIN sales s ON s.id=si.sale_id
                              LEFT JOIN products p ON p.id=si.product_id WHERE {W} GROUP BY 1 ORDER BY 3 DESC""", P)
            return ["الفئة", "الكمية", "المبيعات", "الربح"], [(r[0], fmtq(r[1]), fmt(r[2]), fmt(r[3])) for r in rows]
        if name == "أفضل الزبائن":
            rows = self.q(f"""SELECT COALESCE(c.name,'زبون عابر'), COUNT(*), SUM(s.total), MAX(date(s.date))
                              FROM sales s LEFT JOIN customers c ON c.id=s.customer_id WHERE {W}
                              GROUP BY s.customer_id ORDER BY 3 DESC LIMIT 100""", P)
            return ["الزبون", "عدد الفواتير", "المشتريات", "آخر شراء"], [(r[0], r[1], fmt(r[2]), r[3]) for r in rows]
        if name == "المصاريف حسب النوع":
            rows = self.q("SELECT COALESCE(category,''), COUNT(*), SUM(amount) FROM expenses WHERE date BETWEEN ? AND ? GROUP BY 1 ORDER BY 3 DESC", P)
            return ["النوع", "العدد", "المبلغ"], [(r[0], r[1], fmt(r[2])) for r in rows]
        if name == "مخزون منخفض (للطلب)":
            rows = self.q("SELECT name, category, stock, min_stock FROM v_products WHERE active=1 AND stock<=min_stock ORDER BY stock")
            return ["المنتج", "الفئة", "المتوفر", "الحد الأدنى"], [(r[0], r[1], fmtq(r[2]), fmtq(r[3])) for r in rows]
        if name == "مخزون راكد (90 يوماً)":
            limit = (date.today() - timedelta(days=90)).isoformat()
            rows = self.q("""SELECT p.name, p.stock, p.stock*p.cost,
                (SELECT MAX(date(s.date)) FROM sale_items si JOIN sales s ON s.id=si.sale_id
                 WHERE si.product_id=p.id AND s.cancelled=0) AS last_sale
                FROM v_products p WHERE p.active=1 AND p.stock>0
                AND COALESCE((SELECT MAX(date(s.date)) FROM sale_items si JOIN sales s ON s.id=si.sale_id
                 WHERE si.product_id=p.id AND s.cancelled=0),'0000')<? ORDER BY 3 DESC""", (limit,))
            return ["المنتج", "المتوفر", "قيمة التكلفة", "آخر بيع"], [(r[0], fmtq(r[1]), fmt(r[2]), r[3] or "لم يُبع") for r in rows]
        if name == "قيمة المخزون":
            rows = self.q("""SELECT COALESCE(NULLIF(category,''),'بدون فئة'), COUNT(*), SUM(stock), SUM(stock*cost), SUM(stock*price)
                             FROM v_products WHERE active=1 AND stock>0 GROUP BY 1 ORDER BY 4 DESC""")
            data = [(r[0], r[1], fmtq(r[2]), fmt(r[3]), fmt(r[4])) for r in rows]
            data.append(("الإجمالي", sum(r[1] for r in rows), "", fmt(sum(r[3] for r in rows)), fmt(sum(r[4] for r in rows))))
            return ["الفئة", "عدد المنتجات", "الكمية", "بسعر التكلفة", "بسعر البيع"], data
        if name == "ديون الزبائن":
            rows = self.q("""SELECT c.name, c.phone, c.balance,
                (SELECT MAX(date(date)) FROM sales WHERE customer_id=c.id AND cancelled=0) FROM v_customers c
                WHERE c.active=1 AND c.balance>0.005 ORDER BY c.balance DESC""")
            data = [(r[0], r[1], fmt(r[2]), r[3]) for r in rows]
            data.append(("الإجمالي", "", fmt(sum(r[2] for r in rows)), ""))
            return ["الزبون", "الهاتف", "الدين", "آخر شراء"], data
        raise KeyError(name)

    REPORT_NAMES = ["ملخص الفترة", "المبيعات اليومية", "ساعات الذروة", "الأكثر مبيعاً (كمية)", "الأكثر ربحاً",
                    "المبيعات حسب الفئة", "أفضل الزبائن", "المصاريف حسب النوع", "مخزون منخفض (للطلب)",
                    "مخزون راكد (90 يوماً)", "قيمة المخزون", "ديون الزبائن"]

    # ---- النسخ الاحتياطي
    def backup(self, folder=BACKUP_DIR):
        os.makedirs(folder, exist_ok=True)
        dest = os.path.join(folder, f"magasin_{datetime.now():%Y-%m-%d_%H%M%S}.db")
        b = sqlite3.connect(dest)
        with b:
            self.con.backup(b)
        b.close()
        return dest

    def daily_backup(self):
        os.makedirs(BACKUP_DIR, exist_ok=True)
        today = f"magasin_{date.today():%Y-%m-%d}"
        files = sorted(f for f in os.listdir(BACKUP_DIR) if f.endswith(".db"))
        if not any(f.startswith(today) for f in files):
            self.backup()
        files = sorted(f for f in os.listdir(BACKUP_DIR) if f.endswith(".db"))
        for old in files[:-30]:
            os.remove(os.path.join(BACKUP_DIR, old))


# ======================================================================
#                              الفاتورة (HTML)
# ======================================================================
def invoice_html(db, sid, mode="a4"):
    st = db.settings()
    s, items = db.sale_full(sid)
    e = html.escape
    cur = e(st.get("currency", ""))
    ticket = mode == "ticket"
    legal = " | ".join(f"{lbl}: {e(st[k])}" for k, lbl in
                       (("nif", "NIF"), ("nis", "NIS"), ("rc", "RC"), ("ai", "AI")) if st.get(k))
    rows = "".join(
        f"<tr><td>{i}</td><td class='n'>{e(it['name'])}</td><td>{fmtq(it['qty'])}</td>"
        f"<td>{fmt(it['price'])}</td><td>{fmt(it['qty'] * it['price'])}</td></tr>"
        for i, it in enumerate(items, 1))
    rest = s["total"] - s["paid"]
    css = ("@page{size:80mm auto;margin:3mm} body{width:72mm;font-size:12px}" if ticket
           else "@page{size:A4;margin:15mm} body{font-size:14px}")
    cancelled = "<h2 style='color:#c00;text-align:center'>فاتورة ملغاة</h2>" if s["cancelled"] else ""
    cust = "" if s["customer_id"] is None else (
        f"<div>الهاتف: {e(s['cphone'] or '')}</div><div>العنوان: {e(s['caddr'] or '')}</div>")
    return f"""<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<title>{e(s['invoice_no'])}</title><style>
{css}
body{{font-family:Tahoma,Arial,sans-serif;color:#000;margin:0 auto}}
h1{{text-align:center;margin:4px 0}} .c{{text-align:center}}
table{{width:100%;border-collapse:collapse;margin:8px 0}}
th,td{{border:1px solid #444;padding:4px 6px;text-align:center}} td.n{{text-align:right}}
th{{background:#eee}} .tot td{{font-weight:bold}} .meta{{display:flex;justify-content:space-between}}
.noprint{{text-align:center;margin:10px}} @media print{{.noprint{{display:none}}}}
</style></head><body>
<div class="noprint"><button onclick="window.print()">🖨 طباعة</button></div>
<h1>{e(st['shop_name'])}</h1>
<div class="c">{e(st['address'])} {('— هاتف: ' + e(st['phone'])) if st['phone'] else ''}</div>
<div class="c" style="font-size:11px">{legal}</div><hr>{cancelled}
<div class="meta"><div><b>فاتورة رقم: {e(s['invoice_no'])}</b></div><div>{e(s['date'][:16])}</div></div>
<div><b>الزبون:</b> {e(s['cname'])}</div>{cust}
<table><tr><th>#</th><th>البيان</th><th>الكمية</th><th>السعر</th><th>المبلغ</th></tr>{rows}
<tr class="tot"><td colspan="4">المجموع</td><td>{fmt(s['subtotal'])}</td></tr>
{f'<tr><td colspan="4">الخصم</td><td>{fmt(s["discount"])}</td></tr>' if s['discount'] else ''}
<tr class="tot"><td colspan="4">الصافي ({cur})</td><td>{fmt(s['total'])}</td></tr>
<tr><td colspan="4">المدفوع</td><td>{fmt(s['paid'])}</td></tr>
{f'<tr class="tot"><td colspan="4">الباقي (دين)</td><td>{fmt(rest)}</td></tr>' if rest > 0.005 else ''}
</table><div class="c">{e(st['footer'])}</div></body></html>"""


def write_invoice(db, sid, mode="a4"):
    os.makedirs(INVOICE_DIR, exist_ok=True)
    s, _ = db.sale_full(sid)
    path = os.path.join(INVOICE_DIR, f"{s['invoice_no']}_{mode}.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(invoice_html(db, sid, mode))
    return path


def open_invoice(db, sid, mode="a4"):
    webbrowser.open("file://" + os.path.abspath(write_invoice(db, sid, mode)).replace("\\", "/"))


# ======================================================================
#                              الواجهة
# ======================================================================
FONT = ("Segoe UI", 11)


def make_tree(parent, cols, height=14):
    """cols: [(id, عنوان, عرض, محاذاة)]"""
    fr = ttk.Frame(parent)
    tree = ttk.Treeview(fr, columns=[c[0] for c in cols], show="headings", height=height, selectmode="browse")
    for cid, title, w, anc in cols:
        tree.heading(cid, text=title)
        tree.column(cid, width=w, anchor=anc, stretch=True)
    sb = ttk.Scrollbar(fr, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=sb.set)
    tree.pack(side="left", fill="both", expand=True)
    sb.pack(side="right", fill="y")
    tree.frame = fr
    tree.tag_configure("low", foreground="#c62828", background="#fff0f0")
    tree.tag_configure("cancelled", foreground="#8a8f98", background="#f1f3f5")
    tree.tag_configure("odd", background="#f1f7ff")
    return tree


def fill(tree, rows, tags=None):
    tree.delete(*tree.get_children())
    for i, r in enumerate(rows):
        vals = r["values"] if isinstance(r, dict) else r
        iid = r.get("iid") if isinstance(r, dict) else None
        tg = (r.get("tags", ()) if isinstance(r, dict) else ()) or (("odd",) if i % 2 else ())
        tree.insert("", "end", iid=iid, values=vals, tags=tg)


class Dialog(tk.Toplevel if tk else object):
    def __init__(self, parent, title, fields, values=None, hint=""):
        super().__init__(parent)
        self.title(title)
        self.transient(parent)
        self.result = None
        self.vars = {}
        values = values or {}
        r = 0
        if hint:
            ttk.Label(self, text=hint, foreground="#555").grid(row=0, column=0, columnspan=2, padx=10, pady=(8, 0))
            r = 1
        first = None
        for key, label in fields:
            ttk.Label(self, text=label).grid(row=r, column=1, sticky="e", padx=10, pady=4)
            v = tk.StringVar(value="" if values.get(key) is None else str(values.get(key)))
            e = ttk.Entry(self, textvariable=v, width=34, justify="right")
            e.grid(row=r, column=0, padx=10, pady=4)
            first = first or e
            self.vars[key] = v
            r += 1
        bf = ttk.Frame(self)
        bf.grid(row=r, column=0, columnspan=2, pady=10)
        ttk.Button(self, text="حفظ", command=self.ok).grid(in_=bf, row=0, column=0, padx=6)
        ttk.Button(self, text="إلغاء", command=self.destroy).grid(in_=bf, row=0, column=1, padx=6)
        self.bind("<Return>", lambda e: self.ok())
        self.bind("<Escape>", lambda e: self.destroy())
        if first:
            first.focus_set()
        self.grab_set()
        self.wait_window(self)

    def ok(self):
        self.result = {k: v.get() for k, v in self.vars.items()}
        self.destroy()


def ask(parent, title, fields, values=None, hint=""):
    return Dialog(parent, title, fields, values, hint).result


def show_table(parent, title, cols, rows, width=760):
    w = tk.Toplevel(parent)
    w.title(title)
    t = make_tree(w, [(f"c{i}", c, max(80, width // len(cols)), "center") for i, c in enumerate(cols)], height=18)
    t.frame.pack(fill="both", expand=True, padx=8, pady=8)
    fill(t, rows)
    w.geometry(f"{width}x460")


# ---------------------------------------------------------------- البيع
class PosTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app, self.db = app, app.db
        self.cart = []
        self.paid_auto = True
        self.cust_ids = [None]

        top = ttk.Frame(self)
        top.pack(fill="x", padx=8, pady=6)
        ttk.Label(top, text="الباركود أو اسم المنتج (Enter للإضافة):").pack(side="right")
        self.q = tk.StringVar()
        self.entry = ttk.Entry(top, textvariable=self.q, font=("Segoe UI", 13), justify="right")
        self.entry.pack(side="right", fill="x", expand=True, padx=8)
        self.entry.bind("<Return>", self.on_enter)
        self.entry.bind("<KeyRelease>", self.on_type)

        mid = ttk.Frame(self)
        mid.pack(fill="both", expand=True, padx=8)
        right = ttk.LabelFrame(mid, text="الفاتورة")
        right.pack(side="right", fill="both", expand=True)
        left = ttk.LabelFrame(mid, text="نتائج البحث (انقر مرتين للإضافة)")
        left.pack(side="left", fill="both", expand=False)

        self.cart_t = make_tree(right, [("name", "المنتج", 230, "e"), ("qty", "الكمية", 70, "center"),
                                        ("price", "السعر", 90, "center"), ("sum", "المبلغ", 100, "center")], height=12)
        self.cart_t.frame.pack(fill="both", expand=True, padx=4, pady=4)
        self.cart_t.bind("<Double-1>", lambda e: self.edit_qty())
        bb = ttk.Frame(right)
        bb.pack(fill="x", padx=4, pady=2)
        for txt, cmd in (("حذف السطر", self.remove), ("تعديل السعر", self.edit_price),
                         ("تعديل الكمية", self.edit_qty), ("−", lambda: self.bump(-1)), ("+", lambda: self.bump(1))):
            ttk.Button(bb, text=txt, command=cmd, width=11 if len(txt) > 1 else 4).pack(side="right", padx=2)

        self.res_t = make_tree(left, [("name", "المنتج", 190, "e"), ("price", "السعر", 70, "center"),
                                      ("stock", "المخزون", 60, "center")], height=12)
        self.res_t.frame.pack(fill="both", expand=True, padx=4, pady=4)
        self.res_t.bind("<Double-1>", lambda e: self.add_selected())

        bot = ttk.LabelFrame(self, text="الدفع")
        bot.pack(fill="x", padx=8, pady=6)
        ttk.Label(bot, text="الزبون:").grid(row=0, column=5, padx=4, pady=4)
        self.cust = ttk.Combobox(bot, state="readonly", width=28, justify="right")
        self.cust.grid(row=0, column=4, padx=4)
        ttk.Label(bot, text="الخصم:").grid(row=0, column=3, padx=4)
        self.disc = tk.StringVar(value="0")
        d = ttk.Entry(bot, textvariable=self.disc, width=10, justify="center")
        d.grid(row=0, column=2, padx=4)
        d.bind("<KeyRelease>", lambda e: self.totals())
        ttk.Label(bot, text="المدفوع:").grid(row=0, column=1, padx=4)
        self.paid = tk.StringVar(value="0")
        p = ttk.Entry(bot, textvariable=self.paid, width=12, justify="center")
        p.grid(row=0, column=0, padx=4)
        p.bind("<KeyRelease>", self.on_paid_typed)
        self.total_lbl = ttk.Label(bot, text="الصافي: 0.00", font=("Segoe UI", 16, "bold"), foreground="#1a5fb4")
        self.total_lbl.grid(row=1, column=3, columnspan=3, pady=6)
        self.rest_lbl = ttk.Label(bot, text="", font=("Segoe UI", 11, "bold"), foreground="#c0392b")
        self.rest_lbl.grid(row=1, column=0, columnspan=3)
        self.print_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(bot, text="عرض الإيصال بعد البيع", variable=self.print_var).grid(row=2, column=3, columnspan=3)
        ttk.Button(bot, text="✔ تأكيد البيع", command=self.confirm, style="Accent.TButton").grid(row=2, column=1, columnspan=2, padx=4, pady=4)
        ttk.Button(bot, text="فاتورة جديدة", command=self.clear).grid(row=2, column=0, padx=4)
        self.refresh()

    def refresh(self):
        cs = self.db.customers()
        self.cust_ids = [None] + [c["id"] for c in cs]
        self.cust["values"] = ["زبون عابر"] + [f"{c['name']} {c['phone']}".strip() for c in cs]
        if self.cust.current() < 0:
            self.cust.current(0)
        self.on_type()

    def on_type(self, e=None):
        txt = self.q.get().strip()
        rows = self.db.products(txt)[:60] if txt else []
        fill(self.res_t, [{"iid": str(r["id"]), "values": (r["name"], fmt(r["price"]), fmtq(r["stock"])),
                           "tags": ("low",) if r["stock"] <= 0 else ()} for r in rows])

    def on_enter(self, e=None):
        txt = self.q.get().strip()
        if not txt:
            return
        hit = self.db.q("SELECT id FROM products WHERE active=1 AND barcode=?", (txt,))
        if hit:
            self.add(hit[0]["id"])
        else:
            kids = self.res_t.get_children()
            if kids:
                self.add(int(kids[0]))
            else:
                messagebox.showinfo("بحث", "لا يوجد منتج مطابق")
                return
        self.q.set("")
        self.on_type()

    def add_selected(self):
        sel = self.res_t.selection()
        if sel:
            self.add(int(sel[0]))
            self.entry.focus_set()

    def add(self, pid):
        for it in self.cart:
            if it["pid"] == pid:
                it["qty"] += 1
                break
        else:
            p = self.db.product(pid)
            self.cart.append({"pid": pid, "name": p["name"], "qty": 1.0, "price": p["price"], "cost": p["cost"]})
        self.redraw()

    def sel_idx(self):
        s = self.cart_t.selection()
        return int(s[0]) if s else None

    def redraw(self, keep=None):
        fill(self.cart_t, [{"iid": str(i), "values": (it["name"], fmtq(it["qty"]), fmt(it["price"]),
                                                      fmt(it["qty"] * it["price"]))} for i, it in enumerate(self.cart)])
        if keep is not None and keep < len(self.cart):
            self.cart_t.selection_set(str(keep))
        self.totals()

    def bump(self, d):
        i = self.sel_idx()
        if i is None:
            return
        self.cart[i]["qty"] += d
        if self.cart[i]["qty"] <= 0:
            del self.cart[i]
            i = None
        self.redraw(i)

    def edit_qty(self):
        i = self.sel_idx()
        if i is None:
            return
        v = simpledialog.askstring("الكمية", self.cart[i]["name"], initialvalue=fmtq(self.cart[i]["qty"]), parent=self)
        if v is not None and num(v) > 0:
            self.cart[i]["qty"] = num(v)
            self.redraw(i)

    def edit_price(self):
        i = self.sel_idx()
        if i is None:
            return
        v = simpledialog.askstring("السعر", self.cart[i]["name"], initialvalue=fmt(self.cart[i]["price"]).replace(" ", ""), parent=self)
        if v is not None and num(v) >= 0:
            self.cart[i]["price"] = num(v)
            self.redraw(i)

    def remove(self):
        i = self.sel_idx()
        if i is not None:
            del self.cart[i]
            self.redraw()

    def calc(self):
        sub = sum(i["qty"] * i["price"] for i in self.cart)
        disc = min(max(num(self.disc.get()), 0), sub)
        return sub, disc, sub - disc

    def totals(self):
        sub, disc, total = self.calc()
        self.total_lbl.config(text=f"الصافي: {fmt(total)}")
        if self.paid_auto:
            self.paid.set(fmt(total).replace(" ", ""))
        self.update_rest()

    def update_rest(self):
        _, _, total = self.calc()
        diff = total - num(self.paid.get())
        self.rest_lbl.config(text=f"الباقي دين: {fmt(diff)}" if diff > 0.005 else
                             (f"الباقي للزبون: {fmt(-diff)}" if diff < -0.005 else ""))

    def on_paid_typed(self, e=None):
        self.paid_auto = False
        self.update_rest()

    def clear(self):
        self.cart, self.paid_auto = [], True
        self.disc.set("0")
        self.cust.current(0)
        self.redraw()
        self.entry.focus_set()

    def confirm(self):
        if not self.cart:
            return messagebox.showwarning("تنبيه", "الفاتورة فارغة")
        sub, disc, total = self.calc()
        paid = min(num(self.paid.get()), total)
        cid = self.cust_ids[self.cust.current()]
        debt = total - paid
        if debt > 0.005:
            if cid is None:
                return messagebox.showwarning("دين", "البيع بالآجل يتطلب اختيار زبون مسجّل")
            c = self.db.customer(cid)
            if c["credit_limit"] > 0 and c["balance"] + debt > c["credit_limit"]:
                if not messagebox.askyesno("سقف الدين", f"سيتجاوز الدين السقف المسموح ({fmt(c['credit_limit'])}).\nمتابعة؟"):
                    return
        neg = False
        short = [i["name"] for i in self.cart if i["qty"] > self.db.product(i["pid"])["stock"] + 1e-9]
        if short:
            if not messagebox.askyesno("المخزون", "الكمية أكبر من المخزون المسجّل في:\n" + "\n".join(short) + "\n\nمتابعة؟"):
                return
            neg = True
        try:
            sid = self.db.create_sale(self.cart, cid, disc, paid, allow_negative=neg)
        except ValueError as ex:
            return messagebox.showerror("خطأ", str(ex))
        change = num(self.paid.get()) - total
        if change > 0.005:
            messagebox.showinfo("الباقي للزبون", f"أعد للزبون: {fmt(change)}")
        if self.print_var.get():
            open_invoice(self.db, sid, "ticket")
        self.clear()
        self.app.refresh_all(skip=self)


# ---------------------------------------------------------------- المنتجات
class ProductsTab(ttk.Frame):
    FIELDS = [("barcode", "الباركود"), ("name", "الاسم"), ("category", "الفئة"), ("cost", "سعر الشراء"),
              ("price", "سعر البيع"), ("min_stock", "الحد الأدنى للمخزون")]

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app, self.db = app, app.db
        top = ttk.Frame(self)
        top.pack(fill="x", padx=8, pady=6)
        ttk.Label(top, text="بحث:").pack(side="right")
        self.q = tk.StringVar()
        e = ttk.Entry(top, textvariable=self.q, justify="right", width=30)
        e.pack(side="right", padx=6)
        e.bind("<KeyRelease>", lambda ev: self.refresh())
        self.info = ttk.Label(top, foreground="#555")
        self.info.pack(side="left")
        self.t = make_tree(self, [("barcode", "الباركود", 120, "center"), ("name", "المنتج", 260, "e"),
                                  ("cat", "الفئة", 120, "center"), ("stock", "المخزون", 80, "center"),
                                  ("min", "الحد الأدنى", 80, "center"), ("cost", "التكلفة", 90, "center"),
                                  ("price", "سعر البيع", 90, "center")], height=18)
        self.t.frame.pack(fill="both", expand=True, padx=8)
        bf = ttk.Frame(self)
        bf.pack(fill="x", padx=8, pady=6)
        for txt, cmd in (("حركات المنتج", self.history), ("كسر / تلف", self.damage), ("تسوية جرد", self.stocktake),
                         ("استلام بضاعة", self.receive), ("حذف", self.delete), ("تعديل", self.edit), ("إضافة منتج", self.add)):
            ttk.Button(bf, text=txt, command=cmd).pack(side="right", padx=3)
        self.refresh()

    def refresh(self):
        rows = self.db.products(self.q.get().strip())
        fill(self.t, [{"iid": str(r["id"]), "tags": ("low",) if r["stock"] <= r["min_stock"] else (),
                       "values": (r["barcode"] or "", r["name"], r["category"], fmtq(r["stock"]), fmtq(r["min_stock"]),
                                  fmt(r["cost"]), fmt(r["price"]))} for r in rows])
        val = sum(r["stock"] * r["cost"] for r in rows if r["stock"] > 0)
        self.info.config(text=f"{len(rows)} منتج  |  قيمة المخزون (بالتكلفة): {fmt(val)}  |  الأحمر = تحت الحد الأدنى")

    def sel(self):
        s = self.t.selection()
        if not s:
            messagebox.showinfo("اختيار", "اختر منتجاً من القائمة أولاً")
            return None
        return int(s[0])

    def _save(self, pid=None, values=None, new=False):
        fields = self.FIELDS + ([("opening", "الكمية الحالية في المحل")] if new else [])
        r = ask(self, "منتج جديد" if new else "تعديل منتج", fields, values)
        if r:
            try:
                self.db.save_product(r, pid)
            except ValueError as ex:
                messagebox.showerror("خطأ", str(ex))
                return self._save(pid, r, new)
            self.app.refresh_all()

    def add(self):
        self._save(new=True)

    def edit(self):
        pid = self.sel()
        if pid:
            self._save(pid, dict(self.db.product(pid)))

    def delete(self):
        pid = self.sel()
        if pid and messagebox.askyesno("حذف", "حذف هذا المنتج؟ (تبقى فواتيره القديمة محفوظة)"):
            self.db.delete_product(pid)
            self.app.refresh_all()

    def receive(self):
        pid = self.sel()
        if not pid:
            return
        p = self.db.product(pid)
        r = ask(self, "استلام بضاعة", [("qty", "الكمية المستلمة"), ("cost", "سعر الشراء للوحدة"), ("ref", "المورد / ملاحظة")],
                {"cost": fmt(p["cost"]).replace(" ", "")}, hint=p["name"])
        if r and num(r["qty"]) > 0:
            self.db.move_stock(pid, num(r["qty"]), "purchase", num(r["cost"]), r["ref"])
            self.app.refresh_all()

    def stocktake(self):
        pid = self.sel()
        if not pid:
            return
        p = self.db.product(pid)
        r = ask(self, "تسوية جرد", [("actual", "الكمية الفعلية في الرف")], {"actual": fmtq(p["stock"])},
                hint=f"{p['name']} — المسجّل: {fmtq(p['stock'])}")
        if r:
            self.db.set_stock(pid, num(r["actual"]))
            self.app.refresh_all()

    def damage(self):
        pid = self.sel()
        if not pid:
            return
        r = ask(self, "كسر / تلف", [("qty", "الكمية التالفة"), ("ref", "ملاحظة")], hint=self.db.product(pid)["name"])
        if r and num(r["qty"]) > 0:
            self.db.move_stock(pid, -num(r["qty"]), "damage", self.db.product(pid)["cost"], r["ref"])
            self.app.refresh_all()

    def history(self):
        pid = self.sel()
        if pid:
            rows = [(m["date"], MOVE_LABELS.get(m["type"], m["type"]), fmtq(m["qty"]), m["ref"])
                    for m in self.db.movements(pid)]
            show_table(self, "حركات: " + self.db.product(pid)["name"], ["التاريخ", "النوع", "الكمية", "مرجع"], rows)


# ---------------------------------------------------------------- الزبائن
class CustomersTab(ttk.Frame):
    FIELDS = [("name", "الاسم"), ("phone", "الهاتف"), ("address", "العنوان"), ("credit_limit", "سقف الدين (0 = بلا سقف)")]

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app, self.db = app, app.db
        top = ttk.Frame(self)
        top.pack(fill="x", padx=8, pady=6)
        ttk.Label(top, text="بحث:").pack(side="right")
        self.q = tk.StringVar()
        e = ttk.Entry(top, textvariable=self.q, justify="right", width=30)
        e.pack(side="right", padx=6)
        e.bind("<KeyRelease>", lambda ev: self.refresh())
        self.info = ttk.Label(top, foreground="#555")
        self.info.pack(side="left")
        self.t = make_tree(self, [("name", "الزبون", 220, "e"), ("phone", "الهاتف", 120, "center"),
                                  ("addr", "العنوان", 200, "e"), ("limit", "سقف الدين", 100, "center"),
                                  ("bal", "الدين الحالي", 110, "center")], height=18)
        self.t.frame.pack(fill="both", expand=True, padx=8)
        bf = ttk.Frame(self)
        bf.pack(fill="x", padx=8, pady=6)
        for txt, cmd in (("كشف حساب", self.stmt), ("تسديد دين", self.pay), ("حذف", self.delete),
                         ("تعديل", self.edit), ("إضافة زبون", self.add)):
            ttk.Button(bf, text=txt, command=cmd).pack(side="right", padx=3)
        self.refresh()

    def refresh(self):
        rows = self.db.customers(self.q.get().strip())
        fill(self.t, [{"iid": str(r["id"]), "tags": ("low",) if r["balance"] > 0.005 else (),
                       "values": (r["name"], r["phone"], r["address"], fmt(r["credit_limit"]), fmt(r["balance"]))} for r in rows])
        self.info.config(text=f"{len(rows)} زبون  |  مجموع الديون: {fmt(sum(max(r['balance'], 0) for r in rows))}")

    def sel(self):
        s = self.t.selection()
        if not s:
            messagebox.showinfo("اختيار", "اختر زبوناً أولاً")
            return None
        return int(s[0])

    def _save(self, cid=None, values=None):
        r = ask(self, "زبون", self.FIELDS, values)
        if r:
            try:
                self.db.save_customer(r, cid)
            except ValueError as ex:
                messagebox.showerror("خطأ", str(ex))
                return self._save(cid, r)
            self.app.refresh_all()

    def add(self):
        self._save()

    def edit(self):
        cid = self.sel()
        if cid:
            self._save(cid, dict(self.db.customer(cid)))

    def delete(self):
        cid = self.sel()
        if cid and messagebox.askyesno("حذف", "حذف هذا الزبون؟"):
            try:
                self.db.delete_customer(cid)
            except ValueError as ex:
                return messagebox.showerror("خطأ", str(ex))
            self.app.refresh_all()

    def pay(self):
        cid = self.sel()
        if not cid:
            return
        c = self.db.customer(cid)
        r = ask(self, "تسديد دين", [("amount", "المبلغ المسدَّد"), ("note", "ملاحظة")],
                {"amount": fmt(max(c["balance"], 0)).replace(" ", "")}, hint=f"{c['name']} — الدين: {fmt(c['balance'])}")
        if r:
            try:
                self.db.add_payment(cid, num(r["amount"]), r["note"])
            except ValueError as ex:
                return messagebox.showerror("خطأ", str(ex))
            self.app.refresh_all()

    def stmt(self):
        cid = self.sel()
        if cid:
            rows = [(d, w, fmt(db_), fmt(cr), fmt(b)) for d, w, db_, cr, b in self.db.statement(cid)]
            show_table(self, "كشف حساب: " + self.db.customer(cid)["name"],
                       ["التاريخ", "البيان", "عليه", "له (تسديد)", "الرصيد"], rows, 840)


# ---------------------------------------------------------------- سجل المبيعات
class SalesTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app, self.db = app, app.db
        top = ttk.Frame(self)
        top.pack(fill="x", padx=8, pady=6)
        self.d1, self.d2 = tk.StringVar(value=date.today().isoformat()), tk.StringVar(value=date.today().isoformat())
        ttk.Label(top, text="من:").pack(side="right")
        ttk.Entry(top, textvariable=self.d1, width=12, justify="center").pack(side="right", padx=4)
        ttk.Label(top, text="إلى:").pack(side="right")
        ttk.Entry(top, textvariable=self.d2, width=12, justify="center").pack(side="right", padx=4)
        ttk.Button(top, text="عرض", command=self.refresh).pack(side="right", padx=6)
        self.info = ttk.Label(top, foreground="#555")
        self.info.pack(side="left")
        self.t = make_tree(self, [("inv", "رقم الفاتورة", 120, "center"), ("date", "التاريخ", 140, "center"),
                                  ("cust", "الزبون", 180, "e"), ("total", "الصافي", 100, "center"),
                                  ("paid", "المدفوع", 100, "center"), ("rest", "الدين", 100, "center"),
                                  ("st", "الحالة", 80, "center")], height=18)
        self.t.frame.pack(fill="both", expand=True, padx=8)
        bf = ttk.Frame(self)
        bf.pack(fill="x", padx=8, pady=6)
        ttk.Button(bf, text="إلغاء الفاتورة", command=self.cancel).pack(side="right", padx=3)
        ttk.Button(bf, text="إيصال (80mm)", command=lambda: self.show("ticket")).pack(side="right", padx=3)
        ttk.Button(bf, text="فاتورة A4", command=lambda: self.show("a4")).pack(side="right", padx=3)
        self.refresh()

    def refresh(self):
        rows = self.db.sales(self.d1.get(), self.d2.get())
        fill(self.t, [{"iid": str(r["id"]), "tags": ("cancelled",) if r["cancelled"] else (),
                       "values": (r["invoice_no"], r["date"][:16], r["cname"], fmt(r["total"]), fmt(r["paid"]),
                                  fmt(r["total"] - r["paid"]), "ملغاة" if r["cancelled"] else "")} for r in rows])
        ok = [r for r in rows if not r["cancelled"]]
        self.info.config(text=f"{len(ok)} فاتورة  |  المبيعات: {fmt(sum(r['total'] for r in ok))}")

    def sel(self):
        s = self.t.selection()
        if not s:
            messagebox.showinfo("اختيار", "اختر فاتورة أولاً")
            return None
        return int(s[0])

    def show(self, mode):
        sid = self.sel()
        if sid:
            open_invoice(self.db, sid, mode)

    def cancel(self):
        sid = self.sel()
        if sid and messagebox.askyesno("إلغاء", "إلغاء الفاتورة وإرجاع البضاعة إلى المخزون؟\n(لا يمكن التراجع)"):
            try:
                self.db.cancel_sale(sid)
            except ValueError as ex:
                return messagebox.showerror("خطأ", str(ex))
            self.app.refresh_all()


# ---------------------------------------------------------------- المصاريف
class ExpensesTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app, self.db = app, app.db
        top = ttk.Frame(self)
        top.pack(fill="x", padx=8, pady=6)
        first = date.today().replace(day=1).isoformat()
        self.d1, self.d2 = tk.StringVar(value=first), tk.StringVar(value=date.today().isoformat())
        ttk.Label(top, text="من:").pack(side="right")
        ttk.Entry(top, textvariable=self.d1, width=12, justify="center").pack(side="right", padx=4)
        ttk.Label(top, text="إلى:").pack(side="right")
        ttk.Entry(top, textvariable=self.d2, width=12, justify="center").pack(side="right", padx=4)
        ttk.Button(top, text="عرض", command=self.refresh).pack(side="right", padx=6)
        self.info = ttk.Label(top, foreground="#555")
        self.info.pack(side="left")
        self.t = make_tree(self, [("date", "التاريخ", 110, "center"), ("cat", "النوع", 150, "center"),
                                  ("amt", "المبلغ", 110, "center"), ("note", "ملاحظة", 300, "e")], height=18)
        self.t.frame.pack(fill="both", expand=True, padx=8)
        bf = ttk.Frame(self)
        bf.pack(fill="x", padx=8, pady=6)
        ttk.Button(bf, text="حذف", command=self.delete).pack(side="right", padx=3)
        ttk.Button(bf, text="إضافة مصروف", command=self.add).pack(side="right", padx=3)
        self.refresh()

    def refresh(self):
        rows = self.db.expenses(self.d1.get(), self.d2.get())
        fill(self.t, [{"iid": str(r["id"]), "values": (r["date"], r["category"], fmt(r["amount"]), r["note"])} for r in rows])
        self.info.config(text=f"المجموع: {fmt(sum(r['amount'] for r in rows))}")

    def add(self, values=None):
        r = ask(self, "مصروف جديد", [("date", "التاريخ"), ("category", "النوع (إيجار، كهرباء، أجور، نقل…)"),
                                     ("amount", "المبلغ"), ("note", "ملاحظة")],
                values or {"date": date.today().isoformat()})
        if r:
            try:
                self.db.add_expense(r["date"], r["category"], num(r["amount"]), r["note"])
            except ValueError as ex:
                messagebox.showerror("خطأ", str(ex))
                return self.add(r)
            self.app.refresh_all()

    def delete(self):
        s = self.t.selection()
        if s and messagebox.askyesno("حذف", "حذف هذا المصروف؟"):
            self.db.x("DELETE FROM expenses WHERE id=?", (int(s[0]),))
            self.app.refresh_all()


# ---------------------------------------------------------------- التقارير
class ReportsTab(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app, self.db = app, app.db
        top = ttk.Frame(self)
        top.pack(fill="x", padx=8, pady=6)
        first = date.today().replace(day=1).isoformat()
        self.d1, self.d2 = tk.StringVar(value=first), tk.StringVar(value=date.today().isoformat())
        ttk.Label(top, text="التقرير:").pack(side="right")
        self.name = ttk.Combobox(top, values=DB.REPORT_NAMES, state="readonly", width=24, justify="right")
        self.name.current(0)
        self.name.pack(side="right", padx=4)
        self.name.bind("<<ComboboxSelected>>", lambda e: self.refresh())
        ttk.Label(top, text="من:").pack(side="right")
        ttk.Entry(top, textvariable=self.d1, width=12, justify="center").pack(side="right", padx=4)
        ttk.Label(top, text="إلى:").pack(side="right")
        ttk.Entry(top, textvariable=self.d2, width=12, justify="center").pack(side="right", padx=4)
        ttk.Button(top, text="عرض", command=self.refresh).pack(side="right", padx=4)
        ttk.Button(top, text="تصدير CSV (Excel)", command=self.export).pack(side="left")
        self.holder = ttk.Frame(self)
        self.holder.pack(fill="both", expand=True, padx=8, pady=4)
        self.cols, self.rows = [], []
        self.refresh()

    def refresh(self):
        try:
            self.cols, self.rows = self.db.report(self.name.get(), self.d1.get(), self.d2.get())
        except Exception as ex:
            return messagebox.showerror("خطأ", str(ex))
        for w in self.holder.winfo_children():
            w.destroy()
        t = make_tree(self.holder, [(f"c{i}", c, 170, "e" if i == 0 else "center") for i, c in enumerate(self.cols)], height=20)
        t.frame.pack(fill="both", expand=True)
        fill(t, self.rows)

    def export(self):
        path = filedialog.asksaveasfilename(defaultextension=".csv", initialfile=f"{self.name.get()}.csv",
                                            filetypes=[("CSV", "*.csv")])
        if path:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(self.cols)
                w.writerows(self.rows)
            messagebox.showinfo("تم", "تم التصدير، يمكن فتح الملف في Excel")


# ---------------------------------------------------------------- الإعدادات
class SettingsTab(ttk.Frame):
    FIELDS = [("shop_name", "اسم المحل"), ("phone", "الهاتف"), ("address", "العنوان"), ("nif", "NIF"),
              ("nis", "NIS"), ("rc", "السجل التجاري RC"), ("ai", "رقم المادة AI"), ("currency", "العملة"),
              ("footer", "عبارة أسفل الفاتورة")]

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app, self.db = app, app.db
        box = ttk.LabelFrame(self, text="معلومات المحل (تظهر على الفاتورة)")
        box.pack(padx=20, pady=15)
        st = self.db.settings()
        self.vars = {}
        for r, (k, lbl) in enumerate(self.FIELDS):
            ttk.Label(box, text=lbl).grid(row=r, column=1, sticky="e", padx=8, pady=4)
            v = tk.StringVar(value=st.get(k, ""))
            ttk.Entry(box, textvariable=v, width=44, justify="right").grid(row=r, column=0, padx=8)
            self.vars[k] = v
        ttk.Button(box, text="حفظ الإعدادات", command=self.save).grid(row=len(self.FIELDS), column=0, pady=10)
        bk = ttk.LabelFrame(self, text="النسخ الاحتياطي")
        bk.pack(padx=20, pady=10, fill="x")
        ttk.Label(bk, text="يُنشأ تلقائياً نسخ يومي داخل مجلد «sauvegardes» عند فتح البرنامج (آخر 30 نسخة).").pack(pady=4)
        ttk.Button(bk, text="نسخة احتياطية الآن إلى مجلد/فلاشة…", command=self.backup).pack(pady=6)

    def save(self):
        for k, v in self.vars.items():
            self.db.set_setting(k, v.get().strip())
        messagebox.showinfo("تم", "تم حفظ الإعدادات")

    def backup(self):
        folder = filedialog.askdirectory(title="اختر مجلد الحفظ (مثلاً الفلاشة)")
        if folder:
            messagebox.showinfo("تم", "تم إنشاء النسخة:\n" + self.db.backup(folder))


# ---------------------------------------------------------------- النافذة الرئيسية
class App:
    def __init__(self):
        self.db = DB()
        try:
            self.db.daily_backup()
        except OSError:
            pass
        self.root = tk.Tk()
        self.root.title("برنامج تسيير محل الأواني المنزلية")
        self.root.geometry("1100x700")
        st = ttk.Style()
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        # ألوان الواجهة فقط: لا تغيير في العمليات أو قاعدة البيانات
        self.root.configure(bg="#eaf2fb")
        st.configure(".", font=FONT, background="#eaf2fb", foreground="#243247")
        st.configure("TFrame", background="#eaf2fb")
        st.configure("TLabelframe", background="#eaf2fb", bordercolor="#b8cce3", relief="solid")
        st.configure("TLabelframe.Label", background="#eaf2fb", foreground="#155e91",
                     font=("Segoe UI", 11, "bold"))
        st.configure("TLabel", background="#eaf2fb", foreground="#243247")
        st.configure("TButton", padding=(10, 6), background="#d8eaff", foreground="#124b78",
                     bordercolor="#9fc5eb", font=("Segoe UI", 10, "bold"))
        st.map("TButton", background=[("active", "#b9dcff"), ("pressed", "#8fc5f5")],
               foreground=[("disabled", "#8995a3"), ("active", "#083b65")])
        st.configure("Accent.TButton", padding=(12, 7), background="#16a085", foreground="white",
                     font=("Segoe UI", 10, "bold"))
        st.map("Accent.TButton", background=[("active", "#12876f"), ("pressed", "#0d6b58")])
        st.configure("Treeview", rowheight=29, font=FONT, background="#ffffff",
                     fieldbackground="#ffffff", foreground="#263746", bordercolor="#c9d9e8")
        st.configure("Treeview.Heading", font=("Segoe UI", 11, "bold"),
                     background="#d7eaff", foreground="#164d78", padding=(6, 7))
        st.map("Treeview", background=[("selected", "#b8dcff")],
               foreground=[("selected", "#123b5d")])
        st.configure("TNotebook", background="#eaf2fb", borderwidth=0, tabmargins=(4, 5, 4, 0))
        st.configure("TNotebook.Tab", padding=(14, 8), font=("Segoe UI", 11, "bold"),
                     background="#dce9f7", foreground="#31516d")
        st.map("TNotebook.Tab", background=[("selected", "#168aad"), ("active", "#bfe7f2")],
               foreground=[("selected", "#ffffff"), ("active", "#123b5d")])
        st.configure("TEntry", padding=5, fieldbackground="#ffffff")
        st.configure("TCombobox", padding=5, fieldbackground="#ffffff")
        st.configure("TCheckbutton", background="#eaf2fb", foreground="#243247")
        st.map("TCheckbutton", background=[("active", "#dcecff")])
        self.nb = ttk.Notebook(self.root)
        self.nb.pack(fill="both", expand=True)
        self.tabs = []
        for title, cls in (("🛒 البيع", PosTab), ("📦 المنتجات والمخزون", ProductsTab), ("👥 الزبائن", CustomersTab),
                           ("🧾 الفواتير", SalesTab), ("💸 المصاريف", ExpensesTab), ("📊 التقارير", ReportsTab),
                           ("⚙ الإعدادات", SettingsTab)):
            tab = cls(self.nb, self)
            self.nb.add(tab, text=title)
            self.tabs.append(tab)
        self.root.bind("<F1>", lambda e: self.nb.select(0))

    def refresh_all(self, skip=None):
        for t in self.tabs:
            if t is not skip and hasattr(t, "refresh"):
                t.refresh()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    App().run()