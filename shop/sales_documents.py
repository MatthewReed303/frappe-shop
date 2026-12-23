"""Quotes, estimates and invoices staff make for a customer in the store's admin.

A quote or an estimate is an ERPNext Quotation (an estimate is printed under the "Estimate" Print
Heading), an invoice is a Sales Invoice. Products are priced as the store prices them for that
customer; staff may set a line's price or discount and add lines that aren't products (the Shop
Settings' custom line item, under its own name). A document is saved with Ignore Pricing Rule, so
the prices it was given stay on it and on the order and invoice made from it."""

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, nowdate

from shop.install import ESTIMATE_HEADING
from shop.storefront import pricing, totals

QUOTE = "Quote"
ESTIMATE = "Estimate"
INVOICE = "Invoice"
KINDS = (QUOTE, ESTIMATE, INVOICE)

LINE_FIELDS = ("item_code", "item_name", "description", "qty", "rate", "discount_percentage")
# what a draft takes from the document built again with its new lines
HEADER_FIELDS = (
	"party_name",
	"customer",
	"customer_name",
	"customer_group",
	"customer_address",
	"shipping_address_name",
	"currency",
	"conversion_rate",
	"selling_price_list",
	"price_list_currency",
	"plc_conversion_rate",
	"taxes_and_charges",
	"apply_discount_on",
	"additional_discount_percentage",
	"discount_amount",
	"valid_till",
	"due_date",
	"select_print_heading",
	"ignore_pricing_rule",
)
CHILD_SKIP = ("name", "idx", "parent", "parentfield", "parenttype", "doctype", *frappe.model.default_fields)


def doctype_of(kind: str) -> str:
	if kind not in KINDS:
		frappe.throw(_("Unknown document type {0}").format(kind))
	return "Sales Invoice" if kind == INVOICE else "Quotation"


def kind_of(doc) -> str:
	if doc.doctype == "Sales Invoice":
		return INVOICE
	return ESTIMATE if doc.get("select_print_heading") == ESTIMATE_HEADING else QUOTE


def custom_line_item() -> str | None:
	return frappe.get_cached_doc("Shop Settings").get("quote_line_item")


def is_custom_line(row) -> bool:
	return bool(row.get("item_code")) and row.get("item_code") == custom_line_item()


def customer_address(customer: str, address: str | None = None) -> frappe._dict | None:
	"""The address the document is for: the one chosen, else the customer's shipping address,
	else any of theirs."""
	if address:
		return frappe._dict(frappe.db.get_value("Address", address, ["name", "country"], as_dict=True) or {})
	linked = frappe.get_all(
		"Dynamic Link",
		filters={"parenttype": "Address", "link_doctype": "Customer", "link_name": customer},
		pluck="parent",
	)
	if not linked:
		return None
	return frappe.db.get_value(
		"Address",
		{"name": ["in", linked], "disabled": 0},
		["name", "country"],
		as_dict=True,
		order_by="is_shipping_address desc, is_primary_address desc, modified desc",
	)


