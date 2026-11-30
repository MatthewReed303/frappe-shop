"""Trade (B2B) accounts in the Shop admin, kept as ERPNext records: the store's trade Customer Group,
its customers and their terms, and the applications to join it. Their rates are in
shop.api.pricing."""

import frappe
from frappe import _
from frappe.utils import cint, flt, fmt_money

from shop.api import only_managers
from shop.install import TRADE_SOURCE as APPLICATION_SOURCE


def trade_group() -> str | None:
	return frappe.get_cached_doc("Shop Settings").get("trade_customer_group")


def trade_groups() -> list[str]:
	"""The trade tiers: the Customer Group approved applications join, then the store's others. Each
	has its own rates and Payment Terms."""
	settings = frappe.get_cached_doc("Shop Settings")
	groups = [
		settings.get("trade_customer_group"),
		*(row.customer_group for row in settings.get("trade_tiers") or []),
	]
	return list(dict.fromkeys(group for group in groups if group))


def tier_of(customer_group: str | None) -> str | None:
	"""The trade tier a Customer Group is, or is inside."""
	if not customer_group:
		return None
	for group in trade_groups():
		if customer_group == group:
			return group
		lft, rgt = frappe.db.get_value("Customer Group", group, ["lft", "rgt"]) or (0, 0)
		if frappe.db.exists("Customer Group", {"name": customer_group, "lft": [">", lft], "rgt": ["<", rgt]}):
			return group
	return None


def is_trade_group(customer_group: str | None) -> bool:
	"""Whether customers of this Customer Group are trade accounts."""
	return bool(tier_of(customer_group))


def check_tier(tier: str | None) -> str:
	"""The tier given, which must be one of the store's, or the one applications join."""
	tier = tier or trade_group()
	if not tier:
		frappe.throw(_("Choose the trade customer group in Settings first"))
	if tier not in trade_groups():
		frappe.throw(_("{0} is not one of the store's trade tiers").format(tier))
	return tier


def tiers() -> list[dict]:
	return [
		{
			"name": group,
			"payment_terms": frappe.db.get_value("Customer Group", group, "payment_terms"),
			"accounts": frappe.db.count("Customer", {"customer_group": group, "disabled": 0}),
			"joins": index == 0,
		}
		for index, group in enumerate(trade_groups())
	]


@frappe.whitelist(methods=["POST"])
def add_tier(name: str, payment_terms: str | None = None) -> dict:
	"""A new trade tier: a Customer Group (made beside the trade group when there's none by that
	name) whose customers are trade accounts with their own rates."""
	only_managers()
	name = (name or "").strip()
	if not trade_group():
		frappe.throw(_("Choose the trade customer group in Settings first"))
	if not name:
		frappe.throw(_("Name the tier"))
	if name in trade_groups():
		frappe.throw(_("{0} is a trade tier already").format(name))
	if not frappe.db.exists("Customer Group", name):
		frappe.get_doc(
			{
				"doctype": "Customer Group",
				"customer_group_name": name,
				"parent_customer_group": frappe.db.get_value(
					"Customer Group", trade_group(), "parent_customer_group"
				)
				or frappe.utils.nestedset.get_root_of("Customer Group"),
				"payment_terms": payment_terms or None,
			}
		).insert(ignore_permissions=True)
	elif frappe.db.get_value("Customer Group", name, "is_group"):
		frappe.throw(_("{0} is a group of Customer Groups; choose one customers can belong to").format(name))
	settings = frappe.get_doc("Shop Settings")
	settings.append("trade_tiers", {"customer_group": name})
	settings.save(ignore_permissions=True)
	return get_trade()


@frappe.whitelist(methods=["POST"])
def set_tier_terms(tier: str, payment_terms: str | None = None) -> dict:
	"""The Payment Terms a tier's accounts get unless they have their own."""
	only_managers()
	frappe.db.set_value("Customer Group", check_tier(tier), "payment_terms", payment_terms or None)
	return get_trade()


@frappe.whitelist(methods=["POST"])
def remove_tier(tier: str) -> dict:
	"""Stop a tier being trade. Its accounts move to another tier first; its rates stay on its
	Customer Group in Desk."""
	only_managers()
	check_tier(tier)
	if tier == trade_group():
		frappe.throw(
			_("Applications join {0}: choose another trade Customer Group in Settings first").format(tier)
		)
	accounts = frappe.db.count("Customer", {"customer_group": tier, "disabled": 0})
	if accounts:
		frappe.throw(_("Move the {0} accounts in {1} to another tier first").format(accounts, tier))
	settings = frappe.get_doc("Shop Settings")
	settings.set("trade_tiers", [row for row in settings.trade_tiers if row.customer_group != tier])
	settings.save(ignore_permissions=True)
	return get_trade()


