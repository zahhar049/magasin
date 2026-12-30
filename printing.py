"""القوالب (HTML) والطباعة وحفظ PDF: الوصول، الفواتير الثلاث، ملصقات الباركود، التقارير."""
import html as H
import os
from datetime import datetime

from code128 import barcode_html
from magasin import INVOICE_DIR, fmt, fmtq

PX_PER_MM = 3.78
LABEL_SIZES = {  # الاسم: (عدد الأعمدة، العرض mm، الارتفاع mm)
    "38×21 mm (5 في الصف)": (5, 38, 21),
    "48×30 mm (4 في الصف)": (4, 48, 30),
    "66×37 mm (3 في الصف)": (3, 66, 37),
}


# ---------------------------------------------------------------- القوالب
def invoice_html(db, sid, kind="real", size="a4"):
    """kind: real = حقيقية (رسمية)، proforma = افتراضية، simple = شكلية.
    size: "a4" أو "58" أو "80" (وصل بيع حراري، ويتجاهل النوع)."""
    st = db.settings()
    s, items = db.sale_full(sid)
    e = H.escape
    ticket = size != "a4"
    cur = e(st.get("currency", ""))
    fs = {"58": "8pt", "80": "9pt"}.get(size, "11pt")
    title = "وصل بيع" if ticket else {
        "real": "فاتورة", "proforma": "فاتورة افتراضية (Proforma)", "simple": "فاتورة شكلية"}[kind]
    legal = " | ".join(f"{lbl}: {e(st[k])}" for k, lbl in
                       (("nif", "NIF"), ("nis", "NIS"), ("rc", "RC"), ("ai", "AI")) if st.get(k))
    rows = "".join(
        f"<tr><td>{i}</td><td align=right>{e(it['name'])}</td><td>{fmtq(it['qty'])}</td>"
        f"<td>{fmt(it['price'])}</td><td>{fmt(it['qty'] * it['price'])}</td></tr>"
        for i, it in enumerate(items, 1))
    rest = s["total"] - s["paid"]
    disc_row = (f"<tr><td colspan=4 align=center>الخصم</td><td>{fmt(s['discount'])}</td></tr>"
                if s["discount"] else "")
    rest_row = (f"<tr><td colspan=4 align=center>الباقي (دين)</td><td>{fmt(rest)}</td></tr>"
                if rest > 0.005 else "")
    cust = e(s["cname"]) + (f" — {e(s['cphone'])}" if s["cphone"] else "")
    cancelled = "<h3 align=center><font color='red'>ملغاة</font></h3>" if s["cancelled"] else ""
    note = ("<p align=center><i>وثيقة مبدئية وليست فاتورة نهائية</i></p>"
            if not ticket and kind == "proforma" else "")
    sign = ("<p align=left>الختم والإمضاء: ____________</p>"
            if not ticket and kind == "real" else "")
    phone = ("هاتف: " + e(st["phone"])) if st["phone"] else ""
    return f"""<html><head><meta charset="utf-8"></head>
<body style="font-family:Arial;font-size:{fs}">
<h2 align=center>{e(st['shop_name'])}</h2>
<p align=center>{e(st['address'])} {phone}<br><small>{legal}</small></p><hr>
<h3 align=center>{title} — {e(s['invoice_no'])}</h3>{cancelled}
<p>التاريخ: {e(s['date'][:16])}<br>الزبون: {cust}</p>
<table width="100%" cellspacing="0" cellpadding="3" border="1">
<tr bgcolor="#dddddd"><th>#</th><th>البيان</th><th>الكمية</th><th>السعر</th><th>المبلغ</th></tr>
{rows}
<tr><td colspan=4 align=center><b>المجموع</b></td><td>{fmt(s['subtotal'])}</td></tr>
{disc_row}
<tr><td colspan=4 align=center><b>الصافي ({cur})</b></td><td><b>{fmt(s['total'])}</b></td></tr>
<tr><td colspan=4 align=center>المدفوع</td><td>{fmt(s['paid'])}</td></tr>
{rest_row}
</table>{note}{sign}
<p align=center>{e(st['footer'])}</p></body></html>"""