def build(kind: str, customer: str, lines: list[dict], details: dict | None = None):
	"""An unsaved document for the customer with these lines, priced and totalled by ERPNext.

	A line without a rate is priced as the store prices it for the customer; a line with one keeps
	it. A custom line is always given its rate."""
	details = frappe._dict(details or {})
	if not customer or not frappe.db.exists("Customer", customer):
		frappe.throw(_("Choose the customer"))
	s = totals.settings()
	address = customer_address(customer, details.get("address"))
	template = totals.tax_template_for(address, customer=customer)
	doc = frappe.new_doc(doctype_of(kind))
	common = {
		"company": s.company,
		"currency": s.currency,
		"conversion_rate": totals.exchange_rate(s.currency, totals.company_currency()),
		"selling_price_list": pricing.customer_price_list(customer),
		"customer_group": pricing.customer_group(customer),
		"customer_address": address.name if address else None,
		"shipping_address_name": address.name if address else None,
	}
	if doc.doctype == "Quotation":
		doc.update(
			{
				"quotation_to": "Customer",
				"party_name": customer,
				"order_type": "Sales",
				"transaction_date": nowdate(),
				"valid_till": details.get("valid_till")
				or add_days(nowdate(), cint(s.get("quote_valid_days")) or 30),
				"select_print_heading": ESTIMATE_HEADING if kind == ESTIMATE else None,
				**common,
			}
		)
	else:
		doc.update({"customer": customer, "posting_date": nowdate(), "set_posting_time": 1, **common})
		if details.get("due_date"):
			doc.due_date = details.due_date
	wanted = []
	for line in lines:
		line = frappe._dict({key: line.get(key) for key in LINE_FIELDS})
		if not line.item_code or flt(line.qty) <= 0:
			continue
		row = doc.append(
			"items",
			{
				"item_code": line.item_code,
				"qty": flt(line.qty),
				"uom": frappe.get_cached_value("Item", line.item_code, "stock_uom"),
				"conversion_factor": 1,
			},
		)
		if is_custom_line(line):
			if not (line.item_name or "").strip():
				frappe.throw(_("Give each custom line a name"))
			row.item_name = line.item_name.strip()[:140]
			row.description = (line.description or "").strip() or row.item_name
		elif (line.description or "").strip():
			row.description = line.description.strip()
		wanted.append((row, line))
	if not doc.items:
		frappe.throw(_("Add at least one line"))
	if template:
		from shop.compat import get_sales_taxes

		doc.taxes_and_charges = template
		for tax in get_sales_taxes(template):
			doc.append("taxes", tax)
	doc.set_missing_values(for_validate=True)
	from erpnext.accounts.doctype.pricing_rule.utils import apply_pricing_rule_on_transaction

	totals.calculate(doc)
	apply_pricing_rule_on_transaction(doc)
	totals.remove_included_tax(doc, template)
	for row, line in wanted:
		if is_custom_line(line):
			set_rate(row, flt(line.rate), custom=True)
		elif line.get("rate") is not None and line.rate != "":
			set_rate(row, flt(line.rate))
		elif line.get("discount_percentage") not in (None, ""):
			set_rate(row, flt(row.price_list_rate) * (1 - flt(line.discount_percentage) / 100))
	discount = flt(details.get("discount_percentage"))
	if discount:
		doc.apply_discount_on = "Net Total"
		doc.additional_discount_percentage = discount
	freeze(doc)
	totals.calculate(doc)
	return doc


def set_rate(row, rate: float, custom: bool = False) -> None:
	"""The line's price as staff gave it, off its list price by an amount, as ERPNext keeps a typed
	rate."""
	if custom or not flt(row.price_list_rate):
		row.price_list_rate = rate
	row.rate = flt(rate, row.precision("rate"))
	row.discount_percentage = 0
	row.discount_amount = max(flt(row.price_list_rate) - row.rate, 0)
	row.margin_type = None
	row.margin_rate_or_amount = 0
	row.pricing_rules = ""


def discount_off(row) -> float:
	"""How far below its list price the line is sold, in percent."""
	if not flt(row.price_list_rate):
		return 0.0
	return max(flt((1 - flt(row.rate) / flt(row.price_list_rate)) * 100, 2), 0.0)


def freeze(doc) -> None:
	"""The prices stay as given: ERPNext doesn't price the document, or what is made from it, again."""
	doc.ignore_pricing_rule = 1
	doc.set("pricing_rules", [])
	for row in doc.items:
		row.pricing_rules = ""


def set_details(doc, details: dict) -> None:
	"""What staff tell the customer, and how the customer may take the document up."""
	details = frappe._dict(details)
	doc.shop_note = (details.get("note") or "").strip() or None
	doc.shop_lead_time = (details.get("lead_time") or "").strip()[:140] or None
	reference = (details.get("customer_reference") or "").strip()[:140] or None
	if doc.doctype == "Quotation":
		doc.shop_customer_reference = reference
	else:
		doc.po_no = reference
	doc.shop_allow_pay_now = 1 if cint(details.get("pay_now", 1)) else 0
	doc.shop_made_to_order = 1 if cint(details.get("made_to_order")) else 0
	if details.get("contact_email"):
		frappe.utils.validate_email_address(details.contact_email, throw=True)
		doc.contact_email = details.contact_email.strip().lower()
	doc.tc_name = details.get("terms_template") or doc.get("tc_name")
	if details.get("terms") is not None:
		doc.terms = details.terms
	elif doc.tc_name and not doc.get("terms"):
		from erpnext.setup.doctype.terms_and_conditions.terms_and_conditions import get_terms_and_conditions

		doc.terms = get_terms_and_conditions(doc.tc_name, doc.as_dict())


