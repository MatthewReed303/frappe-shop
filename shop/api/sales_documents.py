"""The store admin's quotes, estimates and invoices: list, edit, price, send, and what an accepted
quote becomes."""

import json

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, nowdate

from shop import sales_documents as sd
from shop.api import only_managers
from shop.storefront import totals
from shop.storefront.documents import note

KIND_FILTERS = {
	sd.QUOTE: ("Quotation", {"select_print_heading": ["!=", sd.ESTIMATE_HEADING]}),
	sd.ESTIMATE: ("Quotation", {"select_print_heading": sd.ESTIMATE_HEADING}),
	sd.INVOICE: ("Sales Invoice", {"is_return": 0}),
}
LIST_FIELDS = (
	"name",
	"customer_name",
	"docstatus",
	"status",
	"currency",
	"grand_total",
	"rounded_total",
	"modified",
	"shop_sent_on",
)


def parse(value):
	return json.loads(value) if isinstance(value, str) else value


@frappe.whitelist()
def get_documents(kind: str = "", search: str = "", start: int = 0, limit: int = 20) -> dict:
	"""The store's documents, newest first: those staff made here and the store's own quotes."""
	only_managers()
	kinds = [kind] if kind in sd.KINDS else list(sd.KINDS)
	rows = []
	total = 0
	for name in kinds:
		doctype, filters = KIND_FILTERS[name]
		filters = dict(filters, shop_access_token=["is", "set"])
		or_filters = None
		if search:
			term = f"%{search}%"
			or_filters = [["name", "like", term], ["customer_name", "like", term]]
		fields = (
			[*LIST_FIELDS, "select_print_heading"]
			if doctype == "Quotation"
			else [*LIST_FIELDS, "outstanding_amount"]
		)
		found = frappe.get_all(
			doctype,
			filters=filters,
			or_filters=or_filters,
			fields=fields,
			order_by="modified desc",
			limit=cint(start) + min(cint(limit) or 20, 100),
		)
		total += len(frappe.get_all(doctype, filters=filters, or_filters=or_filters, pluck="name"))
		for row in found:
			rows.append(list_row(doctype, row))
	rows.sort(key=lambda row: row["modified"], reverse=True)
	start, limit = cint(start), min(cint(limit) or 20, 100)
	return {"documents": rows[start : start + limit], "total": total}


def list_row(doctype: str, row) -> dict:
	doc = frappe.get_doc(doctype, row.name)
	return {
		"name": row.name,
		"doctype": doctype,
		"kind": sd.kind_of(doc),
		"customer_name": row.customer_name,
		"status": sd.status(doc),
		"total": totals.money(flt(row.rounded_total) or flt(row.grand_total), row.currency),
		"modified": str(row.modified),
		"sent_on": str(row.shop_sent_on)[:16] if row.shop_sent_on else None,
	}


@frappe.whitelist()
def get_document(doctype: str, name: str) -> dict:
	only_managers()
	if doctype not in ("Quotation", "Sales Invoice"):
		frappe.throw(_("Not a quote or invoice"))
	doc = frappe.get_doc(doctype, name)
	doc.check_permission("read")
	customer = doc.party_name if doctype == "Quotation" else doc.customer
	return {
		"name": doc.name,
		"doctype": doctype,
		"kind": sd.kind_of(doc),
		"status": sd.status(doc),
		# an invoice made from an order has the order's lines
		"editable": doc.docstatus == 0
		and not doc.get("shop_sent_on")
		and not any(row.get("sales_order") for row in doc.items),
		"can_send": doc.docstatus == 0 and not doc.get("shop_sent_on"),
		"customer": customer,
		"customer_name": doc.customer_name,
		"contact_email": doc.contact_email,
		"address": doc.shipping_address_name or doc.customer_address,
		"lines": [
			{
				"item_code": row.item_code,
				"item_name": row.item_name,
				"description": (row.description or "") if sd.is_custom_line(row) else note(row),
				"qty": row.qty,
				"rate": row.rate,
				"custom": sd.is_custom_line(row),
			}
			for row in doc.items
			if not totals.is_charge_item(row.item_code)
		],
		"details": {
			"note": doc.get("shop_note") or "",
			"lead_time": doc.get("shop_lead_time") or "",
			"customer_reference": (
				doc.get("shop_customer_reference") if doctype == "Quotation" else doc.get("po_no")
			)
			or "",
			"pay_now": cint(doc.get("shop_allow_pay_now")),
			"made_to_order": cint(doc.get("shop_made_to_order")),
			"valid_till": str(doc.valid_till) if doctype == "Quotation" and doc.valid_till else None,
			"due_date": str(doc.due_date) if doctype == "Sales Invoice" and doc.due_date else None,
			"terms_template": doc.tc_name or "",
			"terms": doc.terms or "",
			"discount_percentage": flt(doc.additional_discount_percentage),
		},
		"preview": invoice_preview(doc)
		if doctype == "Sales Invoice" and doc.docstatus == 0
		else preview(doc),
		"shipping": doc.get("shop_shipping_option") or "",
		"link": sd.document_url(doc) if doc.get("shop_sent_on") else None,
		"accepted_on": str(doc.get("shop_accepted_on") or "")[:16] or None,
		"made": made_from(doc),
	}


