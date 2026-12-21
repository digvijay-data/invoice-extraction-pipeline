"""Copy a small, varied inbox from the generated corpus into data/samples (committed to git).

    python data/generate.py --out data/corpus && python scripts/make_samples.py
"""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "data" / "corpus"
OUT = ROOT / "data" / "samples"


def main() -> None:
    rows = list(csv.DictReader(open(CORPUS / "manifest.csv")))
    picked: list[dict] = []
    seen_issue, seen_kind = set(), set()
    for r in rows:
        if r["doc_type"] != "invoice":
            continue
        iss = r["expected_issues"]
        if iss and iss not in seen_issue and iss != "duplicate":
            seen_issue.add(iss)
            picked.append(r)
        elif not iss and (r["source_kind"], r["template"]) not in seen_kind and len(seen_kind) < 6:
            seen_kind.add((r["source_kind"], r["template"]))
            picked.append(r)
    # a PO with its (over-priced) invoice, a duplicate pair, one PAN card, one cheque
    pv = next(r for r in rows if r["expected_issues"] == "po_price_variance")
    po_no = json.loads((CORPUS / "truth" / f"{pv['doc_id']}.json").read_text())["fields"]["po_number"]
    po = next(r for r in rows if r["doc_type"] == "purchase_order"
              and json.loads((CORPUS / "truth" / f"{r['doc_id']}.json").read_text())["fields"]["po_number"] == po_no)
    dup = next(r for r in rows if r["expected_issues"] == "duplicate")
    dup_truth = json.loads((CORPUS / "truth" / f"{dup['doc_id']}.json").read_text())["fields"]
    orig = next(r for r in rows if r["doc_type"] == "invoice" and r["doc_id"] != dup["doc_id"]
                and json.loads((CORPUS / "truth" / f"{r['doc_id']}.json").read_text())["fields"].get("invoice_no")
                == dup_truth["invoice_no"])
    picked += [next(r for r in rows if r["template"] == "D" and not r["expected_issues"]
                    and r["source_kind"] == "image"),
               pv, po, orig, dup,
               next(r for r in rows if r["doc_type"] == "pan_card"),
               next(r for r in rows if r["doc_type"] == "cancelled_cheque")]
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    seen = set()
    manifest = []
    for r in picked:
        if r["doc_id"] in seen:
            continue
        seen.add(r["doc_id"])
        shutil.copy(CORPUS / "docs" / r["file"], OUT / r["file"])
        manifest.append({k: r[k] for k in ("file", "doc_type", "source_kind", "template", "expected_issues")})
    (OUT / "README.md").write_text(
        "# Sample inbox\n\nSynthetic documents (fictional companies) picked from the generated corpus: "
        "every kind of input and every injected defect once.\n\n| File | Type | Source | Layout | Injected defect |\n"
        "|---|---|---|---|---|\n" + "\n".join(
            f"| {m['file']} | {m['doc_type']} | {m['source_kind']} | {m['template']} | {m['expected_issues'] or '-'} |"
            for m in manifest) + "\n")
    print(f"{len(manifest)} files -> {OUT}")


if __name__ == "__main__":
    main()