def save(kind: str, customer: str, lines: list[dict], details: dict, name: str | None = None):
	"""Saves the draft document with these lines and details: a new one, or the draft named."""
	fresh = build(kind, customer, lines, details)
	if name:
		doc = frappe.get_doc(doctype_of(kind), name)
		doc.check_permission("write")
		if doc.docstatus != 0:
			frappe.throw(_("{0} has been sent and can't be changed").format(name))
		if kind_of(doc) != kind and doctype_of(kind_of(doc)) != doctype_of(kind):
			frappe.throw(_("{0} is not a {1}").format(name, _(kind).lower()))
		doc.update({field: fresh.get(field) for field in HEADER_FIELDS if doc.meta.has_field(field)})
		for table in ("items", "taxes"):
			doc.set(table, [])
			for row in fresh.get(table):
				doc.append(table, {k: v for k, v in row.as_dict().items() if k not in CHILD_SKIP})
	else:
		doc = fresh
	set_details(doc, details)
	if not doc.get("shop_access_token"):
		doc.shop_access_token = frappe.generate_hash(length=32)
	freeze(doc)
	doc.save() if name else doc.insert()
	return doc


def is_expired(doc) -> bool:
	return bool(doc.get("valid_till") and getdate(doc.valid_till) < getdate(nowdate()))


def status(doc) -> str:
	"""Where the document stands, as staff and the customer see it."""
	if doc.docstatus == 2:
		return "Cancelled"
	if doc.doctype == "Sales Invoice":
		if doc.docstatus == 0:
			return "Sent" if doc.get("shop_sent_on") else "Draft"
		return {"Partly Paid": "Partly Paid", "Paid": "Paid", "Overdue": "Overdue"}.get(doc.status, "Unpaid")
	if doc.docstatus == 0:
		return "Draft"
	if doc.status in ("Ordered", "Partially Ordered"):
		return "Ordered"
	if doc.status == "Lost":
		from shop.install import QUOTE_DECLINED

		declined = any(row.lost_reason == QUOTE_DECLINED for row in doc.get("lost_reasons") or [])
		return "Declined" if declined else "Lost"
	if doc.get("shop_accepted_on"):
		return "Accepted"
	return "Expired" if is_expired(doc) else "Sent"


def document_url(doc) -> str:
	"""The private link the customer opens the document with."""
	from shop.routes import store_url

	if not doc.get("shop_access_token"):
		doc.db_set("shop_access_token", frappe.generate_hash(length=32))
	page = "invoice" if doc.doctype == "Sales Invoice" else "quote"
	return frappe.utils.get_url(store_url(f"{page}/{doc.name}?token={doc.shop_access_token}"))


def send(doc) -> str:
	"""Emails the customer their link. A quotation is submitted; an invoice the customer pays online
	stays a draft until they choose its shipping and pay, any other is submitted."""
	from shop.storefront import emails

	if not doc.get("contact_email"):
		frappe.throw(_("Add the customer's email first"))
	if doc.docstatus == 2:
		frappe.throw(_("{0} is cancelled").format(doc.name))
	kind = kind_of(doc)
	if doc.docstatus == 0 and (doc.doctype == "Quotation" or not doc.get("shop_allow_pay_now")):
		doc.submit()
	doc.db_set("shop_sent_on", frappe.utils.now_datetime())
	link = document_url(doc)
	if doc.doctype == "Quotation":
		emails.send(
			"estimate_ready" if kind == ESTIMATE else "quote_ready",
			doc.contact_email,
			doc,
			quote_url=link,
			valid_till=frappe.utils.formatdate(doc.valid_till),
		)
	else:
		pay_now = doc.docstatus == 0
		emails.send(
			"invoice_ready",
			doc.contact_email,
			doc,
			invoice_url=link,
			link_label=_("Choose shipping and pay") if pay_now else _("View the invoice"),
			total=totals.money(totals.order_total(doc), doc.currency),
			payment_html="" if pay_now else bank_details_html(doc),
		)
	doc.add_comment("Info", _("{0} emailed to {1}.").format(_(kind), doc.contact_email))
	return link


def bank_details_html(doc) -> str:
	"""How to pay the invoice by bank transfer: the store's account in its currency, with the invoice
	number as the reference."""
	account = totals.bank_account(doc.currency)
	if not account:
		return ""
	esc = frappe.utils.escape_html
	details = "".join(f"<div>{esc(line)}</div>" for line in account.details)
	amount = totals.money(flt(doc.get("outstanding_amount")) or totals.order_total(doc), doc.currency)
	return (
		'<div style="border:1px solid #ddd;border-radius:6px;padding:14px;margin:16px 0">'
		f'<p style="margin:0 0 8px;font-weight:bold">{esc(_("Pay by bank transfer"))}</p>'
		f'<p style="margin:0 0 8px">{esc(_("Amount"))}: <b>{esc(amount)}</b> ({esc(doc.currency)})<br>'
		f"{esc(_('Reference'))}: <b>{esc(doc.name)}</b></p>{details}</div>"
	)