@frappe.whitelist()
def get_trade() -> dict:
	only_managers()
	group = trade_group()
	return {
		"customer_group": group,
		"payment_terms": frappe.db.get_value("Customer Group", group, "payment_terms") if group else None,
		"payment_terms_templates": frappe.get_all("Payment Terms Template", pluck="name"),
		"tiers": tiers(),
	}


@frappe.whitelist()
def get_trade_accounts(
	search: str | None = None, start: int = 0, limit: int = 20, tier: str | None = None
) -> dict:
	"""The store's trade customers with their terms, what they owe and how many rates of their own
	they have."""
	from erpnext.selling.doctype.customer.customer import get_customer_outstanding

	only_managers()
	group = trade_group()
	if not group:
		return {"enabled": False, "accounts": [], "total": 0}
	filters = {"customer_group": ["in", [check_tier(tier)] if tier else trade_groups()], "disabled": 0}
	or_filters = None
	if search:
		term = f"%{search.strip()}%"
		or_filters = [["customer_name", "like", term], ["name", "like", term]]
	on_account = frappe.get_meta("Customer").has_field("shop_allow_on_account")
	accounts = frappe.get_all(
		"Customer",
		filters=filters,
		or_filters=or_filters,
		fields=[
			"name",
			"customer_name",
			"customer_group",
			"payment_terms",
			*(["shop_allow_on_account"] if on_account else []),
		],
		order_by="customer_name",
		start=cint(start),
		page_length=min(cint(limit) or 20, 100),
	)
	company = frappe.get_cached_doc("Shop Settings").company
	currency = frappe.get_cached_value("Company", company, "default_currency")
	for account in accounts:
		limit_amount = frappe.db.get_value(
			"Customer Credit Limit", {"parent": account.name, "company": company}, "credit_limit"
		)
		owing = get_customer_outstanding(account.name, company)
		account.update(
			{
				"allow_on_account": account.pop("shop_allow_on_account", 0),
				"formatted_credit_limit": fmt_money(limit_amount, currency=currency)
				if limit_amount
				else None,
				"formatted_outstanding": fmt_money(owing, currency=currency),
				"own_rates": frappe.db.count(
					"Pricing Rule",
					{"applicable_for": "Customer", "customer": account.name, "selling": 1, "disable": 0},
				),
				"people": frappe.db.count("Portal User", {"parent": account.name, "parenttype": "Customer"}),
			}
		)
	total = (
		frappe.db.count("Customer", filters)
		if not search
		else len(frappe.get_all("Customer", filters=filters, or_filters=or_filters, pluck="name"))
	)
	return {"enabled": True, "customer_group": group, "accounts": accounts, "total": total}


@frappe.whitelist(methods=["POST"])
def make_trade_customer(
	customer: str,
	payment_terms: str | None = None,
	allow_on_account: int = 0,
	credit_limit: float | None = None,
	tier: str | None = None,
) -> dict:
	"""Make a customer a trade customer in a tier (the one applications join unless given), with
	the terms an approved application gets; for a trade customer, change their tier or terms."""
	from shop.storefront.accounts import set_trade_terms

	only_managers()
	if not trade_group():
		frappe.throw(_("Choose the trade customer group in Settings first"))
	if int(allow_on_account or 0) and not payment_terms:
		frappe.throw(_("Set the Payment Terms to let them pay on account"))
	doc = frappe.get_doc("Customer", customer)
	set_trade_terms(doc, check_tier(tier), payment_terms, credit_limit, allow_on_account, exact=True)
	doc.save(ignore_permissions=True)
	return trade_status(customer)


@frappe.whitelist(methods=["POST"])
def end_trade(customer: str) -> dict:
	"""Back to the group new customers join, without the trade terms approval gave: paying on
	account, payment terms, price list and the store company's credit limit."""
	only_managers()
	group = frappe.db.get_single_value("Selling Settings", "customer_group")
	if not group:
		frappe.throw(
			_("Set the default Customer Group in Selling Settings first, for the customer to move to")
		)
	doc = frappe.get_doc("Customer", customer)
	doc.customer_group = group
	doc.payment_terms = None
	doc.default_price_list = None
	company = frappe.get_cached_doc("Shop Settings").company
	doc.set("credit_limits", [row for row in doc.get("credit_limits") or [] if row.company != company])
	if doc.meta.has_field("shop_allow_on_account"):
		doc.shop_allow_on_account = 0
	doc.save(ignore_permissions=True)
	return trade_status(customer)


def trade_status(customer: str) -> dict:
	doc = frappe.get_doc("Customer", customer)
	company = frappe.get_cached_doc("Shop Settings").company
	limit = next((row.credit_limit for row in doc.get("credit_limits") or [] if row.company == company), None)
	group = trade_group()
	return {
		"enabled": bool(group),
		"is_trade": is_trade_group(doc.customer_group),
		"customer_group": doc.customer_group,
		"tiers": trade_groups(),
		"payment_terms": doc.payment_terms,
		"allow_on_account": doc.get("shop_allow_on_account") or 0,
		"credit_limit": limit,
		"formatted_credit_limit": frappe.utils.fmt_money(
			limit, currency=frappe.get_cached_value("Company", company, "default_currency")
		)
		if limit
		else None,
	}


