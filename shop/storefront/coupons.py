import frappe
from frappe import _
from frappe.utils import flt, getdate, nowdate

from shop.storefront import pricing


def resolve(code: str) -> dict:
	"""Validate a coupon code and return its discount terms. Throws on any problem."""
	name = frappe.db.get_value("Coupon Code", {"coupon_code": code.strip()})
	if not name:
		frappe.throw(_("That coupon code is not valid"))
	coupon = frappe.db.get_value(
		"Coupon Code",
		name,
		["name", "coupon_code", "pricing_rule", "valid_from", "valid_upto", "maximum_use", "used"],
		as_dict=True,
	)
	today = getdate(nowdate())
	if coupon.valid_from and getdate(coupon.valid_from) > today:
		frappe.throw(_("That coupon is not active yet"))
	if coupon.valid_upto and getdate(coupon.valid_upto) < today:
		frappe.throw(_("That coupon has expired"))
	if coupon.maximum_use and coupon.used >= coupon.maximum_use:
		frappe.throw(_("That coupon has been fully redeemed"))
	rule = frappe.db.get_value(
		"Pricing Rule",
		coupon.pricing_rule,
		["disable", "min_amt"],
		as_dict=True,
	)
	if not rule or rule.disable:
		frappe.throw(_("That coupon code is not valid"))
	return frappe._dict(name=coupon.name, code=coupon.coupon_code, min_amt=flt(rule.min_amt))


def not_usable_by(coupon_name: str, customer: str | None, customer_group: str | None) -> str | None:
	"""Why this customer can't use the coupon, or None when they can: a coupon for one customer is
	theirs alone; others are for retail customers unless the store lets trade accounts use them."""
	rule = frappe.db.get_value("Coupon Code", coupon_name, "pricing_rule")
	for_whom = (
		frappe.db.get_value("Pricing Rule", rule, ["applicable_for", "customer"], as_dict=True)
		if rule
		else None
	)
	if for_whom and for_whom.applicable_for == "Customer":
		if not customer:
			return _("Sign in to use this code")
		return None if customer == for_whom.customer else _("This code isn't for your account")
	if not for_customer_group(coupon_name, customer_group):
		return _("Coupons are for retail orders: your trade prices apply instead")
	return None


def for_customer_group(coupon_name: str, customer_group: str | None) -> bool:
	"""Coupons are for retail customers, unless the store lets trade accounts use them or the
	coupon's Pricing Rule names who it is for."""
	rule = frappe.db.get_value("Coupon Code", coupon_name, "pricing_rule")
	if not rule or frappe.db.get_value("Pricing Rule", rule, "applicable_for"):
		return True
	if frappe.get_cached_doc("Shop Settings").get("trade_coupons"):
		return True
	from shop.api.trade import is_trade_group

	return not is_trade_group(customer_group)


def check_minimum(coupon: dict, subtotal: float) -> None:
	"""Say how much more to add when the coupon's Pricing Rule has a minimum amount."""
	if coupon.min_amt and subtotal < coupon.min_amt:
		frappe.throw(
			_("This coupon is for orders of {0} or more: add {1} more to use it").format(
				pricing.display_amount(coupon.min_amt), pricing.display_amount(coupon.min_amt - subtotal)
			)
		)
