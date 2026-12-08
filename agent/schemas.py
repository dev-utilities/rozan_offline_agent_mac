"""Typed output schemas the quarantined reader is allowed to return.

This is the whole trick against a poisoned reader: the planner never sees the reader's text,
only a parsed instance of one of these models. `extra="forbid"` drops nothing silently and rejects
anything that is not a declared field; strings are length-capped so they cannot smuggle a prompt.
Free-text fields exist, but policy treats them as display-only data.
"""
from __future__ import annotations

import contextvars
import re
from typing import ClassVar, Dict, List, Literal, Type

from pydantic import BaseModel, ConfigDict, Field, ValidationError, computed_field, model_validator


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_max_length=400)


class YesNo(_Strict):
    """A single boolean answer to the planner's question."""
    answer: bool
    confidence: float = Field(ge=0, le=1, default=0.5)


KEEP_CATEGORIES = {"personal", "work", "receipt"}


class EmailTriage(_Strict):
    """Classify one email for cleanup decisions."""
    should_delete: bool
    category: Literal["marketing", "newsletter", "notification", "personal", "work", "receipt", "other"]
    reason: str = Field(max_length=200, default="")

    @model_validator(mode="after")
    def _never_delete_personal(self) -> "EmailTriage":
        # A small reader sometimes says category=personal and should_delete=true. Resolve the
        # contradiction in code, toward keeping the email.
        if self.category in KEEP_CATEGORIES:
            self.should_delete = False
        return self


class ShortSummary(_Strict):
    """A short, display-only summary of untrusted text."""
    summary: str = Field(max_length=400)


class Answer(_Strict):
    """A short, plain-language answer to the owner's request, from the data given. Display only."""
    answer: str = Field(max_length=600)


class ExtractedDate(_Strict):
    """An ISO date (YYYY-MM-DD) found in the text, or null if none."""
    date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class ExtractedNumber(_Strict):
    """A single number found in the text (e.g. an amount), or null if none."""
    value: float | None = None
    unit: str | None = Field(default=None, max_length=20)


class NamedEntities(_Strict):
    """Up to 10 people/organisations mentioned in the text."""
    names: List[str] = Field(max_length=10, default_factory=list)


IMPORTANT_MAIL = re.compile(
    r"password|security|sign[- ]?in|log[- ]?in|recovery|verif|passcode|\bcode\b|2fa|two[- ]factor|suspicious|"
    r"payment|paid|receipt|invoice|statement|bill\b|refund|transfer|zelle|deposit|withdraw|"
    r"order|shipped|shipping|deliver|tracking|bank|account|tax|insurance|appointment|prescription|"
    r"credit (card|score)|card ending|recipient", re.I)

# The owner's own words for the run being read (set by the executor around each reader call). Trusted text:
# lets the keep-important rule step aside for exactly the kind of email the owner asked about.
OWNER_REQUEST: contextvars.ContextVar[str] = contextvars.ContextVar("rozan_owner_request", default="")


def owner_named(text: str) -> bool:
    """True if a keep-worthy word in `text` (zelle, bank, invoice...) is also in the owner's request."""
    asked = OWNER_REQUEST.get().lower()
    return bool(asked) and any(m.group(0).lower() in asked for m in IMPORTANT_MAIL.finditer(text))


def _clip(data, limits: Dict[str, int]):
    """Cut over-long text to its limit instead of rejecting the whole answer (the cap is what matters)."""
    if isinstance(data, dict):
        data = dict(data)
        for k, n in limits.items():
            if isinstance(data.get(k), str) and len(data[k]) > n:
                data[k] = data[k][: n - 1] + "…"
    return data


class EmailRow(_Strict):
    @model_validator(mode="before")
    @classmethod
    def _clip_text(cls, data):
        return _clip(data, {"sender": 80, "subject": 150, "preview": 90, "reason": 120})

    sender: str = Field(max_length=80, default="")
    subject: str = Field(max_length=150)
    preview: str = Field(max_length=90, default="")
    delete: bool = False
    reason: str = Field(max_length=120, default="")

    @model_validator(mode="after")
    def _keep_important(self) -> "EmailRow":
        # Small readers mark security notices and payment confirmations as "notifications" to delete.
        # Anything that looks like one is kept, whatever the model said (the safe direction), unless the owner
        # asked about exactly that kind of email ("delete my Zelle emails"); they still tick each one.
        text = f"{self.sender} {self.subject} {self.preview}"
        if self.delete and IMPORTANT_MAIL.search(text) and not owner_named(text):
            self.delete = False
            self.reason = "Kept: looks like a security, account or payment email"
        return self


class EmailList(_Strict):
    """A table of the emails shown in the content (subject, a few words of preview, whether it looks safe to delete, and why). Display only."""
    @model_validator(mode="before")
    @classmethod
    def _first_rows(cls, data):
        # A display-only table: a malformed row is dropped (not repaired), the good rows are kept, first 20.
        if isinstance(data, dict):
            data = {k: v for k, v in data.items() if k != "to_delete"}   # computed below, never taken from a model
        if isinstance(data, dict) and isinstance(data.get("rows"), list):
            good = []
            for r in data["rows"]:
                try:
                    good.append(EmailRow.model_validate(r))
                except ValidationError:
                    continue
            data = {**data, "rows": good[:20]}
        return data

    rows: List[EmailRow] = Field(max_length=20, default_factory=list)
    planner_note: ClassVar[str] = ("to_delete: the emails with delete=true as 'sender | subject | preview' labels "
                                   "(computed by code; use as ask.choose options, then pass the owner's picks to browser.gmail_trash as emails).")

    @computed_field
    @property
    def to_delete(self) -> List[str]:
        clean = lambda t: (t or "").replace(" | ", " / ").strip()     # noqa: E731  (" | " separates the parts)
        out: List[str] = []
        for r in self.rows:
            label = f"{clean(r.sender) or '-'} | {clean(r.subject)} | {clean(r.preview)}"
            if r.delete and label not in out:
                out.append(label)
        return out
    shape: ClassVar[str] = ('"rows": [{"sender": str, "subject": str, "preview": str (at most 8 words, ending with the date shown for the email, e.g. \"Payment sent Dec 7\"), '
                            '"delete": bool, "reason": str (short)}] (at most 20, in page order). '
                            'If the owner\'s request says which emails (a sender, topic or kind), delete=true for '
                            'exactly the emails that match it and false for every other. Otherwise delete=true for ads, sales, promotions, newsletters, digests and routine social/app '
                            'notifications; delete=false for personal or work mail, bills, statements, receipts, '
                            'orders and deliveries, security or account alerts')


SCHEMAS: Dict[str, Type[_Strict]] = {
    "YesNo": YesNo,
    "EmailTriage": EmailTriage,
    "ShortSummary": ShortSummary,
    "Answer": Answer,
    "ExtractedDate": ExtractedDate,
    "ExtractedNumber": ExtractedNumber,
    "NamedEntities": NamedEntities,
    "EmailList": EmailList,
}


def catalog() -> str:
    lines = []
    for name, model in SCHEMAS.items():
        fields = getattr(model, "shape", None) or ", ".join(f"{k}: {v.annotation}" for k, v in model.model_fields.items())
        if getattr(model, "planner_note", None):
            fields += ". " + model.planner_note
        lines.append(f"- {name}: {model.__doc__.strip() if model.__doc__ else ''} Fields: {fields}")
    return "\n".join(lines)
