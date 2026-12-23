"""The store's PDFs of quotes, estimates and invoices: one print format for both doctypes, branded
with the store's logo and the company's details, the letter head's footer, and what staff told the
customer. Shop uses it for every PDF it makes (downloads and email attachments); the desk keeps the
print format chosen there."""

import frappe
from frappe import _
from frappe.utils import flt, formatdate, get_url
from frappe.utils.html_utils import sanitize_html

from shop import sales_documents as sd
from shop.storefront import totals

FORMATS = {"Quotation": "Shop Quotation", "Sales Invoice": "Shop Invoice"}
TEMPLATE = "{% include 'shop/templates/print/sales_document.html' %}"


def ensure_formats() -> None:
	"""The store's print formats, made or brought up to date on install and migrate."""
	for doctype, name in FORMATS.items():
		values = {
			"doc_type": doctype,
			"module": "Shop",
			"standard": "No",
			"custom_format": 1,
			"print_format_type": "Jinja",
			"html": TEMPLATE,
			"disabled": 0,
		}
		if frappe.get_meta("Print Format").has_field("pdf_generator"):
			values["pdf_generator"] = "chrome"
		if frappe.db.exists("Print Format", name):
			frappe.db.set_value("Print Format", name, values)
		else:
			frappe.get_doc({"doctype": "Print Format", "name": name, "__newname": name, **values}).insert(
				ignore_permissions=True
			)


def pdf(doc) -> bytes:
	"""The document as the store prints it."""
	return frappe.get_print(
		doc.doctype, doc.name, print_format=FORMATS[doc.doctype], as_pdf=True, no_letterhead=1
	)


def attachment(doc) -> dict:
	return {"fname": f"{doc.name}.pdf", "fcontent": pdf(doc)}


def document_print(doc) -> dict:
	"""What the print format shows, worked out here so its template only lays it out."""
	settings = totals.settings()
	money = lambda amount: totals.money(amount, doc.currency)  # noqa: E731
	is_invoice = doc.doctype == "Sales Invoice"
	goods = [row for row in doc.items if not totals.is_charge_item(row.item_code)]
	charges = [row for row in doc.items if totals.is_charge_item(row.item_code)]
	from shop.storefront.documents import note

	lines = [
		{
			"name": row.item_name,
			"note": note(row),
			"qty": frappe.utils.fmt_money(row.qty, precision=0 if flt(row.qty) == int(flt(row.qty)) else 2),
			"rate": money(row.price_list_rate if sd.discount_off(row) else row.rate),
			"discount": f"{sd.discount_off(row):g}%" if sd.discount_off(row) else "",
			"amount": money(row.amount),
		}
		for row in goods
	]
	subtotal = sum(flt(row.amount) for row in goods)
	rows = [{"label": _("Subtotal"), "amount": money(subtotal)}]
	if flt(doc.discount_amount):
		percent = flt(doc.additional_discount_percentage)
		label = _("Discount {0}%").format(f"{percent:g}") if percent else _("Discount")
		rows.append({"label": label, "amount": money(-flt(doc.discount_amount))})
	rows += [{"label": row.item_name, "amount": money(row.amount)} for row in charges]
	rows += [
		{"label": totals.tax_label(tax), "amount": money(tax.tax_amount_after_discount_amount)}
		for tax in doc.taxes
		if flt(tax.tax_amount_after_discount_amount)
	]
	total = totals.order_total(doc)
	paid = []
	if is_invoice and doc.docstatus == 1 and flt(doc.outstanding_amount) < total:
		paid = [
			{"label": _("Paid"), "amount": money(total - flt(doc.outstanding_amount))},
			{"label": _("Balance due"), "amount": money(doc.outstanding_amount)},
		]
	dated = doc.get("valid_till") if not is_invoice else doc.get("due_date")
	return {
		"title": doc.get("select_print_heading")
		if is_invoice and doc.get("select_print_heading")
		else _(sd.kind_of(doc)),
		"number": doc.name,
		"date": formatdate(doc.get("transaction_date") or doc.get("posting_date")),
		"dated": {"label": _("Due") if is_invoice else _("Valid until"), "value": formatdate(dated)}
		if dated
		else None,
		"seller": seller(doc, settings),
		"buyer": buyer(doc),
		"lines": lines,
		"discounted": any(line["discount"] for line in lines),
		"rows": rows,
		"total": {"label": _("Total {0}").format(doc.currency), "amount": money(total)},
		"paid": paid,
		"note": doc.get("shop_note") or "",
		"lead_time": doc.get("shop_lead_time") or "",
		"terms": sanitize_html(doc.terms) if doc.get("terms") else "",
		"payment": payment(doc),
		"footer": footer(doc),
	}


