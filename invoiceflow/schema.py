"""Typed records that flow through the pipeline."""

from __future__ import annotations

from datetime import date
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class DocType(str, Enum):
    INVOICE = "invoice"
    PURCHASE_ORDER = "purchase_order"
    PAN_CARD = "pan_card"
    CHEQUE = "cancelled_cheque"
    UNKNOWN = "unknown"


class Party(BaseModel):
    name: str | None = None
    gstin: str | None = None
    address: str | None = None
    state_code: str | None = None


class LineItem(BaseModel):
    description: str
    hsn: str | None = None
    qty: float | None = None
    unit: str | None = None
    rate: float | None = None
    taxable_value: float | None = None
    gst_rate: float | None = None
    inferred: str | None = None  # set when OCR garbled a value and it was derived arithmetically


class Invoice(BaseModel):
    invoice_no: str | None = None
    invoice_date: date | None = None
    supplier: Party = Field(default_factory=Party)
    buyer: Party = Field(default_factory=Party)
    place_of_supply: str | None = None  # 2-digit state code
    po_number: str | None = None
    irn: str | None = None
    items: list[LineItem] = Field(default_factory=list)
    taxable_total: float | None = None
    cgst: float | None = None
    sgst: float | None = None
    igst: float | None = None
    round_off: float | None = None
    grand_total: float | None = None
    amount_in_words: str | None = None


class PurchaseOrder(BaseModel):
    po_number: str | None = None
    po_date: date | None = None
    buyer: Party = Field(default_factory=Party)
    vendor: Party = Field(default_factory=Party)
    items: list[LineItem] = Field(default_factory=list)
    taxable_total: float | None = None


class PanCard(BaseModel):
    pan: str | None = None
    name: str | None = None
    father_name: str | None = None
    date_of_birth: date | None = None


class Cheque(BaseModel):
    bank_name: str | None = None
    ifsc: str | None = None
    account_no: str | None = None
    account_holder: str | None = None


class Issue(BaseModel):
    rule: str
    severity: str  # "error" | "warning"
    message: str
    field: str | None = None


class Document(BaseModel):
    """One extracted document plus everything we learned about it."""

    doc_id: str
    source_file: str
    source_kind: str  # pdf-text | pdf-scan | image | email
    doc_type: DocType = DocType.UNKNOWN
    type_confidence: float = 0.0
    extractor: str = "rules"
    data: dict[str, Any] = Field(default_factory=dict)
    confidence: dict[str, float] = Field(default_factory=dict)
    ocr_confidence: float | None = None
    issues: list[Issue] = Field(default_factory=list)
    status: str = "pending"  # auto_approved | needs_review | rejected
    email_meta: dict[str, str] | None = None
    raw_text: str = ""

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "warning"]

    def model_for(self) -> BaseModel:
        cls = {
            DocType.INVOICE: Invoice,
            DocType.PURCHASE_ORDER: PurchaseOrder,
            DocType.PAN_CARD: PanCard,
            DocType.CHEQUE: Cheque,
        }.get(self.doc_type)
        if cls is None:
            raise ValueError(f"no schema for {self.doc_type}")
        return cls.model_validate(self.data)
