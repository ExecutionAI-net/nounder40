"""An in-memory Svolgo office for the tests — no test reaches a real one.

It keeps the parts of Frappe's behaviour the sync depends on, measured on the
real API (hubcr/platform docs/INTEGRATING.md):
- our modules are named by `external_id`, organizations by
  `organization_name`, contacts by full name (made unique with a suffix);
- a second record under a taken name is a 409, an unknown record a 404;
- a `Link` to a record that does not exist is refused (417);
- a field the module lacks is *dropped silently* — and noted in
  `self.dropped`, so a test can prove the sync never sends one;
- `insert_many` is one transaction: one refused doc and none is kept.
"""

from __future__ import annotations

import copy
import itertools

from svolgo.client import INSERT_MANY_LIMIT, Conflict, NotFound, ValidationFailed
from svolgo.schema import CONTACT, ORGANIZATION

# Fields the CRM's own record types have before any Custom Field.
BASE_FIELDS = {
    CONTACT: {"first_name", "last_name", "email_id", "mobile_no", "phone", "company_name", "email_ids", "phone_nos",
              "full_name", "status"},
    ORGANIZATION: {"organization_name", "website", "industry", "territory"},
}
META = {"doctype", "name"}


class FakeOffice:
    def __init__(self):
        self.store: dict[str, dict[str, dict]] = {CONTACT: {}, ORGANIZATION: {}, "DocType": {}, "Custom Field": {}}
        self.calls: list[tuple[str, str, str | None]] = []
        self.dropped: list[tuple[str, str]] = []
        self.refuse_insert_many = False
        # Contact names the office numbers into one it already holds (seen on
        # the real one: 409 "Contatto Núria-1 esiste già" on a new Núria).
        self.clashing_contact_names: set[str] = set()
        self._seq = itertools.count(1)

    # ------------------------------------------------------------ helpers
    def _fields(self, doctype: str) -> dict[str, dict]:
        """fieldname -> docfield, for a module we built or a CRM type plus its Custom Fields."""
        if doctype in BASE_FIELDS:
            fields = {name: {"fieldtype": "Data"} for name in BASE_FIELDS[doctype]}
            for row in self.store["Custom Field"].values():
                if row["dt"] == doctype:
                    fields[row["fieldname"]] = row
            return fields
        definition = self.store["DocType"].get(doctype)
        if definition is None:
            raise NotFound(f"DocType {doctype} not found", status=404)
        return {f["fieldname"]: f for f in definition["fields"]}

    def _clean(self, doctype: str, data: dict) -> dict:
        if doctype in ("DocType", "Custom Field"):
            return {k: v for k, v in data.items() if k != "doctype"}
        fields = self._fields(doctype)
        out = {}
        for key, value in data.items():
            if key in META:
                continue
            if key not in fields:
                self.dropped.append((doctype, key))
                continue
            df = fields[key]
            if df.get("fieldtype") == "Link" and value:
                target = df["options"]
                if value not in self.store.get(target, {}):
                    raise ValidationFailed(f"Could not find {df.get('label', key)}: {value}", status=417)
            out[key] = value
        return out

    def _name_for(self, doctype: str, doc: dict) -> str:
        if doctype == "DocType":
            return doc["name"]
        if doctype == "Custom Field":
            return f"{doc['dt']}-{doc['fieldname']}"
        if doctype == ORGANIZATION:
            return doc["organization_name"]
        if doctype == CONTACT:
            base = f"{doc.get('first_name') or ''} {doc.get('last_name') or ''}".strip() or "Contact"
            if base in self.clashing_contact_names:
                raise Conflict(f"Contatto {base}-1 esiste già", status=409)
            name, n = base, 1
            while name in self.store[CONTACT]:
                n += 1
                name = f"{base}-{n}"
            return name
        return doc["external_id"]

    # --------------------------------------------------------- client API
    def get(self, doctype, name):
        self.calls.append(("GET", doctype, name))
        doc = self.store.get(doctype, {}).get(name)
        return copy.deepcopy(doc) if doc is not None else None

    def list(self, doctype, *, filters=None, fields=None, order_by=None, limit=20, start=0):
        self.calls.append(("LIST", doctype, None))
        rows = []
        for doc in self.store.get(doctype, {}).values():
            ok = True
            for field, op, value in filters or []:
                have = doc.get(field)
                if op == "=" and have != value:
                    ok = False
                elif op == "like" and not str(have or "").startswith(value.rstrip("%")):
                    ok = False
            if ok:
                rows.append({f: doc.get(f) for f in (fields or ["name"])})
        return rows[start:start + limit]

    def find_one(self, doctype, filters, fields=None):
        rows = self.list(doctype, filters=filters, fields=fields or ["name"], limit=1)
        return rows[0] if rows else None

    def insert(self, doctype, data):
        self.calls.append(("POST", doctype, None))
        doc = self._clean(doctype, data)
        name = self._name_for(doctype, {**data, **doc})
        if name in self.store.setdefault(doctype, {}):
            raise Conflict(f"{doctype} {name} already exists", status=409)
        doc["name"] = name
        self.store[doctype][name] = doc
        return copy.deepcopy(doc)

    def update(self, doctype, name, data):
        self.calls.append(("PUT", doctype, name))
        current = self.store.get(doctype, {}).get(name)
        if current is None:
            raise NotFound(f"{doctype} {name} not found", status=404)
        current.update(self._clean(doctype, data))
        return copy.deepcopy(current)

    def delete(self, doctype, name):
        self.calls.append(("DELETE", doctype, name))
        if name not in self.store.get(doctype, {}):
            return False
        for other_type, docs in self.store.items():
            if other_type in ("DocType", "Custom Field"):
                continue
            if other_type not in self.store["DocType"] and other_type not in BASE_FIELDS:
                continue
            links = [fieldname for fieldname, f in self._fields(other_type).items()
                     if f.get("fieldtype") == "Link" and f.get("options") == doctype]
            if any(doc.get(f) == name for doc in docs.values() for f in links):
                raise ValidationFailed(f"Cannot delete: {name} is linked with {other_type}", status=417,
                                       body={"exc_type": "LinkExistsError"})
        del self.store[doctype][name]
        return True

    def insert_many(self, docs):
        self.calls.append(("INSERT_MANY", docs[0]["doctype"] if docs else "", str(len(docs))))
        if len(docs) > INSERT_MANY_LIMIT:
            raise ValueError("too many")
        if self.refuse_insert_many:
            raise ValidationFailed("refused by the test", status=417)
        snapshot = copy.deepcopy(self.store)
        try:
            return [self.insert(doc["doctype"], doc)["name"] for doc in docs]
        except Exception:
            self.store = snapshot
            raise

    def whoami(self):
        return "h.timur@example.com"

    # ------------------------------------------------------------ queries
    def count(self, doctype):
        return len(self.store.get(doctype, {}))

    def writes(self):
        return [c for c in self.calls if c[0] in ("POST", "PUT", "DELETE", "INSERT_MANY")]
