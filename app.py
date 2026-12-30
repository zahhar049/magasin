import sys
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
    QFormLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMainWindow,
    QMessageBox, QPushButton, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

import printing
from database import Database
from magasin import fmt, fmtq, num

QSS = """
QWidget { background:#f4f7fb; color:#1f2d3d; font-size:11pt; }
QLabel#kpi { background:#1f6feb; color:white; padding:10px; border-radius:8px; font-weight:bold; }
QPushButton { background:#ffffff; border:1px solid #c8d3e0; border-radius:6px; padding:7px 14px; }
QPushButton:hover { background:#e8f0fe; }
QPushButton#primary { background:#16a085; color:white; border:none; font-weight:bold; padding:12px; }
QLineEdit, QDoubleSpinBox, QComboBox { background:white; border:1px solid #c8d3e0; border-radius:6px; padding:6px; }
QTableWidget { background:white; alternate-background-color:#f1f6fc; gridline-color:#e3e9f1;
               border:1px solid #c8d3e0; border-radius:6px; }
QHeaderView::section { background:#dce9f7; padding:6px; border:none; font-weight:bold; }
QTabBar::tab { padding:10px 18px; background:#dce9f7; border-top-left-radius:6px;
               border-top-right-radius:6px; margin-left:2px; }
QTabBar::tab:selected { background:#1f6feb; color:white; }
"""


# ---------------------------------------------------------------- أدوات مساعدة للجداول والنماذج
def table(headers):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    t.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    t.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
    t.setAlternatingRowColors(True)
    t.verticalHeader().setVisible(False)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    return t


def fill(t, items):
    """items = [(المفتاح, (قيمة1, قيمة2, ...))] — المفتاح يُحفظ في العمود الأول."""
    t.setRowCount(len(items))
    for i, (key, vals) in enumerate(items):
        for j, v in enumerate(vals):
            it = QTableWidgetItem(str(v))
            it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if j == 0:
                it.setData(Qt.ItemDataRole.UserRole, key)
            t.setItem(i, j, it)


def current_key(t):
    r = t.currentRow()
    return t.item(r, 0).data(Qt.ItemDataRole.UserRole) if r >= 0 else None


def money(maxv=1e12):
    s = QDoubleSpinBox()
    s.setRange(0, maxv)
    s.setDecimals(2)
    s.setSuffix(" دج")
    return s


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
            e = QLineEdit("" if v is None else str(v))
            lay.addRow(label + ":", e)
            self.w[key] = e
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)

    def result_values(self):
        return {k: e.text() for k, e in self.w.items()}


def ask_form(parent, title, fields, values=None):
    d = Form(parent, title, fields, values)
    return d.result_values() if d.exec() == QDialog.DialogCode.Accepted else None


# ---------------------------------------------------------------- تسجيل الدخول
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
        lay.addRow(QLabel("أول تشغيل: admin / admin (غيّرها من الإعدادات)"))

    def try_login(self):
        u = self.db.authenticate(self.u.text().strip(), self.p.text())
        if u:
            self.user = u
            self.accept()
        else:
            QMessageBox.warning(self, "خطأ", "اسم المستخدم أو كلمة السر غير صحيحة")


