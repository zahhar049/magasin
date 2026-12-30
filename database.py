"""طبقة البيانات الجديدة: تمدّد magasin.DB بالمستخدمين والموردين والأرباح والترحيل."""
import hashlib
import hmac
import os
from datetime import date

from magasin import DB, DB_PATH, now

EXTRA_SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, full_name TEXT DEFAULT '',
    pw TEXT NOT NULL, role TEXT DEFAULT 'cashier', active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS audit_log(
    id INTEGER PRIMARY KEY, date TEXT, user TEXT, action TEXT, details TEXT);
CREATE TABLE IF NOT EXISTS suppliers(
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT DEFAULT '',
    address TEXT DEFAULT '', active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS purchases(
    id INTEGER PRIMARY KEY, supplier_id INTEGER REFERENCES suppliers(id),
    date TEXT NOT NULL, total REAL, paid REAL, ref TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS supplier_payments(
    id INTEGER PRIMARY KEY, supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
    amount REAL NOT NULL, date TEXT NOT NULL, note TEXT DEFAULT '');
DROP VIEW IF EXISTS v_suppliers;
CREATE VIEW v_suppliers AS
    SELECT s.*,
      COALESCE((SELECT SUM(total-paid) FROM purchases p WHERE p.supplier_id=s.id),0)
      - COALESCE((SELECT SUM(amount) FROM supplier_payments y WHERE y.supplier_id=s.id),0) AS balance
    FROM suppliers s;
"""


def hash_pw(pw, salt=None):
    salt = salt or os.urandom(16).hex()
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200_000).hex()
    return f"{salt}${h}"


def check_pw(pw, stored):
    salt = stored.split("$", 1)[0]
    return hmac.compare_digest(hash_pw(pw, salt), stored)


class Database(DB):
    def __init__(self, path=DB_PATH):
        self.user = None  # المستخدم الحالي بعد تسجيل الدخول
        super().__init__(path)
        self._migrate()

    def _migrate(self):
        self.con.executescript(EXTRA_SCHEMA)
        cols = [r[1] for r in self.con.execute("PRAGMA table_info(sales)")]
        if "user_id" not in cols:
            self.con.execute("ALTER TABLE sales ADD COLUMN user_id INTEGER")
        if not self.q("SELECT 1 FROM users LIMIT 1"):  # أول تشغيل: admin / admin
            self.x("INSERT INTO users(username,full_name,pw,role) VALUES(?,?,?,?)",
                   ("admin", "المدير", hash_pw("admin"), "admin"))
        self.con.commit()

    # ---- المستخدمون
    def authenticate(self, username, pw):
        r = self.q("SELECT * FROM users WHERE username=? AND active=1", (username,))
        return r[0] if r and check_pw(pw, r[0]["pw"]) else None

    def create_user(self, username, full_name, pw, role="cashier"):
        if len(pw) < 4:
            raise ValueError("كلمة السر قصيرة (4 أحرف على الأقل)")
        try:
            return self.x("INSERT INTO users(username,full_name,pw,role) VALUES(?,?,?,?)",
                          (username, full_name, hash_pw(pw), role))
        except Exception:
            raise ValueError("اسم المستخدم مستعمل")

    def log(self, action, details=""):
        self.x("INSERT INTO audit_log(date,user,action,details) VALUES(?,?,?,?)",
               (now(), self.user["username"] if self.user else "", action, details))

    # ---- بحث أذكى: كل كلمة تُطابق الاسم أو الفئة أو الباركود
    def search_products(self, text, limit=200):
        sql, a = "SELECT * FROM v_products WHERE active=1", []
        for w in text.split():
            sql += " AND (name LIKE ? OR barcode LIKE ? OR category LIKE ?)"
            a += [f"%{w}%"] * 3
        return self.q(sql + " ORDER BY name LIMIT ?", a + [limit])

    # ---- البيع مع تسجيل المستخدم
    def create_sale(self, items, customer_id, discount, paid, note="", allow_negative=False):
        sid = super().create_sale(items, customer_id, discount, paid, note, allow_negative)
        self.x("UPDATE sales SET user_id=? WHERE id=?", (self.user["id"] if self.user else None, sid))
        self.log("بيع", f"فاتورة #{sid}")
        return sid

    def cancel_sale(self, sid):
        super().cancel_sale(sid)
        self.log("إلغاء فاتورة", f"#{sid}")

    # ---- الموردون والمشتريات
    def suppliers(self, text=""):
        return self.q("SELECT * FROM v_suppliers WHERE active=1 AND name LIKE ? ORDER BY name", (f"%{text}%",))

    def save_supplier(self, name, phone="", address=""):
        if not name.strip():
            raise ValueError("اسم المورد مطلوب")
        return self.x("INSERT INTO suppliers(name,phone,address) VALUES(?,?,?)",
                      (name.strip(), phone, address))

    def receive_purchase(self, supplier_id, lines, paid, ref=""):
        """lines = [(product_id, qty, unit_cost)] — يسجل الشراء ويزيد المخزون ويحدّث التكلفة."""
        total = sum(q * c for _, q, c in lines)
        if not lines or total <= 0:
            raise ValueError("لا توجد بضاعة")
        paid = min(max(paid, 0), total)
        pur = self.x("INSERT INTO purchases(supplier_id,date,total,paid,ref) VALUES(?,?,?,?,?)",
                     (supplier_id, now(), total, paid, ref))
        for pid, qty, cost in lines:
            self.move_stock(pid, qty, "purchase", cost, ref or f"شراء #{pur}")
        self.log("شراء", f"#{pur} مجموع={total}")
        return pur

    def pay_supplier(self, supplier_id, amount, note=""):
        if amount <= 0:
            raise ValueError("المبلغ يجب أن يكون أكبر من صفر")
        self.x("INSERT INTO supplier_payments(supplier_id,amount,date,note) VALUES(?,?,?,?)",
               (supplier_id, amount, now(), note))
        self.log("تسديد مورد", f"{supplier_id}: {amount}")

    # ---- الأرباح حسب اليوم (لأي فترة)
    def profit_by_day(self, d1, d2):
        """يرجع [(اليوم, المبيعات, الربح الإجمالي, المصاريف, الصافي)] من الأحدث."""
        sales = {r[0]: r[1] for r in self.q(
            "SELECT date(date), SUM(total) FROM sales WHERE cancelled=0 AND date(date) BETWEEN ? AND ? GROUP BY 1",
            (d1, d2))}
        gross = {r[0]: r[1] for r in self.q(
            """SELECT date(s.date), SUM(si.qty*(si.price-si.cost)) FROM sale_items si
               JOIN sales s ON s.id=si.sale_id WHERE s.cancelled=0 AND date(s.date) BETWEEN ? AND ? GROUP BY 1""",
            (d1, d2))}
        exp = {r[0]: r[1] for r in self.q(
            "SELECT date, SUM(amount) FROM expenses WHERE date BETWEEN ? AND ? GROUP BY 1", (d1, d2))}
        days = sorted(set(sales) | set(exp), reverse=True)
        out = []
        for d in days:
            g, x = gross.get(d, 0), exp.get(d, 0)
            out.append((d, sales.get(d, 0), g, x, g - x))
        return out

    # ---- أرقام لوحة المعلومات
    def kpis(self):
        t = date.today().isoformat()
        sales = self.q("SELECT COALESCE(SUM(total),0) FROM sales WHERE cancelled=0 AND date(date)=?", (t,))[0][0]
        day = self.profit_by_day(t, t)
        profit = day[0][2] if day else 0
        cust = sum(c["balance"] for c in self.customers() if c["balance"] > 0)
        sup = sum(s["balance"] for s in self.suppliers() if s["balance"] > 0)
        stock = self.q("SELECT COALESCE(SUM(stock*cost),0) FROM v_products WHERE active=1 AND stock>0")[0][0]
        return dict(sales=sales, profit=profit, cust_debt=cust, sup_debt=sup, stock=stock)