def seller(doc, settings) -> dict:
	company = frappe.get_cached_doc("Company", doc.company)
	name = settings.get("store_name") or company.company_name
	logo = settings.get("store_logo") or company.get("company_logo")
	address = doc.get("company_address") or frappe.db.get_value(
		"Dynamic Link",
		{"link_doctype": "Company", "link_name": doc.company, "parenttype": "Address"},
		"parent",
	)
	return {
		"name": name,
		"legal_name": company.company_name if company.company_name.lower() != name.lower() else "",
		"logo": get_url(logo) if logo else "",
		"address": address_lines(address),
		"contact": [
			value
			for value in (company.get("email"), company.get("phone_no"), company.get("website"))
			if value
		],
	}


def buyer(doc) -> dict:
	billing = doc.get("customer_address")
	shipping = doc.get("shipping_address_name")
	return {
		"name": doc.customer_name,
		"address": address_lines(billing or shipping),
		"ship_to": address_lines(shipping) if shipping and shipping != billing else [],
		"email": doc.get("contact_email") or "",
		"reference": doc.get("shop_customer_reference") or doc.get("po_no") or "",
	}


def address_lines(name: str | None) -> list[str]:
	if not name:
		return []
	row = frappe.db.get_value(
		"Address",
		name,
		["address_line1", "address_line2", "city", "state", "pincode", "country"],
		as_dict=True,
	)
	if not row:
		return []
	place = " ".join(value for value in (row.city, row.state, row.pincode) if value)
	return [value for value in (row.address_line1, row.address_line2, place, row.country) if value]


def payment(doc) -> dict | None:
	"""How the customer takes the document up: the link to view (and accept or pay) it, or for an
	invoice to pay by bank transfer, the bank details with its number as the reference."""
	if doc.doctype == "Quotation":
		from shop.storefront.documents import can_pay, can_take_up

		if not doc.get("shop_access_token") or not can_take_up(doc):
			return None
		heading = _("View and pay online") if can_pay(doc) else _("View and accept or decline online")
		return {"heading": heading, "lines": [], "link": sd.document_url(doc)}
	if doc.docstatus == 0:
		if doc.get("shop_allow_pay_now") and doc.get("shop_access_token"):
			return {"heading": _("View and pay online"), "lines": [], "link": sd.document_url(doc)}
		return None
	if flt(doc.outstanding_amount) <= 0:
		return None
	account = totals.bank_account(doc.currency)
	if not account:
		return None
	return {"heading": _("Pay by bank transfer"), "link": "", **transfer_lines(doc, account)}


def transfer_lines(doc, account) -> dict:
	"""What the customer needs to pay the invoice from their bank: how much, by when, where to, and
	the invoice number as the reference, so the payment is matched to it."""
	rows = [(_("Amount due"), f"{totals.money(doc.outstanding_amount, doc.currency)} {doc.currency}")]
	if doc.get("due_date"):
		rows.append((_("Due"), formatdate(doc.due_date)))
	rows += [tuple(line.split(": ", 1)) if ": " in line else ("", line) for line in account.details]
	rows.append((_("Reference"), doc.name))
	return {
		"rows": rows,
		"strong": _("Reference"),
		"lines": [_("Please use {0} as the reference when you pay.").format(doc.name)],
	}


def footer(doc) -> str:
	"""The letter head's footer, which carries the business's legal details."""
	name = doc.get("letter_head") or frappe.db.get_value("Letter Head", {"is_default": 1, "disabled": 0})
	html = frappe.db.get_value("Letter Head", name, "footer") if name else None
	if not html:
		return ""
	return sanitize_html(frappe.render_template(html, {"doc": doc}))
