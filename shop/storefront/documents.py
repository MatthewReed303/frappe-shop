"""A customer taking up a quote or estimate staff sent them: accepting or declining it, or paying for
it at checkout, where they choose its shipping and how to pay.

A document paid at checkout has a cart of its own, which only its link opens: the shopper's cart
is left as it is. The order is the quotation's, at its prices, with the shipping, duties and fees
checkout adds."""

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import cint, flt

from shop import sales_documents as sd
from shop.routes import store_url, token_matches
from shop.storefront import totals


def load(name: str, token: str | None):
	"""The quotation, for whoever holds its link or is signed in as its customer."""
	from shop.storefront.orders import session_customers

	if not name or not frappe.db.exists("Quotation", name):
		raise frappe.PermissionError
	doc = frappe.get_doc("Quotation", name)
	if token_matches(doc.get("shop_access_token"), token) or doc.party_name in session_customers():
		return doc
	raise frappe.PermissionError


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
}


def customer_status(state: str) -> str:
	return _(CUSTOMER_STATUS.get(state, state))


def can_take_up(doc) -> bool:
	return doc.docstatus == 1 and sd.status(doc) in ("Sent", "Accepted")


def can_pay(doc) -> bool:
	return can_take_up(doc) and bool(cint(doc.get("shop_allow_pay_now")))


def goods(doc) -> list:
	"""The document's lines the customer pays for as quoted: what it sells, not the shipping, duties or
	fees, which checkout works out."""
	return [row for row in doc.items if not totals.is_charge_item(row.item_code)]


def checkout_url(doc) -> str:
	return store_url(f"checkout?quote={doc.name}&token={doc.shop_access_token}")


def checkout_cart(name: str, token: str | None):
	"""The cart a quotation is paid with: its lines at its prices, made the first time it is opened."""
	from shop.storefront.checkout import elevated

	with elevated():
		doc = load(name, token)
		if not can_pay(doc):
			frappe.throw(_("{0} can't be paid online. Please contact us.").format(doc.name))
		existing = frappe.db.get_value("Shop Cart", {"quotation": doc.name, "status": "Active"})
		if existing:
			return frappe.get_doc("Shop Cart", existing)
		cart = frappe.new_doc("Shop Cart")
		cart.quotation = doc.name
		for row in goods(doc):
			cart.append(
				"items",
				{"item_code": row.item_code, "qty": flt(row.qty), "rate": flt(row.rate), "line": row.name},
			)
		cart.insert(ignore_permissions=True)
		return cart


def source(cart):
	return frappe.get_doc("Quotation", cart.quotation)


def party(cart) -> str:
	return source(cart).party_name


def order_for(cart, template: str | None):
	"""The quotation's unsaved Sales Order at its prices, taxed for where it goes: what the customer
	pays before shipping, duties and fees."""
	from shop.compat import get_sales_taxes

	doc = source(cart)
	order = sd.order_from(doc)
	order.set("items", [row for row in order.items if not totals.is_charge_item(row.item_code)])
	for index, row in enumerate(order.items, 1):
		row.idx = index
		row.shop_line = row.quotation_item
	if template != doc.taxes_and_charges:
		retax(order, doc.taxes_and_charges, template)
		order.taxes_and_charges = template
		order.set("taxes", [])
		for tax in get_sales_taxes(template) if template else []:
			order.append("taxes", tax)
	order.flags.shop_document_order = True
	totals.calculate(order)
	return order


def retax(order, quoted: str | None, template: str | None) -> None:
	"""Prices quoted with a tax included in them, for an order taxed otherwise (e.g. sent abroad), lose
	that tax and take the order's own."""
	factor = (1 + totals.included_rate(template) / 100) / (1 + totals.included_rate(quoted) / 100)
	if factor == 1:
		return
	for row in order.items:
		for field in ("price_list_rate", "rate", "discount_amount"):
			row.set(field, flt(flt(row.get(field)) * factor, row.precision(field)))


def payment_methods(cart) -> list[dict]:
	"""How the quotation can be paid: in its currency, by gateway or bank transfer, or on account."""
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
			"kind": _(sd.kind_of(doc)),
			"heading": _("Paying for {0} {1}").format(_(sd.kind_of(doc)).lower(), doc.name),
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
	"""Checkout starts with the document's customer, email and address."""
	doc = source(cart)
	values = {"email": doc.contact_email or "", "full_name": doc.customer_name or ""}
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
