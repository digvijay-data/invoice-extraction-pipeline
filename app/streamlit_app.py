"""InvoiceFlow review desk: run the pipeline on an inbox, review exceptions, export.

    streamlit run app/streamlit_app.py
"""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import pandas as pd
import plotly.express as px
import pypdfium2 as pdfium
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from invoiceflow import ingest  # noqa: E402
from invoiceflow.export.erp import to_bills_csv, to_json  # noqa: E402
from invoiceflow.export.excel import to_excel  # noqa: E402
from invoiceflow.export.tally import LedgerMap, to_tally_xml, voucher_lines  # noqa: E402
from invoiceflow.extract import llm  # noqa: E402
from invoiceflow.pipeline import Settings, run_items  # noqa: E402
from invoiceflow.schema import DocType, Invoice  # noqa: E402
from invoiceflow.validate import validate_invoice  # noqa: E402

SAMPLES = ROOT / "data" / "samples"
DEMO_GSTIN = "09AAKCR2093E1Z8"
DEMO_TODAY = date(2026, 12, 1)
STATUS_ICON = {"auto_approved": "Auto-approved", "needs_review": "Needs review", "rejected": "Rejected",
               "approved_by_reviewer": "Approved by reviewer", "rejected_by_reviewer": "Rejected by reviewer"}
COLORS = {"auto_approved": "#2E7D4F", "needs_review": "#C98A0B", "rejected": "#B23A33",
          "approved_by_reviewer": "#3F6FB5", "rejected_by_reviewer": "#7A2E2A"}

st.set_page_config(page_title="InvoiceFlow - document extraction", layout="wide")
st.markdown("""
<style>
.block-container {padding-top: 3rem;}
.kpi {border:1px solid #e3e6ea;border-radius:10px;padding:14px 16px;background:#fafbfc}
.kpi .v {font-size:1.7rem;font-weight:700;color:#1F3A5F}
.kpi .l {font-size:.82rem;color:#5b6470}
.pill {display:inline-block;padding:2px 10px;border-radius:12px;color:white;font-size:.8rem}
.issue-error {border-left:4px solid #B23A33;padding:6px 10px;margin:4px 0;background:#fbefee}
.issue-warning {border-left:4px solid #C98A0B;padding:6px 10px;margin:4px 0;background:#fdf6e6}
</style>""", unsafe_allow_html=True)


def kpi(col, value, label):
    col.markdown(f'<div class="kpi"><div class="v">{value}</div><div class="l">{label}</div></div>',
                 unsafe_allow_html=True)


def pill(status: str) -> str:
    return f'<span class="pill" style="background:{COLORS.get(status, "#555")}">{STATUS_ICON.get(status, status)}</span>'


@st.cache_data(show_spinner=False)
def load_inbox(files: tuple[tuple[str, bytes], ...]):
    import time

    t0 = time.time()
    items = []
    for name, data in files:
        items.extend(ingest.load_bytes(name, data))
    previews = {}
    for it in items:
        if it.images:
            previews[it.name] = it.images[0].copy()
        elif it.media_type == "application/pdf":
            pdf = pdfium.PdfDocument(it.raw)
            previews[it.name] = pdf[0].render(scale=1.6).to_pil()
            pdf.close()
    return items, previews, time.time() - t0


def run(files, use_llm: bool):
    items, previews, ingest_s = load_inbox(files)
    result = run_items(items, Settings(use_llm=use_llm, own_gstins=[DEMO_GSTIN], today=DEMO_TODAY))
    result.seconds = round(result.seconds + ingest_s, 1)
    return result, previews


# ---------------------------------------------------------------- sidebar
st.sidebar.title("InvoiceFlow")
st.sidebar.caption("Invoices, POs and vendor KYC: PDF, scans, photos and email to validated ERP data")
source = st.sidebar.radio("Inbox", ["Sample inbox (19 documents)", "Upload files"])
llm_ok = llm.available()
use_llm = st.sidebar.toggle("Vision LLM for exceptions", value=llm_ok, disabled=not llm_ok,
                            help="Claude reads the page image when the rules cannot clear a document. "
                                 "Set ANTHROPIC_API_KEY to enable.")