def accept(doc) -> None:
	"""The customer takes up the quotation without paying online; staff are told."""
	from shop.storefront import emails
	from shop.storefront.accounts import staff_emails

	if doc.get("shop_accepted_on"):
		return
	doc.db_set("shop_accepted_on", frappe.utils.now_datetime())
	doc.add_comment("Info", _("Accepted by the customer."))
	emails.send(
		"quote_accepted_staff",
		staff_emails(),
		doc,
		kind=_(kind_of(doc)).lower(),
		total=totals.money(totals.order_total(doc), doc.currency),
		admin_url=admin_url(doc),
	)


def decline(doc, reason: str | None = None) -> None:
	"""The customer turns the quotation down: ERPNext marks it Lost, and staff are told."""
	from shop.install import QUOTE_DECLINED
	from shop.storefront import emails
	from shop.storefront.accounts import staff_emails

	reason = frappe.utils.strip_html(reason or "").strip()[:1000]
	doc.flags.ignore_permissions = True
	frappe.flags.ignore_permissions = True
	try:
		doc.declare_enquiry_lost([{"lost_reason": QUOTE_DECLINED}], [], reason or None)
	finally:
		frappe.flags.ignore_permissions = False
	emails.send(
		"quote_declined_staff",
		staff_emails(),
		doc,
		kind=_(kind_of(doc)).lower(),
		total=totals.money(totals.order_total(doc), doc.currency),
		reason=reason,
		admin_url=admin_url(doc),
	)


def admin_url(doc) -> str:
	return frappe.utils.get_url(f"/shop/documents/{doc.doctype.lower().replace(' ', '-')}/{doc.name}")


def existing_order(quotation):
	name = frappe.db.get_value(
		"Sales Order Item", {"prevdoc_docname": quotation.name, "docstatus": 1}, "parent"
	)
	return frappe.get_doc("Sales Order", name) if name else None


def order_from(quotation):
	"""An unsaved Sales Order for the quotation at its prices, with the customer's reference."""
	from erpnext.selling.doctype.quotation.quotation import make_sales_order

	if quotation.docstatus != 1 or status(quotation) in ("Ordered", "Declined", "Lost", "Cancelled"):
		frappe.throw(_("{0} can't be made into an order").format(quotation.name))
	order = make_sales_order(quotation.name)
	keep_quoted_prices(order, quotation)
	order.delivery_date = add_days(nowdate(), cint(totals.settings().get("delivery_days")))
	for row in order.items:
		row.delivery_date = order.delivery_date
	order.po_no = quotation.get("shop_customer_reference") or order.get("po_no")
	order.contact_email = quotation.contact_email
	order.shop_access_token = frappe.generate_hash(length=32)
	freeze(order)
	return order


QUOTED_PRICE_FIELDS = (
	"price_list_rate",
	"discount_percentage",
	"discount_amount",
	"margin_type",
	"margin_rate_or_amount",
	"rate",
)


def keep_quoted_prices(order, quotation) -> None:
	"""Each line at the price it was quoted, whatever the store's prices and rules are now: ERPNext
	prices a Sales Order made from a quotation again."""
	quoted = {row.name: row for row in quotation.items}
	for row in order.items:
		source = quoted.get(row.get("quotation_item"))
		if source:
			row.update({field: source.get(field) for field in QUOTED_PRICE_FIELDS})
	order.additional_discount_percentage = quotation.additional_discount_percentage
	order.discount_amount = quotation.discount_amount
	freeze(order)
	totals.calculate(order)


def invoice_from(order, quotation=None):
	"""An unsaved invoice for a submitted Sales Order, with what the quotation told the customer."""
	from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice

	invoice = make_sales_invoice(order.name)
	invoice.contact_email = order.contact_email
	source = quotation or frappe._dict()
	invoice.shop_note = source.get("shop_note")
	invoice.shop_lead_time = source.get("shop_lead_time")
	invoice.shop_made_to_order = cint(source.get("shop_made_to_order"))
	invoice.shop_allow_pay_now = 0
	invoice.shop_access_token = frappe.generate_hash(length=32)
	return invoice