def made_from(doc) -> list[dict]:
	"""The orders and invoices made from a quotation, to open from it."""
	if doc.doctype != "Quotation":
		return []
	orders = frappe.get_all(
		"Sales Order Item",
		filters={"prevdoc_docname": doc.name, "docstatus": ["<", 2]},
		pluck="parent",
		distinct=True,
	)
	made = [{"doctype": "Sales Order", "name": name} for name in orders]
	made += [
		{"doctype": "Sales Invoice", "name": name}
		for name in frappe.get_all(
			"Sales Invoice", filters={"shop_quotation": doc.name, "docstatus": ["<", 2]}, pluck="name"
		)
	]
	if orders:
		invoices = frappe.get_all(
			"Sales Invoice Item",
			filters={"sales_order": ["in", orders], "docstatus": ["<", 2]},
			pluck="parent",
			distinct=True,
		)
		made += [
			{"doctype": "Sales Invoice", "name": name}
			for name in invoices
			if not any(row["name"] == name for row in made)
		]
	return made


def preview(doc) -> dict:
	"""The document's lines and totals as the editor shows them."""
	money = lambda amount: totals.money(amount, doc.currency)  # noqa: E731
	from shop.storefront.stock import available_qty

	lines = []
	for row in doc.items:
		if totals.is_charge_item(row.item_code):
			continue
		custom = sd.is_custom_line(row)
		lines.append(
			{
				"item_code": row.item_code,
				"item_name": row.item_name,
				"qty": row.qty,
				"price_list_rate": flt(row.price_list_rate),
				"rate": flt(row.rate),
				"discount_percentage": sd.discount_off(row),
				"formatted_list_price": money(row.price_list_rate),
				"formatted_rate": money(row.rate),
				"formatted_amount": money(row.amount),
				"custom": custom,
				"in_stock": None if custom else available_qty(row.item_code),
			}
		)
	summary = [{"label": _("Subtotal"), "amount": money(doc.total)}]
	if flt(doc.discount_amount):
		summary.append({"label": _("Discount"), "amount": money(-flt(doc.discount_amount))})
	for row in doc.items:
		if totals.is_charge_item(row.item_code):
			summary.append({"label": row.item_name, "amount": money(row.amount)})
	for tax in doc.taxes:
		if flt(tax.tax_amount_after_discount_amount):
			summary.append(
				{"label": totals.tax_label(tax), "amount": money(tax.tax_amount_after_discount_amount)}
			)
	return {
		"lines": lines,
		"summary": summary,
		"total": money(totals.order_total(doc)),
		"currency": doc.currency,
		"tax_template": doc.taxes_and_charges,
	}


@frappe.whitelist(methods=["POST"])
def price(kind: str, customer: str, lines, details=None) -> dict:
	"""The lines priced for the customer, as the document would have them, without saving."""
	only_managers()
	doc = sd.build(kind, customer, parse(lines) or [], parse(details) or {})
	return preview(doc)


@frappe.whitelist(methods=["POST"])
def save_document(kind: str, customer: str, lines, details=None, name: str | None = None) -> dict:
	only_managers()
	doc = sd.save(kind, customer, parse(lines) or [], parse(details) or {}, name=name or None)
	return {"doctype": doc.doctype, "name": doc.name}


@frappe.whitelist(methods=["POST"])
def send_document(doctype: str, name: str) -> dict:
	only_managers()
	doc = frappe.get_doc(doctype, name)
	doc.check_permission("submit" if doc.docstatus == 0 else "email")
	return {"link": sd.send(doc)}