if not llm_ok:
    st.sidebar.info("Running offline: Tesseract OCR + rule extractor. Add ANTHROPIC_API_KEY to route "
                    "exceptions to the vision LLM.")
st.sidebar.markdown(f"**Company GSTIN**  \n`{DEMO_GSTIN}` (Rasoi Foods Pvt Ltd, demo)")

if source.startswith("Sample"):
    files = tuple((p.name, p.read_bytes()) for p in sorted(SAMPLES.iterdir())
                  if p.suffix.lower() in {".pdf", ".jpg", ".jpeg", ".png", ".eml"})
else:
    ups = st.sidebar.file_uploader("PDF, JPG/PNG or .eml", accept_multiple_files=True,
                                   type=["pdf", "jpg", "jpeg", "png", "eml"])
    files = tuple((u.name, u.getvalue()) for u in ups or [])
if not files:
    st.info("Upload documents in the sidebar to start.")
    st.stop()

with st.spinner("Reading documents (OCR on scans takes a few seconds each)..."):
    result, previews = run(files, use_llm)

if "decisions" not in st.session_state:
    st.session_state.decisions = {}
if "edits" not in st.session_state:
    st.session_state.edits = {}
docs = result.documents
for d in docs:
    if d.doc_id in st.session_state.decisions:
        d.status = st.session_state.decisions[d.doc_id]

tab_overview, tab_review, tab_po, tab_export, tab_quality = st.tabs(
    ["Overview", "Review queue", "PO match", "Export", "Accuracy"])

# ---------------------------------------------------------------- overview
with tab_overview:
    st.subheader("Batch overview")
    counts = result.by_status()
    c = st.columns(6)
    kpi(c[0], len(docs), "documents processed")
    kpi(c[1], f"{counts.get('auto_approved', 0) / len(docs):.0%}", "straight-through (no human touch)")
    kpi(c[2], counts.get("needs_review", 0), "need review")
    kpi(c[3], counts.get("rejected", 0), "rejected (duplicates)")
    kpi(c[4], f"{result.seconds:.1f}s", "processing time (OCR included)")
    kpi(c[5], result.llm_calls, "vision LLM calls")
    st.write("")
    left, right = st.columns([3, 2])
    rows = []
    for d in docs:
        dd = d.data
        party = (dd.get("supplier") or dd.get("vendor") or {}).get("name") or dd.get("name") or dd.get("account_holder")
        rows.append({"File": d.source_file, "Type": d.doc_type.value.replace("_", " "),
                     "Source": d.source_kind, "Party": party,
                     "Amount": dd.get("grand_total") or dd.get("taxable_total"),
                     "Status": STATUS_ICON.get(d.status, d.status), "Errors": len(d.errors),
                     "First issue": d.errors[0].message if d.errors else (d.warnings[0].message if d.warnings else "")})
    df = pd.DataFrame(rows)
    left.dataframe(df, hide_index=True, use_container_width=True, height=560,
                   column_config={"Amount": st.column_config.NumberColumn(format="Rs %.2f")})
    issue_rows = [{"rule": i.rule, "severity": i.severity} for d in docs for i in d.issues]
    if issue_rows:
        idf = pd.DataFrame(issue_rows).value_counts().reset_index(name="count")
        fig = px.bar(idf.sort_values("count"), x="count", y="rule", color="severity", orientation="h",
                     color_discrete_map={"error": "#B23A33", "warning": "#C98A0B"},
                     title="What the validation rules caught")
        fig.update_layout(height=330, margin=dict(l=0, r=0, t=40, b=0), legend_title_text="")
        right.plotly_chart(fig, use_container_width=True)
    kinds = pd.DataFrame([{"source": d.source_kind.split("+")[-1], "status": STATUS_ICON[d.status]}
                          for d in docs if d.status in STATUS_ICON])
    fig2 = px.histogram(kinds, y="source", color="status", orientation="h", title="Status by input type",
                        color_discrete_map={STATUS_ICON[k]: v for k, v in COLORS.items()})
    fig2.update_layout(height=230, margin=dict(l=0, r=0, t=40, b=0), legend_title_text="", bargap=0.3)
    right.plotly_chart(fig2, use_container_width=True)

