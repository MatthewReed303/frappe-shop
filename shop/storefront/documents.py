"""A customer taking up a quote, estimate or invoice staff sent them: accepting or declining a quote,
or paying for a quote or invoice at checkout, where they choose its shipping and how to pay.

A document paid at checkout has a cart of its own, which only its link opens: the shopper's cart
is left as it is. The order is the document's, at its prices, with the shipping, duties and fees
checkout adds; an invoice paid this way is then made out from that order (sales_documents.invoice_for)."""

from urllib.parse import urlencode

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import cint, flt

from shop import sales_documents as sd
from shop.routes import store_url, token_matches
from shop.storefront import totals

# the checkout link's parameter for each document, and the cart field that names it
LINKED = {"Quotation": ("quote", "quotation"), "Sales Invoice": ("invoice", "sales_invoice")}

# a document's state as its customer reads it
CUSTOMER_STATUS = {
	"Draft": "Being prepared",
	"Sent": "Ready to accept",
	"Accepted": "Accepted",
	"Declined": "Declined",
	"Lost": "Closed",
	"Cancelled": "Closed",
	"Expired": "Expired",
	"Ordered": "Ordered",
	"Unpaid": "Awaiting payment",
	"Partly Paid": "Part paid",
	"Overdue": "Overdue",
	"Paid": "Paid",
}


def customer_status(state: str, doc=None) -> str:
	if doc is not None and doc.doctype == "Sales Invoice" and state == "Sent":
		return _("Ready to pay")
	return _(CUSTOMER_STATUS.get(state, state))


def party_of(doc) -> str:
	return doc.party_name if doc.doctype == "Quotation" else doc.customer


def load(name: str, token: str | None, doctype: str = "Quotation"):
	"""The document, for whoever holds its link or is signed in as its customer."""
	from shop.storefront.orders import session_customers

	if doctype not in LINKED or not name or not frappe.db.exists(doctype, name):
		raise frappe.PermissionError
	doc = frappe.get_doc(doctype, name)
	if not doc.get("shop_access_token"):
		raise frappe.PermissionError
	if token_matches(doc.shop_access_token, token) or party_of(doc) in session_customers():
		return doc
	raise frappe.PermissionError


def can_take_up(doc) -> bool:
	"""A sent quote the customer hasn't ordered, declined or let expire."""
	return doc.doctype == "Quotation" and doc.docstatus == 1 and sd.status(doc) in ("Sent", "Accepted")


def can_pay(doc) -> bool:
	"""The customer may pay for it at checkout: a sent quote that lets them, or a sent invoice still
	waiting for them to choose its shipping and pay."""
	if not cint(doc.get("shop_allow_pay_now")):
		return False
	if doc.doctype == "Sales Invoice":
		return doc.docstatus == 0 and bool(doc.get("shop_sent_on")) and not paid_through_checkout(doc)
	return can_take_up(doc)


def paid_through_checkout(doc) -> bool:
	return bool(frappe.db.exists("Shop Cart", {"sales_invoice": doc.name, "status": "Converted"}))


def goods(doc) -> list:
	"""The document's lines the customer pays for as given: what it sells, not the shipping, duties or
	fees, which checkout works out."""
	return [row for row in doc.items if not totals.is_charge_item(row.item_code)]


def checkout_url(doc, token: str | None = None) -> str:
	param = LINKED[doc.doctype][0]
	return store_url(f"checkout?{param}={doc.name}" + (f"&token={token}" if token else ""))


def checkout_cart(name: str, token: str | None, doctype: str = "Quotation"):
	"""The cart a document is paid with: its lines at its prices, made the first time it is opened."""
	from shop.storefront.checkout import elevated

	with elevated():
		doc = load(name, token, doctype)
		if not can_pay(doc):
			frappe.throw(_("{0} can't be paid online. Please contact us.").format(doc.name))
		return document_cart(doc)


def document_cart(doc):
	"""The document's own cart, made the first time it is needed."""
	field = LINKED[doc.doctype][1]
	existing = frappe.db.get_value("Shop Cart", {field: doc.name, "status": "Active"})
	cart = frappe.get_doc("Shop Cart", existing) if existing else frappe.new_doc("Shop Cart")
	cart.set(field, doc.name)
	# its lines as the document has them now
	cart.set("items", [])
	for row in goods(doc):
		cart.append(
			"items",
			{"item_code": row.item_code, "qty": flt(row.qty), "rate": flt(row.rate), "line": row.name},
		)
	cart.save(ignore_permissions=True)
	return cart


def is_document_cart(cart) -> bool:
	return bool(cart and (cart.get("quotation") or cart.get("sales_invoice")))


def source(cart):
	if cart.get("quotation"):
		return frappe.get_doc("Quotation", cart.quotation)
	return frappe.get_doc("Sales Invoice", cart.sales_invoice)


def party(cart) -> str:
	return party_of(source(cart))


def base_order(doc):
	"""The document's unsaved Sales Order at its prices, as it was taxed."""
	if doc.doctype == "Quotation":
		return sd.order_from(doc)
	return sd.order_from_invoice(doc)


