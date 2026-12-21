"""Command line: process an inbox folder and write every export.

    python -m invoiceflow run data/samples --out out --own-gstin 09AAKCR2093E1Z8
"""

from __future__ import annotations

import argparse
import logging
from datetime import date
from pathlib import Path

from .export.erp import to_bills_csv, to_json
from .export.excel import to_excel
from .export.tally import to_tally_xml
from .pipeline import Settings, run_folder
from .schema import DocType


def write_outputs(result, out: Path, company: str = "") -> dict[str, Path]:
    out.mkdir(parents=True, exist_ok=True)
    approved = [d.model_for() for d in result.documents
                if d.doc_type == DocType.INVOICE and d.status == "auto_approved"]
    files = {
        "excel": out / "extraction_results.xlsx",
        "tally": out / "tally_purchase_vouchers.xml",
        "json": out / "documents.json",
        "csv": out / "bills_import.csv",
    }
    files["excel"].write_bytes(to_excel(result.documents, result.po_matches))
    files["tally"].write_text(to_tally_xml(approved, company))
    files["json"].write_text(to_json(result.documents))
    files["csv"].write_text(to_bills_csv(result.documents))
    return files


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="invoiceflow")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="process every PDF / image / .eml in a folder")
    r.add_argument("folder")
    r.add_argument("--out", default="out")
    r.add_argument("--own-gstin", action="append", default=[], help="your company's GSTIN (repeatable)")
    r.add_argument("--company", default="", help="Tally company name")
    r.add_argument("--no-llm", action="store_true", help="never call the vision LLM")
    r.add_argument("--today", help="treat this ISO date as today (for reproducible runs)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    settings = Settings(use_llm=False if a.no_llm else None, own_gstins=a.own_gstin,
                        today=date.fromisoformat(a.today) if a.today else None)
    result = run_folder(a.folder, settings)
    files = write_outputs(result, Path(a.out), a.company)
    print(f"{len(result.documents)} documents in {result.seconds}s "
          f"(vision LLM calls: {result.llm_calls})")
    for status, n in sorted(result.by_status().items()):
        print(f"  {status:14s} {n}")
    for d in result.documents:
        flag = {"auto_approved": "OK ", "needs_review": "REV", "rejected": "REJ"}[d.status]
        first = d.errors[0].message if d.errors else ""
        print(f"  [{flag}] {d.source_file:38s} {d.doc_type.value:16s} {first[:70]}")
    for k, p in files.items():
        print(f"  wrote {k:5s} -> {p}")


if __name__ == "__main__":
    main()