@frappe.whitelist(methods=["POST"])
def delete_draft(doctype: str, name: str) -> None:
	only_managers()
	doc = frappe.get_doc(doctype, name)
	if doc.docstatus != 0 or doc.get("shop_sent_on"):
		frappe.throw(_("Only a draft that hasn't been sent can be deleted"))
	doc.delete()


@frappe.whitelist(methods=["POST"])
def allow_pay_now(name: str) -> dict:
	"""Lets the customer pay a sent quotation online, and emails them its link again."""
	only_managers()
	doc = frappe.get_doc("Quotation", name)
	doc.check_permission("write")
	if sd.status(doc) not in ("Sent", "Accepted", "Expired"):
		frappe.throw(_("{0} can't be paid now").format(name))
	doc.db_set("shop_allow_pay_now", 1)
	if sd.is_expired(doc):
		doc.db_set("valid_till", add_days(nowdate(), cint(totals.settings().get("quote_valid_days")) or 30))
	return {"link": sd.send(doc)}


@frappe.whitelist(methods=["POST"])
def make_order(name: str) -> dict:
	"""The Sales Order for an accepted quotation, to make or send now and invoice later."""
	only_managers()
	order = sd.order_from(frappe.get_doc("Quotation", name))
	order.insert()
	order.submit()
	return {"doctype": "Sales Order", "name": order.name}


@frappe.whitelist(methods=["POST"])
def make_invoice(name: str) -> dict:
	"""A draft invoice for an accepted quotation, through its Sales Order, to check and send."""
	only_managers()
	quotation = frappe.get_doc("Quotation", name)
	made = frappe.db.get_value("Sales Invoice", {"shop_quotation": name, "docstatus": ["<", 2]})
	if made:
		return {"doctype": "Sales Invoice", "name": made}
	order = sd.existing_order(quotation)
	if order:
		# already ordered (Make order): invoiced from that order
		invoice = sd.invoice_from(order, quotation)
		invoice.insert()
	else:
		invoice = sd.invoice_from_quote(quotation)
	return {"doctype": "Sales Invoice", "name": invoice.name}


@frappe.whitelist()
def customer_details(customer: str) -> dict:
	"""What the editor offers for a customer: their addresses and email."""
	only_managers()
	contact = frappe.db.get_value(
		"Contact",
		{"name": frappe.db.get_value("Customer", customer, "customer_primary_contact") or ""},
		"email_id",
	)
	if not contact:
		emails = frappe.get_all(
			"Contact Email",
			filters={
				"parent": [
					"in",
					frappe.get_all(
						"Dynamic Link",
						filters={"parenttype": "Contact", "link_doctype": "Customer", "link_name": customer},
						pluck="parent",
					)
					or [""],
				]
			},
			pluck="email_id",
			limit=1,
		)
		contact = emails[0] if emails else None
	return {"addresses": address_choices(customer), "email": contact}


def address_choices(customer: str) -> list[dict]:
	"""The customer's addresses, each as one line: where it is, without phone or email."""
	names = frappe.get_all(
		"Dynamic Link",
		filters={"parenttype": "Address", "link_doctype": "Customer", "link_name": customer},
		pluck="parent",
	)
	rows = frappe.get_all(
		"Address",
		filters={"name": ["in", names or [""]], "disabled": 0},
		fields=["name", "address_type", *sd.ADDRESS_FIELDS],
		order_by="is_shipping_address desc, is_primary_address desc, modified desc",
	)
	return [
		{
			"value": row.name,
			"label": ", ".join(str(row[field]) for field in sd.ADDRESS_FIELDS if row.get(field)),
			"description": row.address_type,
		}
		for row in rows
	]


@frappe.whitelist()
def search_customers(query: str = "") -> list[dict]:
	only_managers()
	or_filters = None
	if query:
		term = f"%{query}%"
		or_filters = [["name", "like", term], ["customer_name", "like", term]]
	return [
		{"label": row.customer_name, "value": row.name, "description": row.customer_group}
		for row in frappe.get_all(
			"Customer",
			filters={"disabled": 0},
			or_filters=or_filters,
			fields=["name", "customer_name", "customer_group"],
			order_by="modified desc",
			limit=20,
		)
	]