WAITING = {
	"utm_source": APPLICATION_SOURCE,
	"status": ["!=", "Converted"],
	"qualification_status": ["!=", "Unqualified"],
}
STATES = {
	"Waiting": WAITING,
	"Approved": {"utm_source": APPLICATION_SOURCE, "status": "Converted"},
	"Declined": {
		"utm_source": APPLICATION_SOURCE,
		"status": ["!=", "Converted"],
		"qualification_status": "Unqualified",
	},
}


def waiting_applications() -> int | None:
	"""Trade applications from the store not answered yet; None when the store has no trade accounts."""
	if not trade_group():
		return None
	return frappe.db.count("Lead", WAITING)


def application_state(lead) -> str:
	if lead.status == "Converted":
		return "Approved"
	if lead.qualification_status == "Unqualified":
		return "Declined"
	return "Waiting"


@frappe.whitelist()
def get_applications(state: str = "Waiting", start: int = 0, limit: int = 20) -> dict:
	"""Trade applications from the store that are waiting, approved or declined, newest first."""
	only_managers()
	if state not in STATES:
		frappe.throw(_("Unknown application state {0}").format(state))
	filters = STATES[state]
	return {
		"applications": frappe.get_all(
			"Lead",
			filters=filters,
			fields=["name", "company_name", "lead_name", "email_id", "country", "creation", "customer"],
			order_by="creation desc",
			start=cint(start),
			page_length=min(cint(limit) or 20, 100),
		),
		"total": frappe.db.count("Lead", filters),
		"enabled": bool(trade_group()),
	}


@frappe.whitelist()
def get_application(lead: str) -> dict:
	"""A trade application with what approving it starts from: the trade group's Payment Terms, and
	the applicant's own customer when approving updates it instead of making one."""
	from html import unescape

	from shop.api.orders import safe_address_display
	from shop.storefront.accounts import applicant_customer, trade_application

	only_managers()
	doc = trade_application(lead)
	group = trade_group()
	addresses = frappe.get_all(
		"Dynamic Link",
		filters={"parenttype": "Address", "link_doctype": "Lead", "link_name": doc.name},
		pluck="parent",
	)
	return {
		"name": doc.name,
		"state": application_state(doc),
		"company_name": doc.company_name,
		"contact_name": doc.lead_name,
		"email": doc.email_id,
		"phone": doc.phone or doc.mobile_no,
		"website": doc.website,
		"industry": doc.industry,
		"country": doc.country,
		"tax_id": doc.get("shop_tax_id"),
		"company_number": doc.get("shop_company_number"),
		"applied_on": doc.creation,
		"signed_in_as": doc.get("shop_user"),
		"terms_accepted_on": doc.get("shop_terms_accepted_on"),
		"customer": doc.customer,
		"in_desk": frappe.has_permission("Lead", "read", doc),
		"existing_customer": None if doc.customer else applicant_customer(doc),
		"addresses": [{"name": name, "display": safe_address_display(name)} for name in addresses],
		"notes": [
			{
				"note": unescape(frappe.utils.strip_html(row.note or "")),
				"added_by": row.added_by,
				"added_on": row.added_on,
			}
			for row in doc.get("notes") or []
		],
		"trade_enabled": bool(group),
		"customer_group": group,
		"payment_terms": frappe.db.get_value("Customer Group", group, "payment_terms") if group else None,
		"payment_terms_templates": frappe.get_all("Payment Terms Template", pluck="name"),
	}


@frappe.whitelist(methods=["POST"])
def approve_application(
	lead: str,
	payment_terms: str | None = None,
	allow_on_account: int = 0,
	credit_limit: float | None = None,
) -> dict:
	"""Approve a trade application into the store's trade group, with these terms. ERPNext's
	Customer and Contact code needs permissions the Shop Manager role doesn't have in Desk."""
	from shop.storefront.accounts import approve, trade_application
	from shop.storefront.checkout import elevated

	only_managers()
	if not trade_group():
		frappe.throw(_("Choose the trade customer group in Settings first"))
	staff = frappe.session.user
	with elevated():
		return approve(
			trade_application(lead),
			payment_terms=payment_terms or None,
			credit_limit=credit_limit,
			allow_on_account=allow_on_account,
			approved_by=staff,
		)


@frappe.whitelist(methods=["POST"])
def decline_application(lead: str, reason: str | None = None) -> None:
	"""Turn down a trade application; the reason is emailed to the applicant."""
	from shop.storefront.accounts import decline, trade_application

	only_managers()
	decline(trade_application(lead), (reason or "").strip() or None)