# ---------------------------------------------------------------- review
with tab_review:
    queue = [d for d in docs if d.status in ("needs_review", "rejected")] or docs
    st.subheader(f"Review queue: {sum(d.status == 'needs_review' for d in docs)} open")
    labels = {f"{d.source_file}  |  {STATUS_ICON[d.status]}": d for d in queue}
    pick = st.selectbox("Document", list(labels), label_visibility="collapsed")
    d = labels[pick]
    left, right = st.columns([5, 6])
    with left:
        img = previews.get(d.source_file)
        if img is not None:
            st.image(img, use_container_width=True)
        if d.email_meta:
            st.caption(f"From email: {d.email_meta.get('from')} | {d.email_meta.get('subject')}")
    with right:
        st.markdown(f"{pill(d.status)} &nbsp; **{d.doc_type.value.replace('_', ' ').title()}** "
                    f"&nbsp;·&nbsp; {d.source_kind} &nbsp;·&nbsp; extractor: {d.extractor}"
                    + (f" &nbsp;·&nbsp; OCR {d.ocr_confidence:.0%}" if d.ocr_confidence else ""),
                   unsafe_allow_html=True)
        for i in d.issues:
            st.markdown(f'<div class="issue-{i.severity}"><b>{i.rule}</b>: {i.message}</div>',
                        unsafe_allow_html=True)
        if not d.issues:
            st.success("All validation rules passed.")
        if d.doc_type == DocType.INVOICE:
            inv = d.model_for()
            h1, h2, h3 = st.columns(3)
            no = h1.text_input("Invoice no", inv.invoice_no or "", key=f"no{d.doc_id}")
            dt = h2.text_input("Invoice date", str(inv.invoice_date or ""), key=f"dt{d.doc_id}")
            pos = h3.text_input("Place of supply", inv.place_of_supply or "", key=f"pos{d.doc_id}")
            s1, s2 = st.columns(2)
            sg = s1.text_input("Supplier GSTIN", inv.supplier.gstin or "", key=f"sg{d.doc_id}")
            bg = s2.text_input("Buyer GSTIN", inv.buyer.gstin or "", key=f"bg{d.doc_id}")
            items = pd.DataFrame([it.model_dump(exclude={"inferred"}) for it in inv.items])
            edited = st.data_editor(items, num_rows="dynamic", use_container_width=True, key=f"it{d.doc_id}")
            t = st.columns(5)
            tt = t[0].number_input("Taxable", value=float(inv.taxable_total or 0), key=f"tt{d.doc_id}")
            cg = t[1].number_input("CGST", value=float(inv.cgst or 0), key=f"cg{d.doc_id}")
            sgst = t[2].number_input("SGST", value=float(inv.sgst or 0), key=f"ss{d.doc_id}")
            ig = t[3].number_input("IGST", value=float(inv.igst or 0), key=f"ig{d.doc_id}")
            gt = t[4].number_input("Grand total", value=float(inv.grand_total or 0), key=f"gt{d.doc_id}")
            data = inv.model_dump(mode="json")
            data.update(invoice_no=no, invoice_date=dt or None, place_of_supply=pos or None,
                        taxable_total=tt, cgst=cg, sgst=sgst, igst=ig, grand_total=gt,
                        items=edited.where(pd.notna(edited), None).to_dict("records"))
            data["supplier"]["gstin"], data["buyer"]["gstin"] = sg, bg
            try:
                corrected = Invoice.model_validate(data)
                recheck = validate_invoice(corrected, {"today": DEMO_TODAY, "own_gstins": [DEMO_GSTIN]})
                if [i.message for i in recheck] != [i.message for i in d.issues if i.rule not in
                                                    ("duplicate", "po_price_variance", "po_item_missing",
                                                     "po_qty_exceeded", "po_not_found", "low_ocr_confidence",
                                                     "llm_unavailable")]:
                    st.caption(f"After your edits: {sum(i.severity == 'error' for i in recheck)} error(s), "
                               f"{sum(i.severity == 'warning' for i in recheck)} warning(s)")
                st.session_state.edits[d.doc_id] = corrected.model_dump(mode="json")
            except Exception as exc:  # noqa: BLE001
                st.warning(f"Edited values are not valid yet: {exc}")
        else:
            st.json(d.data)
        b1, b2, _ = st.columns([1, 1, 3])
        if b1.button("Approve", type="primary", key=f"ap{d.doc_id}"):
            st.session_state.decisions[d.doc_id] = "approved_by_reviewer"
            st.rerun()
        if b2.button("Reject", key=f"rj{d.doc_id}"):
            st.session_state.decisions[d.doc_id] = "rejected_by_reviewer"
            st.rerun()