# ---------------------------------------------------------------- تبويب البيع
class PosTab(QWidget):
    KINDS = [("وصل 80 مم", "receipt", "80"), ("وصل 58 مم", "receipt", "58"),
             ("فاتورة حقيقية A4", "real", "a4"), ("فاتورة افتراضية A4", "proforma", "a4"),
             ("فاتورة شكلية A4", "simple", "a4")]

    def __init__(self, win):
        super().__init__()
        self.win, self.db = win, win.db
        self.cart, self.paid_auto = [], True

        left = QVBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("🔍 امسح الباركود أو اكتب اسم المنتج ثم Enter")
        self.search.setMinimumHeight(42)
        self.results = table(["المنتج", "السعر", "المخزون"])
        self.search.textChanged.connect(self.search_changed)
        self.search.returnPressed.connect(self.enter)
        self.results.itemDoubleClicked.connect(lambda *_: self.add_selected())
        left.addWidget(self.search)
        left.addWidget(self.results)

        right = QVBoxLayout()
        self.cart_t = table(["المنتج", "الكمية", "السعر", "المجموع"])
        self.cust = QComboBox()
        self.disc, self.paid = money(), money()
        self.paid.lineEdit().textEdited.connect(lambda *_: setattr(self, "paid_auto", False))
        self.disc.valueChanged.connect(self.recalc)
        self.paid.valueChanged.connect(self.recalc)
        self.kind = QComboBox()
        self.kind.addItems([k[0] for k in self.KINDS])
        self.total_lbl = QLabel()
        self.total_lbl.setStyleSheet("font-size:18pt;font-weight:bold;color:#1f6feb")
        self.rest_lbl = QLabel()
        self.rest_lbl.setStyleSheet("color:#c0392b;font-weight:bold")

        btns = QHBoxLayout()
        for txt, fn in (("＋", lambda: self.bump(1)), ("−", lambda: self.bump(-1)),
                        ("حذف", self.remove), ("تعديل السعر", self.edit_price)):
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
        self.reload_customers()
        self.search_changed("")

    def reload_customers(self):
        self.cust.clear()
        self.cust.addItem("زبون عابر", None)
        for c in self.db.customers():
            self.cust.addItem(c["name"], c["id"])

    # ---- البحث والإضافة
    def search_changed(self, text):
        rows = self.db.search_products(text.strip()) if text.strip() else []
        fill(self.results, [(r["id"], (r["name"], fmt(r["price"]), fmtq(r["stock"]))) for r in rows])

    def enter(self):
        t = self.search.text().strip()
        if not t:
            return
        hit = self.db.q("SELECT id FROM products WHERE active=1 AND barcode=?", (t,))
        if hit:
            self.add(hit[0]["id"])
        elif self.results.rowCount():
            self.add(self.results.item(0, 0).data(Qt.ItemDataRole.UserRole))
        self.search.clear()

    def add_selected(self):
        k = current_key(self.results)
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

    def selected_idx(self):
        r = self.cart_t.currentRow()
        return r if r >= 0 else None

    def bump(self, d):
        i = self.selected_idx()
        if i is None:
            return
        self.cart[i]["qty"] += d
        if self.cart[i]["qty"] <= 0:
            del self.cart[i]
        self.redraw()

    def remove(self):
        i = self.selected_idx()
        if i is not None:
            del self.cart[i]
            self.redraw()

    def edit_price(self):
        i = self.selected_idx()
        if i is None:
            return
        v, ok = QInputDialog.getDouble(self, "السعر", self.cart[i]["name"],
                                       self.cart[i]["price"], 0, 1e12, 2)
        if ok:
            self.cart[i]["price"] = v
            self.redraw()

    def redraw(self):
        fill(self.cart_t, [(i, (it["name"], fmtq(it["qty"]), fmt(it["price"]),
                                fmt(it["qty"] * it["price"]))) for i, it in enumerate(self.cart)])
        self.recalc()

    # ---- الحساب
    def totals(self):
        sub = sum(i["qty"] * i["price"] for i in self.cart)
        disc = min(max(self.disc.value(), 0), sub)
        return sub, disc, sub - disc

    def recalc(self, *_):
        _, _, total = self.totals()
        if self.paid_auto:
            self.paid.blockSignals(True)
            self.paid.setValue(total)
            self.paid.blockSignals(False)
        self.total_lbl.setText(f"الصافي: {fmt(total)} دج")
        diff = total - self.paid.value()
        self.rest_lbl.setText(f"دين: {fmt(diff)} دج" if diff > 0.005 else "")

    # ---- تأكيد البيع والطباعة
    def confirm(self):
        if not self.cart:
            return QMessageBox.warning(self, "تنبيه", "الفاتورة فارغة")
        _, disc, total = self.totals()
        paid = min(self.paid.value(), total)
        cid = self.cust.currentData()
        if total - paid > 0.005 and cid is None:
            return QMessageBox.warning(self, "دين", "البيع بالدين يتطلب اختيار زبون مسجّل")
        try:
            sid = self.db.create_sale(self.cart, cid, disc, paid)
        except ValueError as ex:
            return QMessageBox.critical(self, "خطأ", str(ex))

        self.cart, self.paid_auto = [], True
        self.disc.setValue(0)
        self.paid.setValue(0)
        self.redraw()
        self.win.refresh()

        _, kind, size = self.KINDS[self.kind.currentIndex()]
        html_ = printing.invoice_html(self.db, sid, kind, size)
        if QMessageBox.question(self, "طباعة", "طباعة الوصل الآن؟") == QMessageBox.StandardButton.Yes:
            printing.print_dialog(html_, size, self)


