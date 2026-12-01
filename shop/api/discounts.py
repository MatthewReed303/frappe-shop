import frappe
from frappe import _
from frappe.utils import cint, flt

from shop.api import only_managers
from shop.storefront import pricing

RULE_PREFIX = "Shop coupon"
# what a coupon is for: a percentage off every product, or off the products of some Item Groups or
# some products (as ERPNext item rules, so a product's Max Discount holds); an amount comes off the
# whole order
WHOLE_ORDER, ITEM_GROUPS, PRODUCTS = "Whole order", "Item Groups", "Products"
# above every rate the Shop admin sets, so ERPNext prices a line with the coupon; the store then
# keeps whichever of that and the line's other price is lower
COUPON_PRIORITY = 20


@frappe.whitelist()
def get_coupons() -> list[dict]:
	only_managers()
	coupons = frappe.get_all(
		"Coupon Code",
		fields=[
			"name",
			"coupon_name",
			"coupon_code",
			"pricing_rule",
			"used",
			"maximum_use",
			"valid_from",
			"valid_upto",
		],
		order_by="creation desc",
	)
	rules = rule_map([coupon.pricing_rule for coupon in coupons if coupon.pricing_rule])
	targets = rule_targets(list(rules))
	for coupon in coupons:
		rule = rules.get(coupon.pricing_rule, {})
		coupon.update(applies_to(rule, targets.get(coupon.pricing_rule, {})))
		coupon["discount_type"] = (
			"Amount" if rule.get("rate_or_discount") == "Discount Amount" else "Percentage"
		)
		coupon["value"] = (
			rule.get("discount_amount")
			if coupon["discount_type"] == "Amount"
			else rule.get("discount_percentage")
		)
		coupon["discount_percentage"] = rule.get("discount_percentage")
		coupon["discount_amount"] = rule.get("discount_amount")
		coupon["min_amt"] = rule.get("min_amt")
		coupon["enabled"] = not rule.get("disable")
		# a coupon for one customer only
		customer = rule.get("customer") if rule.get("applicable_for") == "Customer" else None
		coupon["customer"] = customer
		coupon["customer_name"] = (
			frappe.db.get_value("Customer", customer, "customer_name") if customer else None
		)
		coupon["value_label"] = value_label(rule)
	return coupons


def rule_map(names: list[str]) -> dict:
	if not names:
		return {}
	rows = frappe.get_all(
		"Pricing Rule",
		filters={"name": ["in", names]},
		fields=[
			"name",
			"apply_on",
			"rate_or_discount",
			"discount_percentage",
			"discount_amount",
			"min_amt",
			"disable",
			"applicable_for",
			"customer",
		],
	)
	return {row.name: row for row in rows}


def rule_targets(names: list[str]) -> dict:
	"""Each rule's Item Groups and item codes."""
	targets: dict[str, dict] = {}
	for doctype, field in (
		("Pricing Rule Item Group", "item_group"),
		("Pricing Rule Item Code", "item_code"),
	):
		for row in frappe.get_all(
			doctype,
			filters={"parent": ["in", names or [""]], "parenttype": "Pricing Rule"},
			fields=["parent", field],
		):
			targets.setdefault(row.parent, {}).setdefault(field, []).append(row[field])
	return targets


def applies_to(rule: dict, targets: dict) -> dict:
	groups, items = targets.get("item_group") or [], targets.get("item_code") or []
	if rule.get("apply_on") == "Item Code":
		names = dict(
			frappe.get_all(
				"Shop Product",
				filters={"item": ["in", items or [""]]},
				fields=["item", "product_name"],
				as_list=True,
			)
		)
		return {
			"applies_to": PRODUCTS,
			"item_groups": [],
			"items": [{"value": i, "label": names.get(i) or i} for i in items],
		}
	if rule.get("apply_on") == "Item Group" and groups != [root_group()]:
		return {"applies_to": ITEM_GROUPS, "item_groups": groups, "items": []}
	return {"applies_to": WHOLE_ORDER, "item_groups": [], "items": []}


def root_group() -> str:
	from frappe.utils.nestedset import get_root_of

	return get_root_of("Item Group")


def value_label(rule: dict) -> str:
	if not rule:
		return ""
	if rule.get("rate_or_discount") == "Discount Percentage":
		return f"{flt(rule.get('discount_percentage')):g}% off"
	return f"{pricing.format_amount(flt(rule.get('discount_amount')))} off"


