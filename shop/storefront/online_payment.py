"""Card and PayPal checkout: the shopper pays for their cart first, and the order is made once the
gateway says the payment succeeded. Going back from the payment page leaves the cart as it was.

The payment is taken against a Shop Checkout (paid by link, like a Payment Request), which keeps
the order the shopper was quoted. When the payment succeeds, whether the shopper comes back or the
gateway's webhook says so first, the order, its Payment Entry and the confirmation are made once.
"""

import json

import frappe
from frappe import _
from frappe.utils import add_days, now_datetime, nowdate

from shop.routes import store_url
from shop.storefront import checkout, payment, pricing, totals

AUTHORIZED_STATUSES = ("Authorized", "Verified", "Completed")
# flags totals.compute sets on the order, which keep its prices when it is saved
ORDER_FLAGS = ("shop_split_lines", "shop_coupon_rates", "shop_export")
QUOTE_FIELDS = ("address", "payment_method", "shipping", "shippings", "total", "currency")
# unpaid checkouts are removed after this many days
KEEP_DAYS = 2


def start(cart, order_quote, customer: dict, details: dict) -> str:
	"""A Shop Checkout for the quoted order, and where the shopper pays it."""
	gateway = (totals.gateway_row(order_quote.payment_method) or frappe._dict()).payment_gateway
	account = totals.gateway_account(gateway, order_quote.currency) if gateway else None
	if not account or account.currency != order_quote.currency:
		frappe.throw(_("This order can't be paid online in {0}.").format(order_quote.currency))
	abandon(cart.name)
	shopper = pricing.shopper()
	doc = frappe.get_doc(
		{
			"doctype": "Shop Checkout",
			"cart": cart.name,
			"user": shopper,
			"status": "Pending",
			"payment_gateway": gateway,
			"currency": order_quote.currency,
			"grand_total": order_quote.total,
			"email_to": customer["email"].strip().lower(),
			"payer_name": customer.get("full_name") or customer.get("name") or "",
			"details": json.dumps(dict(details, buying_for=pricing.session_customer()), default=str),
			"quote": json.dumps(snapshot(order_quote), default=str),
		}
	)
	doc.insert(ignore_permissions=True)
	doc.submit()
	return payment_url(doc)


def payment_url(doc) -> str:
	controller = payment.gateway_controller(doc.payment_gateway)
	store = frappe.get_cached_doc("Shop Settings").get("store_name") or frappe.defaults.get_global_default(
		"company"
	)
	return controller.get_payment_url(
		amount=doc.grand_total,
		title=store,
		description=_("Order from {0}").format(store),
		reference_doctype=doc.doctype,
		reference_docname=doc.name,
		payer_email=doc.email_to,
		payer_name=doc.payer_name,
		order_id=doc.name,
		currency=doc.currency,
		payment_gateway=doc.payment_gateway,
	)


def snapshot(order_quote) -> dict:
	order = order_quote.order
	return {
		"order": order.as_dict(convert_dates_to_str=True),
		"flags": {flag: order.flags.get(flag) for flag in ORDER_FLAGS},
		**{field: order_quote.get(field) for field in QUOTE_FIELDS},
	}


def restore(quote: str) -> frappe._dict:
	data = json.loads(quote)
	order = frappe.get_doc(data["order"])
	for flag, value in (data.get("flags") or {}).items():
		order.flags[flag] = value
	restored = frappe._dict({field: data.get(field) for field in QUOTE_FIELDS}, order=order)
	restored.address = frappe._dict(restored.address or {})
	restored.shipping = frappe._dict(restored.shipping) if restored.shipping else None
	restored.shippings = [frappe._dict(row) for row in restored.shippings or []]
	return restored


def abandon(cart: str) -> None:
	"""The shopper started paying again: earlier unpaid checkouts of the cart can't be paid any more."""
	for name in frappe.get_all(
		"Shop Checkout", {"cart": cart, "status": "Pending", "docstatus": 1}, pluck="name"
	):
		doc = frappe.get_doc("Shop Checkout", name)
		doc.flags.ignore_permissions = True
		doc.status = "Abandoned"
		doc.cancel()
		cancel_open_payment(doc)


def cancel_open_payment(doc) -> None:
	"""Close the card payment Stripe holds open for a checkout, so an old pay page can't take it."""
	try:
		from payments.payment_gateways.doctype.stripe_settings.stripe_settings import cancel_open_intent
	except ImportError:
		return
	try:
		cancel_open_intent(doc)
	except Exception:
		frappe.log_error(
			title="Shop checkout: open card payment not cancelled",
			reference_doctype=doc.doctype,
			reference_name=doc.name,
		)