def labels_html(st, products, copies, cols, w, h):
    """ملصقات: اسم المنتج + باركود Code128 + الثمن، بعدد نسخ لكل منتج."""
    items = [p for p in products for _ in range(copies)]
    cur = H.escape(st.get("currency", ""))
    bh = int(h * 1.2)
    rows = []
    for i in range(0, len(items), cols):
        tds = []
        for p in items[i:i + cols]:
            code = p["barcode"] or f"{p['id']:08d}"
            tds.append(
                f'<td width="{int(w * PX_PER_MM)}" align=center valign=middle style="border:1px dashed #999">'
                f'<div style="font-size:7pt"><b>{H.escape(p["name"][:32])}</b></div>'
                + barcode_html(code, 1, bh)
                + f'<div style="font-size:6pt">{H.escape(code)}</div>'
                f'<div style="font-size:10pt"><b>{fmtq(p["price"])} {cur}</b></div></td>')
        tds += ["<td></td>"] * (cols - len(tds))
        rows.append("<tr>" + "".join(tds) + "</tr>")
    return f'<html><head><meta charset="utf-8"></head><body><table width="100%" cellspacing="0" cellpadding="2">{"".join(rows)}</table></body></html>'


def report_html(st, title, period, cols, rows):
    """تقرير عام قابل للتصدير PDF (أرباح، ديون، مخزون...)."""
    e = H.escape
    th = "".join(f"<th>{e(str(c))}</th>" for c in cols)
    trs = "".join("<tr>" + "".join(f"<td>{e(str(v))}</td>" for v in r) + "</tr>" for r in rows)
    return f"""<html><head><meta charset="utf-8"></head><body style="font-family:Arial;font-size:10pt">
<h2 align=center>{e(st['shop_name'])}</h2><h3 align=center>{e(title)}</h3>
<p align=center>{e(period)}</p>
<table width="100%" cellspacing="0" cellpadding="4" border="1"><tr bgcolor="#dfe9f5">{th}</tr>{trs}</table>
<p align=center>طُبع في {datetime.now():%Y-%m-%d %H:%M}</p></body></html>"""


# ---------------------------------------------------------------- الطباعة و PDF
def _printer(page, pdf_path=None, margin=5):
    from PySide6.QtCore import QMarginsF, QSizeF
    from PySide6.QtGui import QPageLayout, QPageSize
    from PySide6.QtPrintSupport import QPrinter
    pr = QPrinter(QPrinter.PrinterMode.HighResolution)
    if pdf_path:
        pr.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        pr.setOutputFileName(pdf_path)
    if page == "a4":
        pr.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    else:  # ورق حراري بعرض الوصل
        pr.setPageSize(QPageSize(QSizeF(float(page), 300.0), QPageSize.Unit.Millimeter))
    pr.setPageMargins(QMarginsF(margin, margin, margin, margin), QPageLayout.Unit.Millimeter)
    return pr


def _render(html_text, pr):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QTextDocument, QTextOption
    doc = QTextDocument()
    opt = QTextOption(Qt.AlignmentFlag.AlignRight)
    opt.setTextDirection(Qt.LayoutDirection.RightToLeft)
    doc.setDefaultTextOption(opt)
    doc.setHtml(html_text)
    doc.print_(pr)


def save_pdf(html_text, path, page="a4", margin=None):
    margin = margin if margin is not None else (10 if page == "a4" else 3)
    _render(html_text, _printer(page, path, margin))
    return path


def open_pdf(html_text, page, name, margin=None):
    """يحفظ PDF داخل مجلد الفواتير ويفتحه مباشرة."""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    os.makedirs(INVOICE_DIR, exist_ok=True)
    path = save_pdf(html_text, os.path.join(INVOICE_DIR, name + ".pdf"), page, margin)
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))
    return path


def print_dialog(html_text, page="a4", parent=None, margin=None):
    """طباعة مباشرة عبر نافذة الطابعة."""
    from PySide6.QtPrintSupport import QPrintDialog
    from PySide6.QtWidgets import QDialog
    margin = margin if margin is not None else (10 if page == "a4" else 3)
    pr = _printer(page, None, margin)
    if QPrintDialog(pr, parent).exec() == QDialog.DialogCode.Accepted:
        _render(html_text, pr)