@frappe.whitelist()
def search_products(query: str = "") -> list[dict]:
	"""The store's products and their variants, in stock or not, to put on a document."""
	only_managers()
	from shop.storefront.stock import available_qty

	or_filters = None
	if query:
		term = f"%{query}%"
		or_filters = [["item_code", "like", term], ["item_name", "like", term]]
	items = frappe.get_all(
		"Item",
		filters={"disabled": 0, "has_variants": 0, "is_sales_item": 1},
		or_filters=or_filters,
		fields=["name", "item_name"],
		order_by="item_name",
		limit=20,
	)
	custom = sd.custom_line_item()
	result = []
	for item in items:
		if item.name == custom or totals.is_charge_item(item.name):
			continue
		qty = available_qty(item.name)
		result.append(
			{
				"label": item.item_name,
				"value": item.name,
				"description": _("{0} in stock").format(cint(qty)) if qty is not None else item.name,
			}
		)
	return result


@frappe.whitelist()
def editor_options() -> dict:
	"""The custom line item, and the Terms and Conditions staff can choose from."""
	only_managers()
	return {
		"custom_line_item": sd.custom_line_item(),
		"terms_templates": frappe.get_all(
			"Terms and Conditions", filters={"disabled": 0, "selling": 1}, pluck="name"
		),
		"quote_valid_days": cint(totals.settings().get("quote_valid_days")) or 30,
	}


def address_values(doc) -> frappe._dict:
	name = doc.shipping_address_name or doc.customer_address
	if not name:
		return frappe._dict(country=totals.company_country())
	return frappe._dict(frappe.db.get_value("Address", name, sd.ADDRESS_FIELDS, as_dict=True))


def draft_invoice(name: str):
	invoice = frappe.get_doc("Sales Invoice", name)
	invoice.check_permission("write")
	if invoice.docstatus != 0 or invoice.get("shop_sent_on"):
		frappe.throw(_("{0} has been sent and can't be changed").format(name))
	return invoice


def invoice_preview(invoice) -> dict:
	"""A draft invoice as it will be made out: with the shipping and duties chosen for it."""
	from shop.storefront import checkout, documents

	if not invoice.get("shop_shipping_option") or invoice.get("shop_allow_pay_now"):
		return preview(invoice)
	with checkout.elevated():
		try:
			return preview(
				sd.priced(documents.document_cart(invoice), invoice, address_values(invoice)).order
			)
		except frappe.ValidationError:
			frappe.clear_messages()
			return preview(invoice)


@frappe.whitelist()
def shipping_options(name: str) -> dict:
	"""The services the store would ship a draft invoice with, to its address, as checkout offers them."""
	only_managers()
	from shop.storefront import checkout, documents

	invoice = draft_invoice(name)
	with checkout.elevated():
		quoted = totals.compute(documents.document_cart(invoice), address_values(invoice))
	return {
		"options": [
			{
				"id": option["id"],
				"label": option["label"],
				"amount": totals.money(option.get("customer_amount") or 0, invoice.currency),
			}
			for option in quoted.shipping_options
		],
		"messages": quoted.shipping_messages,
		"chosen": invoice.get("shop_shipping_option") or "",
	}


@frappe.whitelist(methods=["POST"])
def set_shipping(name: str, option: str | None = None) -> dict:
	"""The shipping a bank transfer invoice is made out with, or none."""
	only_managers()
	invoice = draft_invoice(name)
	invoice.db_set("shop_shipping_option", option or None)
	return invoice_preview(invoice)


@frappe.whitelist(methods=["POST"])
def use_custom_line_item(item: str) -> str:
	"""Makes this service item the one custom lines use (Shop Settings' Item for Custom Quote Lines)."""
	only_managers()
	if frappe.get_cached_value("Item", item, "is_stock_item"):
		frappe.throw(_("Custom lines need a service item, not one kept in stock"))
	frappe.db.set_single_value("Shop Settings", "quote_line_item", item)
	frappe.clear_cache(doctype="Shop Settings")
	return item


@frappe.whitelist()
def download_pdf(doctype: str, name: str) -> None:
	"""The document as a PDF, as the customer gets it."""
	only_managers()
	if doctype not in ("Quotation", "Sales Invoice"):
		frappe.throw(_("Not a quote or invoice"))
	doc = frappe.get_doc(doctype, name)
	doc.check_permission("print")
	from shop.printing import pdf

	frappe.local.response.filename = f"{name}.pdf"
	frappe.local.response.filecontent = pdf(doc)
	frappe.local.response.type = "pdf"