# ---------------------------------------------------------------- PO match
with tab_po:
    st.subheader("Invoice vs purchase order")
    if not result.po_matches:
        st.info("No invoice in this batch quotes a PO that was also received.")
    for doc_id, m in result.po_matches.items():
        d = next(x for x in docs if x.doc_id == doc_id)
        st.markdown(f"**PO {m['po_number']}** &nbsp;&larr;&nbsp; {d.source_file} &nbsp; {pill(d.status)}",
                    unsafe_allow_html=True)
        pm = pd.DataFrame(m["lines"])
        pm["rate diff %"] = ((pm["inv_rate"] - pm["po_rate"]) / pm["po_rate"] * 100).round(1)
        pm = pm.rename(columns={"invoice_item": "Invoice item", "po_item": "PO item", "inv_rate": "Invoice rate",
                                "po_rate": "PO rate", "inv_qty": "Invoice qty", "po_qty": "PO qty",
                                "status": "Status"})
        styled = (pm.style.apply(lambda r: ["background-color:#fbefee" if r["Status"] != "ok" else ""
                                            for _ in r], axis=1)
                  .format({"Invoice rate": "{:,.2f}", "PO rate": "{:,.2f}", "Invoice qty": "{:g}",
                           "PO qty": "{:g}", "rate diff %": "{:+.1f}%"}, na_rep="-"))
        st.dataframe(styled, hide_index=True, use_container_width=True)
        po_doc = next((x for x in docs if x.doc_type == DocType.PURCHASE_ORDER
                       and x.data.get("po_number") == m["po_number"]), None)
        a, b = st.columns(2)
        if po_doc and po_doc.source_file in previews:
            a.image(previews[po_doc.source_file], caption=f"Purchase order {m['po_number']}",
                    use_container_width=True)
        if d.source_file in previews:
            b.image(previews[d.source_file], caption=f"Invoice {d.data.get('invoice_no')}",
                    use_container_width=True)