@frappe.whitelist(methods=["POST"])
def save_coupon(payload: dict) -> None:
	only_managers()
	code = (payload.get("coupon_code") or "").strip().upper()
	if not code:
		frappe.throw(_("Coupon code is required"))
	existing = payload.get("name") or frappe.db.exists("Coupon Code", {"coupon_code": code})
	coupon = frappe.get_doc("Coupon Code", existing) if existing else frappe.new_doc("Coupon Code")
	rule = save_rule(payload, coupon.pricing_rule if existing else None, code)
	coupon.coupon_name = payload.get("coupon_name") or code
	coupon.coupon_type = "Promotional"
	coupon.coupon_code = code
	coupon.pricing_rule = rule
	coupon.valid_from = payload.get("valid_from") or None
	coupon.valid_upto = payload.get("valid_upto") or None
	coupon.maximum_use = cint(payload.get("maximum_use"))
	coupon.save(ignore_permissions=True) if existing else coupon.insert(ignore_permissions=True)


def set_targets(rule, scope: str, amount: bool, payload: dict) -> None:
	"""An amount comes off the whole order; a percentage is an item rule on what it is for, its
	minimum spend counted over those products together."""
	rule.set("item_groups", [])
	rule.set("items", [])
	if amount:
		if scope != WHOLE_ORDER:
			frappe.throw(
				_("An amount off is for the whole order. Use a percentage for Item Groups or products.")
			)
		rule.apply_on = "Transaction"
		rule.has_priority, rule.priority, rule.mixed_conditions = 0, None, 0
		return
	if scope == PRODUCTS:
		items = [code for code in payload.get("items") or [] if frappe.db.exists("Item", code)]
		if not items:
			frappe.throw(_("Choose the products the coupon is for"))
		rule.apply_on = "Item Code"
		for code in items:
			rule.append("items", {"item_code": code})
	else:
		groups = [root_group()] if scope == WHOLE_ORDER else payload.get("item_groups") or []
		groups = [group for group in groups if frappe.db.exists("Item Group", group)]
		if not groups:
			frappe.throw(_("Choose the Item Groups the coupon is for"))
		rule.apply_on = "Item Group"
		for group in groups:
			rule.append("item_groups", {"item_group": group})
	rule.mixed_conditions = 1
	rule.has_priority, rule.priority = 1, str(COUPON_PRIORITY)


def set_customer(rule, customer: str | None) -> None:
	"""Who can use the coupon: one customer (the Pricing Rule is for them alone), or everyone. Who a
	rule is for, when set otherwise in the desk, is left alone."""
	if customer:
		if not frappe.db.exists("Customer", customer):
			frappe.throw(_("Customer {0} doesn't exist").format(customer))
		rule.applicable_for, rule.customer, rule.customer_group = "Customer", customer, None
	elif rule.get("applicable_for") == "Customer":
		rule.applicable_for, rule.customer = "", None


def save_rule(payload: dict, name: str | None, code: str) -> str:
	settings = frappe.get_cached_doc("Shop Settings")
	rule = frappe.get_doc("Pricing Rule", name) if name else frappe.new_doc("Pricing Rule")
	rule.title = f"{RULE_PREFIX} {code}"
	scope = payload.get("applies_to") or WHOLE_ORDER
	amount = payload.get("discount_type") == "Amount"
	set_targets(rule, scope, amount, payload)
	set_customer(rule, payload.get("customer"))
	rule.price_or_product_discount = "Price"
	rule.selling = 1
	rule.coupon_code_based = 1
	rule.company = settings.company
	rule.apply_discount_on = "Grand Total"
	rule.disable = 0 if payload.get("enabled", True) else 1
	rule.min_amt = flt(payload.get("min_amt"))
	if payload.get("discount_type") == "Amount":
		rule.rate_or_discount = "Discount Amount"
		rule.discount_amount = flt(payload.get("value"))
		rule.discount_percentage = 0
	else:
		rule.rate_or_discount = "Discount Percentage"
		rule.discount_percentage = flt(payload.get("value"))
		rule.discount_amount = 0
	rule.save(ignore_permissions=True) if name else rule.insert(ignore_permissions=True)
	return rule.name


@frappe.whitelist(methods=["POST"])
def set_enabled(name: str, enabled: bool) -> None:
	only_managers()
	rule = frappe.db.get_value("Coupon Code", name, "pricing_rule")
	if rule:
		frappe.db.set_value("Pricing Rule", rule, "disable", 0 if enabled else 1)
		from shop.storefront.pricing import forget_rates

		forget_rates()


@frappe.whitelist(methods=["POST"])
def delete_coupon(name: str) -> None:
	only_managers()
	rule = frappe.db.get_value("Coupon Code", name, "pricing_rule")
	title = frappe.db.get_value("Pricing Rule", rule, "title") if rule else None
	release_from_carts(name)
	frappe.delete_doc("Coupon Code", name, ignore_permissions=True)
	if title and title.startswith(RULE_PREFIX):
		frappe.delete_doc("Pricing Rule", rule, ignore_permissions=True, force=True)


def release_from_carts(coupon: str) -> None:
	"""A coupon sitting in someone's cart must not make itself undeletable."""
	for cart in frappe.get_all("Shop Cart", filters={"coupon_code": coupon}, pluck="name"):
		frappe.db.set_value("Shop Cart", cart, "coupon_code", None, update_modified=False)
