"""Score the pipeline against the synthetic corpus ground truth.

    python data/generate.py --out data/corpus
    python eval/evaluate.py --corpus data/corpus [--split heldout] [--json eval/results.json]

Reports, per split and per source kind (digital PDF, scanned PDF, photo, email):
  * document-type accuracy
  * field-level exact-match accuracy (amounts within 1 paisa; names case-insensitive)
  * line-item accuracy (a line counts only if description, HSN, qty, rate, amount and GST % all match)
  * anomaly detection precision / recall against the injected defects
  * straight-through rate: clean documents auto-approved with no human touch
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from invoiceflow.pipeline import Settings, run_paths  # noqa: E402

DEMO_OWN_GSTINS = ["09AAKCR2093E1Z8"]
RECEIVED_ON = date(2026, 12, 1)

# validator rule -> injected anomaly label
RULE_TO_ANOMALY = {
    "bad_gstin_checksum": "bad_gstin_checksum", "tax_type_mismatch": "tax_type_mismatch",
    "line_math_error": "line_math_error", "total_mismatch": "total_mismatch",
    "invalid_gst_slab": "invalid_gst_slab", "future_date": "future_date",
    "words_mismatch": "words_mismatch", "po_price_variance": "po_price_variance",
    "duplicate": "duplicate",
}

INVOICE_FIELDS = ["invoice_no", "invoice_date", "supplier.name", "supplier.gstin", "buyer.name",
                  "buyer.gstin", "place_of_supply", "po_number", "taxable_total", "cgst", "sgst",
                  "igst", "round_off", "grand_total"]
FIELDS = {
    "invoice": INVOICE_FIELDS,
    "purchase_order": ["po_number", "po_date", "vendor.name", "vendor.gstin", "taxable_total"],
    "pan_card": ["pan", "name", "father_name", "date_of_birth"],
    "cancelled_cheque": ["bank_name", "ifsc", "account_no", "account_holder"],
}


def get(d: dict, path: str):
    for part in path.split("."):
        if not isinstance(d, dict):
            return None
        d = d.get(part)
    return d


def same(a, b) -> bool:
    if a in (None, "", 0, 0.0) and b in (None, "", 0, 0.0):
        return True
    if isinstance(b, (int, float)) and not isinstance(b, bool):
        try:
            return abs(float(a) - float(b)) < 0.011
        except (TypeError, ValueError):
            return False
    na = re.sub(r"\s+", " ", str(a or "")).strip().lower()
    nb = re.sub(r"\s+", " ", str(b or "")).strip().lower()
    return na == nb


def line_ok(got: dict, exp: dict) -> bool:
    return (same(got.get("description"), exp["description"]) and same(got.get("hsn"), exp["hsn"])
            and same(got.get("qty"), exp["qty"]) and same(got.get("rate"), exp["rate"])
            and same(got.get("taxable_value"), exp["taxable_value"])
            and same(got.get("gst_rate"), exp["gst_rate"]))


def evaluate(corpus: Path, split: str | None = None, use_llm: bool = False) -> dict:
    truths = [json.loads(p.read_text()) for p in sorted((corpus / "truth").glob("*.json"))]
    if split:
        truths = [t for t in truths if t["split"] == split]
    files = sorted({t["file"] for t in truths})
    result = run_paths([corpus / "docs" / f for f in files],
                       Settings(use_llm=use_llm, own_gstins=DEMO_OWN_GSTINS, today=RECEIVED_ON))
    by_file = {}
    for d in result.documents:
        by_file[d.source_file.split("::")[0]] = d

    agg = defaultdict(lambda: defaultdict(lambda: [0, 0]))  # group -> metric -> [hit, total]
    field_hits = defaultdict(lambda: [0, 0])
    tp = fp = fn = 0
    per_anomaly = defaultdict(lambda: [0, 0])
    stp = [0, 0]
    misses = []
    for t in truths:
        d = by_file.get(t["file"])
        kind = t["source_kind"].replace("email+", "email/")
        groups = ["all", f"split:{t['split']}", f"kind:{kind.split('/')[0]}"]
        if d is None:
            for g in groups:
                agg[g]["doc_type"][1] += 1
            continue
        type_ok = d.doc_type.value == t["doc_type"]
        for g in groups:
            agg[g]["doc_type"][0] += type_ok
            agg[g]["doc_type"][1] += 1
        for f in FIELDS[t["doc_type"]]:
            ok = type_ok and same(get(d.data, f), get(t["fields"], f))
            field_hits[f"{t['doc_type']}.{f}"][0] += ok
            field_hits[f"{t['doc_type']}.{f}"][1] += 1
            for g in groups:
                agg[g]["fields"][0] += ok
                agg[g]["fields"][1] += 1
            if not ok:
                misses.append((t["doc_id"], f, get(d.data, f), get(t["fields"], f)))
        if t["doc_type"] in ("invoice", "purchase_order"):
            exp_items = t["fields"]["items"]
            got_items = d.data.get("items", []) if type_ok else []
            good = 0
            for n, (g_, e) in enumerate(zip(got_items, exp_items), 1):
                if line_ok(g_, e):
                    good += 1
                else:
                    misses.append((t["doc_id"], f"line {n}", {k: g_.get(k) for k in e}, e))
            if len(got_items) != len(exp_items):
                good = min(good, len(exp_items) - abs(len(got_items) - len(exp_items)))
            for g in groups:
                agg[g]["line_items"][0] += max(good, 0)
                agg[g]["line_items"][1] += len(exp_items)
        if t["doc_type"] == "invoice":
            expected = set(t["expected_issues"])
            found = {RULE_TO_ANOMALY[i.rule] for i in d.issues if i.rule in RULE_TO_ANOMALY}
            tp += len(expected & found)
            fp += len(found - expected)
            fn += len(expected - found)
            for a in expected:
                per_anomaly[a][1] += 1
                per_anomaly[a][0] += a in found
            if not expected:
                stp[1] += 1
                stp[0] += d.status == "auto_approved"
    def pct(h):
        return round(100 * h[0] / h[1], 1) if h[1] else None

    report = {
        "documents": len(truths),
        "seconds": result.seconds,
        "llm_calls": result.llm_calls,
        "groups": {g: {m: {"pct": pct(v), "n": v[1]} for m, v in ms.items()} for g, ms in sorted(agg.items())},
        "fields": {k: {"pct": pct(v), "n": v[1]} for k, v in sorted(field_hits.items())},
        "anomalies": {
            "precision": round(tp / (tp + fp), 3) if tp + fp else None,
            "recall": round(tp / (tp + fn), 3) if tp + fn else None,
            "tp": tp, "fp": fp, "fn": fn,
            "per_type": {k: f"{v[0]}/{v[1]}" for k, v in sorted(per_anomaly.items())},
        },
        "straight_through_clean_invoices": {"pct": pct(stp), "n": stp[1]},
        "status": result.by_status(),
        "misses": misses[:60],
    }
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default="data/corpus")
    ap.add_argument("--split", choices=["dev", "heldout"])
    ap.add_argument("--llm", action="store_true", help="allow the vision-LLM fallback (needs an API key)")
    ap.add_argument("--json")
    ap.add_argument("--fail-under-fields", type=float, help="exit 1 if field accuracy %% is below this")
    ap.add_argument("--fail-under-recall", type=float, help="exit 1 if defect recall is below this")
    a = ap.parse_args()
    rep = evaluate(Path(a.corpus), a.split, a.llm)
    if a.json:
        Path(a.json).write_text(json.dumps(rep, indent=2, default=str))
    print(f"{rep['documents']} documents in {rep['seconds']}s, LLM calls: {rep['llm_calls']}")
    for g, ms in rep["groups"].items():
        print(f"  {g:18s} " + "  ".join(f"{m}={v['pct']}% (n={v['n']})" for m, v in ms.items()))
    print("anomalies:", {k: v for k, v in rep["anomalies"].items()})
    print("straight-through (clean invoices):", rep["straight_through_clean_invoices"])
    print("status:", rep["status"])
    if rep["misses"]:
        print("\nfirst misses:")
        for m in rep["misses"][:25]:
            print("  ", m)
    failed = []
    if a.fail_under_fields and rep["groups"]["all"]["fields"]["pct"] < a.fail_under_fields:
        failed.append(f"field accuracy {rep['groups']['all']['fields']['pct']} < {a.fail_under_fields}")
    if a.fail_under_recall and (rep["anomalies"]["recall"] or 0) < a.fail_under_recall:
        failed.append(f"defect recall {rep['anomalies']['recall']} < {a.fail_under_recall}")
    if failed:
        print("QUALITY GATE FAILED: " + "; ".join(failed))
        sys.exit(1)


if __name__ == "__main__":
    main()