def paid(name: str, status: str | None = None) -> str | None:
	"""The gateway took the payment: make the quoted order, record the payment against it and send
	the confirmation, once. Returns where the shopper goes next."""
	if status not in AUTHORIZED_STATUSES:
		return None
	# the shopper's return and the webhook can report one payment at the same moment
	frappe.db.get_value("Shop Checkout", name, "name", for_update=True)
	doc = frappe.get_doc("Shop Checkout", name)
	if doc.status == "Paid":
		return confirmation_url(doc)
	cart = frappe.get_doc("Shop Cart", doc.cart) if frappe.db.exists("Shop Cart", doc.cart) else None
	if (
		doc.docstatus != 1
		or not cart
		or frappe.db.get_value("Shop Cart", cart.name, "status", for_update=True) != "Active"
	):
		return not_ordered(doc, _("The cart was ordered or changed before this payment arrived."))
	outer = getattr(frappe.local, "shop_shopper", None)
	frappe.local.shop_shopper = doc.user or "Guest"
	details = json.loads(doc.details or "{}")
	buying_for = details.pop("buying_for", None)
	if buying_for:
		pricing.request_cache("shop_session_customer")[frappe.local.shop_shopper] = buying_for
	frappe.db.savepoint("shop_checkout_paid")
	try:
		with checkout.elevated():
			sales_order, url = checkout.make_order(cart, restore(doc.quote), **details)
			doc.db_set("sales_order", sales_order.name)
			record_payment(sales_order, doc)
			doc.db_set("status", "Paid")
			checkout.queue_confirmation_email(sales_order, sales_order.contact_email, url)
			checkout.notify_staff(sales_order)
	except Exception:
		frappe.db.rollback(save_point="shop_checkout_paid")
		return not_ordered(doc, frappe.get_traceback())
	finally:
		frappe.local.shop_shopper = outer
		frappe.local.shop_session_customer = None
	return url


def record_payment(sales_order, doc) -> None:
	"""ERPNext's Payment Entry for what the gateway took, into the gateway's account. Its submit
	invoices the order and hands it on (payment.on_payment_entry)."""
	account = totals.gateway_account(doc.payment_gateway, doc.currency)
	entry, _rate = payment.payment_entry_for(sales_order, account.payment_account if account else None)
	entry.reference_no = doc.name
	entry.reference_date = nowdate()
	entry.flags.ignore_permissions = True
	entry.insert(ignore_permissions=True)
	entry.submit()


def confirmation_url(doc) -> str | None:
	if not doc.sales_order:
		return None
	token = frappe.db.get_value("Shop Cart", doc.cart, "token")
	return store_url(f"order-confirmation/{doc.sales_order}?token={token}")


def not_ordered(doc, reason: str) -> None:
	"""The money came, but no order could be made for it: staff refund it or make the order."""
	from shop.storefront.accounts import staff_emails

	doc.db_set({"status": "Failed", "error": reason[-2000:]})
	subject = _("Payment received without an order: {0}").format(doc.name)
	message = _(
		"{0} paid {1} by {2}, but no order was made: {3} Refund the payment, or make the order in ERPNext. Details are on Shop Checkout {4}."
	).format(
		doc.email_to,
		totals.money(doc.grand_total, doc.currency),
		doc.payment_gateway,
		reason.strip().splitlines()[-1] if reason else "",
		doc.name,
	)
	frappe.log_error(
		title=subject,
		message=f"{message}\n\n{reason}",
		reference_doctype=doc.doctype,
		reference_name=doc.name,
	)
	recipients = staff_emails()
	if recipients:
		frappe.sendmail(recipients=recipients, subject=subject, message=message)
	return None


def remove_unpaid() -> None:
	"""Daily: checkouts never paid are removed after a while. Failed ones stay for staff."""
	before = add_days(now_datetime(), -KEEP_DAYS)
	for name in frappe.get_all(
		"Shop Checkout",
		{"status": ["in", ["Pending", "Abandoned"]], "creation": ["<", before]},
		pluck="name",
	):
		doc = frappe.get_doc("Shop Checkout", name)
		doc.flags.ignore_permissions = True
		if doc.docstatus == 1:
			doc.cancel()
			cancel_open_payment(doc)
		frappe.delete_doc("Shop Checkout", name, ignore_permissions=True, force=True)


def checkout_of(order_name: str):
	"""The paid Shop Checkout an order was made from, if it was paid at checkout."""
	name = frappe.db.get_value("Shop Checkout", {"sales_order": order_name, "status": "Paid"}, "name")
	return frappe.get_doc("Shop Checkout", name) if name else None