def order_for(cart, template: str | None):
	"""The document's unsaved Sales Order at its prices, taxed for where it goes: what the customer
	pays before shipping, duties and fees."""
	from shop.compat import get_sales_taxes

	doc = source(cart)
	order = base_order(doc)
	order.set("items", [row for row in order.items if not totals.is_charge_item(row.item_code)])
	for index, row in enumerate(order.items, 1):
		row.idx = index
		row.shop_line = row.get("quotation_item") or row.get("shop_line")
	if template != doc.taxes_and_charges:
		retax(order, doc.taxes_and_charges, template)
		order.taxes_and_charges = template
		order.set("taxes", [])
		for tax in get_sales_taxes(template) if template else []:
			order.append("taxes", tax)
	totals.calculate(order)
	return order


def retax(order, quoted: str | None, template: str | None) -> None:
	"""Prices given with a tax included in them, for an order taxed otherwise (e.g. sent abroad), lose
	that tax and take the order's own."""
	factor = (1 + totals.included_rate(template) / 100) / (1 + totals.included_rate(quoted) / 100)
	if factor == 1:
		return
	for row in order.items:
		for field in ("price_list_rate", "rate", "discount_amount"):
			row.set(field, flt(flt(row.get(field)) * factor, row.precision(field)))
	order.discount_amount = flt(flt(order.discount_amount) * factor, order.precision("discount_amount"))


def payment_methods(cart) -> list[dict]:
	"""How the document can be paid: in its currency, by gateway or bank transfer, or on account."""
	from shop.storefront.checkout import elevated
	from shop.storefront.quotes import quote_payment_methods

	with elevated():
		return quote_payment_methods(source(cart))


def needs_stock(cart) -> bool:
	return not cint(source(cart).get("shop_made_to_order"))


def summary(cart) -> dict:
	"""The document's lines as checkout shows them."""
	doc = source(cart)
	money = lambda amount: totals.money(amount, doc.currency)  # noqa: E731
	kind = _(sd.kind_of(doc))
	items = [
		{
			"item_code": row.item_code,
			"line": row.name,
			"product_name": row.item_name,
			"note": note(row),
			"qty": cint(row.qty) if flt(row.qty) == cint(row.qty) else row.qty,
			"rate": row.rate,
			"formatted_rate": money(row.rate),
			"amount": row.amount,
			"formatted_amount": money(row.amount),
			"qty_editable": 0,
		}
		for row in goods(doc)
	]
	subtotal = sum(flt(row.amount) for row in goods(doc))
	return {
		"items": items,
		"item_count": sum(flt(row.qty) for row in goods(doc)),
		"is_empty": False,
		"subtotal": subtotal,
		"formatted_subtotal": money(subtotal),
		"discount": flt(doc.discount_amount),
		"formatted_discount": money(doc.discount_amount) if flt(doc.discount_amount) else None,
		"coupon": None,
		"total": subtotal - flt(doc.discount_amount),
		"formatted_total": money(subtotal - flt(doc.discount_amount)),
		"document": {
			"name": doc.name,
			"kind": kind,
			"heading": _("Paying for {0} {1}").format(kind.lower(), doc.name),
			"note": doc.get("shop_note") or "",
			"lead_time": _("Lead time: {0}").format(doc.shop_lead_time) if doc.get("shop_lead_time") else "",
		},
	}


def note(row) -> str:
	"""What a line says beyond its name: a custom line's description, or a note staff wrote."""
	description = frappe.utils.strip_html(row.description or "").strip()
	if not description or description == row.item_name:
		return ""
	if not sd.is_custom_line(row):
		own = frappe.utils.strip_html(frappe.get_cached_value("Item", row.item_code, "description") or "")
		if description == own.strip():
			return ""
	return description


def prefill(cart) -> dict:
	"""Checkout starts with the document's customer, email, reference and address."""
	doc = source(cart)
	values = {"email": doc.contact_email or "", "full_name": doc.customer_name or ""}
	reference = doc.get("shop_customer_reference") or doc.get("po_no")
	if reference:
		values["po_no"] = reference
	address = doc.shipping_address_name or doc.customer_address
	if address:
		row = frappe.db.get_value(
			"Address",
			address,
			["address_line1", "address_line2", "city", "state", "country", "pincode", "phone"],
			as_dict=True,
		)
		values.update({key: value or "" for key, value in (row or {}).items()})
	return values