# ---------------------------------------------------------------- المخزون والملصقات
class ProductsTab(QWidget):
    FIELDS = [("barcode", "الباركود"), ("name", "الاسم"), ("category", "الفئة"),
              ("cost", "سعر الشراء"), ("price", "سعر البيع"), ("min_stock", "الحد الأدنى")]

    def __init__(self, win):
        super().__init__()
        self.win, self.db = win, win.db
        lay = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("بحث بالاسم أو الفئة أو الباركود (يمكن كتابة عدة كلمات)")
        self.search.textChanged.connect(self.refresh)
        self.t = table(["الباركود", "المنتج", "الفئة", "المخزون", "سعر الشراء", "سعر البيع"])
        lay.addWidget(self.search)
        lay.addWidget(self.t)
        bar = QHBoxLayout()
        for txt, fn in (("➕ إضافة", self.add), ("✏ تعديل", self.edit),
                        ("📥 استلام بضاعة", self.receive), ("🏷 طباعة الملصقات", self.labels)):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            bar.addWidget(b)
        lay.addLayout(bar)
        self.refresh()

    def refresh(self, *_):
        rows = self.db.search_products(self.search.text().strip())
        fill(self.t, [(r["id"], (r["barcode"] or "", r["name"], r["category"], fmtq(r["stock"]),
                                 fmt(r["cost"]), fmt(r["price"]))) for r in rows])

    def _save(self, v, pid=None):
        try:
            self.db.save_product(v, pid)
        except ValueError as ex:
            return QMessageBox.warning(self, "خطأ", str(ex))
        self.win.refresh()

    def add(self):
        v = ask_form(self, "منتج جديد", self.FIELDS + [("opening", "الكمية الحالية")], {"opening": "0"})
        if v:
            self._save(v)

    def edit(self):
        pid = current_key(self.t)
        if pid is None:
            return
        p = self.db.product(pid)
        vals = {k: ("" if p[k] is None else p[k]) for k, _ in self.FIELDS}
        v = ask_form(self, "تعديل منتج", self.FIELDS, vals)
        if v:
            self._save(v, pid)

    def receive(self):
        pid = current_key(self.t)
        if pid is None:
            return QMessageBox.information(self, "تنبيه", "اختر منتجاً أولاً")
        p = self.db.product(pid)
        sups = self.db.suppliers()
        if not sups:
            name, ok = QInputDialog.getText(self, "مورد جديد", "اسم المورد:")
            if not ok or not name.strip():
                return
            self.db.save_supplier(name)
            sups = self.db.suppliers()
        names = [s["name"] for s in sups]
        name, ok = QInputDialog.getItem(self, "المورد", "اختر المورد:", names, 0, False)
        if not ok:
            return
        sup = sups[names.index(name)]
        v = ask_form(self, f"استلام: {p['name']}",
                     [("qty", "الكمية المستلمة"), ("cost", "سعر الشراء للوحدة")], {"cost": p["cost"]})
        if not v or num(v["qty"]) <= 0:
            return
        qty, cost = num(v["qty"]), num(v["cost"])
        paid, ok = QInputDialog.getDouble(self, "الدفع", f"المبلغ المدفوع للمورد (الإجمالي {fmt(qty * cost)}):",
                                          qty * cost, 0, 1e12, 2)
        if not ok:
            return
        try:
            self.db.receive_purchase(sup["id"], [(pid, qty, cost)], paid, ref=sup["name"])
        except ValueError as ex:
            return QMessageBox.warning(self, "خطأ", str(ex))
        self.win.refresh()

    def labels(self):
        pid = current_key(self.t)
        prods = [self.db.product(pid)] if pid is not None else self.db.search_products(self.search.text().strip())
        if not prods:
            return QMessageBox.information(self, "تنبيه", "لا توجد منتجات")
        choice, ok = QInputDialog.getItem(self, "مقاس الملصق", "اختر المقاس:",
                                          list(printing.LABEL_SIZES), 0, False)
        if not ok:
            return
        copies, ok = QInputDialog.getInt(self, "عدد النسخ", "عدد النسخ لكل منتج:", 1, 1, 500)
        if not ok:
            return
        cols, w, h = printing.LABEL_SIZES[choice]
        html_ = printing.labels_html(self.db.settings(), prods, copies, cols, w, h)
        printing.open_pdf(html_, "a4", f"labels_{datetime.now():%Y%m%d_%H%M%S}", margin=5)


# ---------------------------------------------------------------- النافذة الرئيسية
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
        self.tabs = QTabWidget()
        self.pos = PosTab(self)
        self.prod = ProductsTab(self)
        self.tabs.addTab(self.pos, "🛒 البيع")
        self.tabs.addTab(self.prod, "📦 المخزون والملصقات")
        lay.addWidget(self.kpi)
        lay.addWidget(self.tabs)

        tb = self.addToolBar("أدوات")
        act = QAction("💾 نسخة احتياطية", self)
        act.triggered.connect(self.backup)
        tb.addAction(act)
        self.refresh()

    def refresh(self):
        k = self.db.kpis()
        self.kpi.setText(
            f"مبيعات اليوم: {fmt(k['sales'])}   |   ربح اليوم: {fmt(k['profit'])}   |   "
            f"ديون الزبائن: {fmt(k['cust_debt'])}   |   ديون الموردين: {fmt(k['sup_debt'])}   |   "
            f"قيمة المخزون: {fmt(k['stock'])}")
        self.pos.reload_customers()
        self.pos.search_changed(self.pos.search.text())
        self.prod.refresh()

    def backup(self):
        folder = QFileDialog.getExistingDirectory(self, "اختر مجلد الحفظ (مثلاً الفلاشة)")
        if folder:
            QMessageBox.information(self, "تم", "تم إنشاء النسخة:\n" + self.db.backup(folder))


def main():
    app = QApplication(sys.argv)
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    app.setStyleSheet(QSS)