# ---------------------------------------------------------------- export
with tab_export:
    st.subheader("Export")
    final = []
    for d in docs:
        if d.doc_id in st.session_state.edits and d.doc_type == DocType.INVOICE:
            d.data = st.session_state.edits[d.doc_id]
        final.append(d)
    ok_inv = [d.model_for() for d in final if d.doc_type == DocType.INVOICE
              and d.status in ("auto_approved", "approved_by_reviewer")]
    c = st.columns(4)
    c[0].download_button("Excel workbook", to_excel(final, result.po_matches), "extraction_results.xlsx",
                         use_container_width=True)
    xml = to_tally_xml(ok_inv, "Rasoi Foods Pvt Ltd")
    c[1].download_button("Tally XML", xml, "tally_purchase_vouchers.xml", use_container_width=True)
    c[2].download_button("ERP JSON", to_json(final), "documents.json", use_container_width=True)
    c[3].download_button("Bills CSV", to_bills_csv(final, only_approved=False), "bills_import.csv",
                         use_container_width=True)
    st.caption(f"Tally and CSV contain the {len(ok_inv)} approved invoices; Excel and JSON contain everything.")
    if ok_inv:
        left, right = st.columns(2)
        pick = left.selectbox("Voucher preview", [f"{i.invoice_no} · {i.supplier.name}" for i in ok_inv])
        inv = ok_inv[[f"{i.invoice_no} · {i.supplier.name}" for i in ok_inv].index(pick)]
        vl = pd.DataFrame(voucher_lines(inv, LedgerMap()), columns=["Ledger", "Amount"])
        vl["Dr"] = vl["Amount"].where(vl["Amount"] < 0).abs()
        vl["Cr"] = vl["Amount"].where(vl["Amount"] > 0)
        left.dataframe(vl[["Ledger", "Dr", "Cr"]], hide_index=True, use_container_width=True,
                       column_config={"Dr": st.column_config.NumberColumn(format="%.2f"),
                                      "Cr": st.column_config.NumberColumn(format="%.2f")})
        left.caption(f"Dr {vl['Dr'].sum():,.2f} = Cr {vl['Cr'].sum():,.2f}")
        right.code(xml[:2400] + ("\n..." if len(xml) > 2400 else ""), language="xml")

# ---------------------------------------------------------------- accuracy
with tab_quality:
    st.subheader("Measured accuracy (synthetic corpus with ground truth)")
    res_path = ROOT / "eval" / "results.json"
    fresh_path = ROOT / "eval" / "results_fresh_seed23.json"
    if res_path.exists():
        rep = json.loads(res_path.read_text())
        fresh = json.loads(fresh_path.read_text()) if fresh_path.exists() else None
        c = st.columns(5)
        kpi(c[0], f"{rep['groups']['all']['fields']['pct']}%", f"field accuracy (n={rep['groups']['all']['fields']['n']})")
        kpi(c[1], f"{rep['groups']['all']['line_items']['pct']}%", "line items fully correct")
        kpi(c[2], f"{rep['anomalies']['precision']:.2f} / {rep['anomalies']['recall']:.2f}",
            "defect detection precision / recall")
        kpi(c[3], f"{rep['straight_through_clean_invoices']['pct']}%", "clean invoices auto-approved")
        if fresh:
            kpi(c[4], f"{fresh['groups']['all']['fields']['pct']}%", "fields on a never-seen corpus")
        st.write("")
        rows = []
        for g, ms in rep["groups"].items():
            if g.startswith("kind:") or g.startswith("split:"):
                for m in ("fields", "line_items"):
                    if m in ms:
                        rows.append({"group": g.split(":")[1], "metric": m.replace("_", " "), "accuracy": ms[m]["pct"]})
        fig = px.bar(pd.DataFrame(rows), x="group", y="accuracy", color="metric", barmode="group",
                     range_y=[80, 100.5], title="Accuracy by input type and split",
                     color_discrete_sequence=["#1F3A5F", "#7FA7D9"])
        fig.update_layout(height=360, margin=dict(l=0, r=0, t=40, b=0), legend_title_text="")
        st.plotly_chart(fig, use_container_width=True)
        an = pd.DataFrame([{"defect": k, "caught": int(v.split("/")[0]), "injected": int(v.split("/")[1])}
                           for k, v in rep["anomalies"]["per_type"].items()])
        st.dataframe(an, hide_index=True, use_container_width=True)
    else:
        st.info("Run `python eval/evaluate.py --json eval/results.json` to populate this tab.")