def page_summary(name: str, token: str | None, doctype: str) -> dict:
	"""A quote, estimate or invoice as its customer's page shows it, and what they can do with it."""
	from shop.storefront import orders
	from shop.storefront.checkout import elevated
	from shop.storefront.quotes import lines_html

	with elevated():
		doc = load(name, token, doctype)
		state = sd.status(doc)
		pay = can_pay(doc)
		undecided = can_take_up(doc) and state != "Accepted"
		order = sd.existing_order(doc) if doc.doctype == "Quotation" else None
		order_url = orders.order_url(order.name) if order else None
		# an invoice the customer paid at checkout: the order they placed
		if (
			doc.doctype == "Sales Invoice"
			and cint(doc.get("shop_allow_pay_now"))
			and paid_through_checkout(doc)
		):
			made = frappe.db.get_value(
				"Shop Cart", {"sales_invoice": doc.name, "status": "Converted"}, "sales_order"
			)
			order_url = orders.order_url(made) if made else None
		html = lines_html(doc)
		payment_html = invoice_payment_html(doc, state)
		pdf_url = (
			"/api/method/shop.storefront.documents.pdf?"
			+ urlencode({"doctype": doc.doctype, "name": doc.name, **({"token": token} if token else {})})
			if doc.docstatus == 1
			else None
		)
	# only a token that opened the document is put back into the page
	opened_with = token if token_matches(doc.get("shop_access_token"), token) else ""
	reference = doc.get("shop_customer_reference") or doc.get("po_no")
	dated = doc.get("valid_till") if doc.doctype == "Quotation" else doc.get("due_date")
	shows_date = dated and not (doc.doctype == "Sales Invoice" and state == "Paid")
	return {
		"name": doc.name,
		"kind": _(sd.kind_of(doc)),
		"token": opened_with,
		"status": customer_status(state, doc),
		"valid_till": (_("Valid until {0}") if doc.doctype == "Quotation" else _("Due {0}")).format(
			frappe.utils.formatdate(dated)
		)
		if shows_date
		else "",
		"lead_time": _("Lead time: {0}").format(doc.shop_lead_time) if doc.get("shop_lead_time") else None,
		"reference": _("Your reference: {0}").format(reference) if reference else None,
		"note": doc.get("shop_note") or None,
		"lines_html": html,
		"payment_html": payment_html or None,
		"pdf_url": pdf_url,
		"pay_url": checkout_url(doc, opened_with) if pay else None,
		"can_accept": "true" if undecided and not pay else None,
		"can_decline": "true" if undecided else None,
		"accepted": _("You accepted this on {0}. We'll be in touch to go ahead.").format(
			frappe.utils.formatdate(doc.shop_accepted_on)
		)
		if state == "Accepted"
		else None,
		"order_url": order_url,
	}


def invoice_payment_html(doc, state: str) -> str:
	"""On a submitted invoice: paid, or how to pay it by bank transfer."""
	if doc.doctype != "Sales Invoice" or doc.docstatus != 1:
		return ""
	esc = frappe.utils.escape_html
	if state == "Paid":
		return f'<div class="order-payment paid"><p>{esc(_("Paid. Thank you."))}</p></div>'
	account = totals.bank_account(doc.currency)
	if not account:
		return ""
	details = "".join(f"<div>{esc(line)}</div>" for line in account.details)
	amount = totals.money(doc.outstanding_amount, doc.currency)
	due = (
		f"<br>{esc(_('Due'))}: <b>{esc(frappe.utils.formatdate(doc.due_date))}</b>"
		if doc.get("due_date")
		else ""
	)
	return (
		f'<div class="order-payment bank"><h3>{esc(_("Pay by bank transfer"))}</h3>'
		f"<p>{esc(_('Amount due'))}: <b>{esc(amount)} {esc(doc.currency)}</b>{due}<br>"
		f"{esc(_('Reference'))}: <b>{esc(doc.name)}</b></p>"
		f'<div class="bank-details">{details}</div>'
		f"<p>{esc(_('Please use {0} as the reference when you pay.').format(doc.name))}</p></div>"
	)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=10, seconds=60)
def accept(name: str, token: str | None = None) -> dict:
	"""The customer accepts a quote they can't pay online; staff are told."""
	from shop.storefront.checkout import elevated

	with elevated():
		doc = load(name, token)
		if not can_take_up(doc) or can_pay(doc):
			frappe.throw(_("This can no longer be accepted. Please contact us."))
		sd.accept(doc)
	return {"message": _("Thanks. We'll be in touch to go ahead.")}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=10, seconds=60)
def decline(name: str, token: str | None = None, reason: str | None = None) -> dict:
	"""The customer turns a quote down, with why if they say."""
	from shop.storefront.checkout import elevated

	with elevated():
		doc = load(name, token)
		if not can_take_up(doc):
			frappe.throw(_("This can no longer be declined."))
		sd.decline(doc, reason)
	return {"message": _("Thanks for letting us know.")}


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=30, seconds=60)
def pdf(doctype: str, name: str, token: str | None = None) -> None:
	"""A sent quote, estimate or invoice as a PDF, for whoever holds its link or is its customer."""
	from shop.printing import pdf as document_pdf
	from shop.storefront.checkout import elevated

	with elevated():
		doc = load(name, token, doctype)
		if doc.docstatus != 1:
			raise frappe.PermissionError
		content = document_pdf(doc)
	frappe.local.response.filename = f"{name}.pdf"
	frappe.local.response.filecontent = content
	frappe.local.response.type = "pdf"
