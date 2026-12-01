import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

from shop.api import discounts as discounts_api
from shop.api import pricing as pricing_api
from shop.storefront import cart, checkout, coupons, totals
from shop.tests.utils import fresh_request

BUYER = {"email": "coupon-buyer@example.com", "full_name": "Coupon Buyer"}
ADDRESS = {"address_line1": "3 Offer Lane", "city": "Bengaluru", "country": "India"}


class TestCoupons(IntegrationTestCase):
	def setUp(self):
		frappe.db.delete("Shop Cart")
		fresh_request()

	def test_apply_and_checkout_discount(self):
		cart.add_item("SHOP-DEMO-011")
		payload = cart.apply_coupon("WELCOME10")
		self.assertEqual(payload["coupon"]["code"], "WELCOME10")
		self.assertAlmostEqual(payload["discount"], payload["subtotal"] * 0.1, places=2)
		used_before = frappe.db.get_value("Coupon Code", {"coupon_code": "WELCOME10"}, "used")
		result = checkout.place_order(customer=BUYER, address=ADDRESS)
		order = frappe.get_doc("Sales Order", result["sales_order"])
		listed = sum(row.price_list_rate * row.qty for row in order.items)
		self.assertAlmostEqual(order.shop_coupon_discount, listed * 0.1, places=2)
		self.assertAlmostEqual(order.total, listed * 0.9, places=2)
		# the order keeps the coupon's rates when ERPNext saves it or makes its invoice
		self.assertTrue(order.ignore_pricing_rule)
		self.assertEqual(
			frappe.db.get_value("Coupon Code", {"coupon_code": "WELCOME10"}, "used"),
			used_before + 1,
		)

	def test_invalid_code_rejected(self):
		cart.add_item("SHOP-DEMO-003")
		with self.assertRaises(frappe.ValidationError):
			cart.apply_coupon("NOPE123")

	def test_expired_coupon_rejected(self):
		expired = make_coupon("EXPIRED10", valid_upto=add_days(nowdate(), -1))
		cart.add_item("SHOP-DEMO-003")
		with self.assertRaises(frappe.ValidationError):
			cart.apply_coupon(expired)

	def test_fully_redeemed_coupon_rejected(self):
		code = make_coupon("MAXED10", maximum_use=1, used=1)
		cart.add_item("SHOP-DEMO-003")
		with self.assertRaises(frappe.ValidationError):
			cart.apply_coupon(code)

	def test_coupon_for_a_customer_group_is_only_for_that_group(self):
		group = "_Test Coupon Group"
		if not frappe.db.exists("Customer Group", group):
			frappe.get_doc(
				{
					"doctype": "Customer Group",
					"customer_group_name": group,
					"parent_customer_group": "All Customer Groups",
				}
			).insert(ignore_permissions=True)
		if not frappe.db.exists("Coupon Code", {"coupon_code": "GROUPONLY"}):
			company = frappe.db.get_single_value("Shop Settings", "company")
			rule = frappe.get_doc(
				{
					"doctype": "Pricing Rule",
					"title": "Group only offer",
					"apply_on": "Transaction",
					"selling": 1,
					"coupon_code_based": 1,
					"applicable_for": "Customer Group",
					"customer_group": group,
					"rate_or_discount": "Discount Percentage",
					"discount_percentage": 15,
					"company": company,
					"currency": frappe.get_cached_value("Company", company, "default_currency"),
				}
			).insert(ignore_permissions=True)
			frappe.get_doc(
				{
					"doctype": "Coupon Code",
					"coupon_name": "GROUPONLY",
					"coupon_code": "GROUPONLY",
					"coupon_type": "Promotional",
					"pricing_rule": rule.name,
				}
			).insert(ignore_permissions=True)
		cart.add_item("SHOP-DEMO-003")
		with self.assertRaisesRegex(frappe.ValidationError, "doesn't apply"):
			cart.apply_coupon("GROUPONLY")

	def test_coupon_with_a_minimum_applies_above_it(self):
		rule = frappe.db.get_value("Coupon Code", {"coupon_code": "WELCOME10"}, "pricing_rule")
		original = frappe.db.get_value("Pricing Rule", rule, "min_amt")
		frappe.db.set_value("Pricing Rule", rule, "min_amt", 1)
		self.addCleanup(frappe.db.set_value, "Pricing Rule", rule, "min_amt", original)
		cart.add_item("SHOP-DEMO-011")
		payload = cart.apply_coupon("WELCOME10")
		self.assertEqual(payload["coupon"]["code"], "WELCOME10")
		self.assertGreater(payload["discount"], 0)

	def test_remove_coupon(self):
		cart.add_item("SHOP-DEMO-003")
		cart.apply_coupon("WELCOME10")
		payload = cart.remove_coupon()
		self.assertIsNone(payload["coupon"])
		self.assertEqual(payload["total"], payload["subtotal"])


def make_coupon(code, valid_upto=None, maximum_use=0, used=0):
	if frappe.db.exists("Coupon Code", {"coupon_code": code}):
		frappe.db.set_value("Coupon Code", {"coupon_code": code}, {"used": used})
		return code
	frappe.get_doc(
		{
			"doctype": "Coupon Code",
			"coupon_name": code,
			"coupon_type": "Promotional",
			"coupon_code": code,
			"pricing_rule": frappe.db.get_value("Pricing Rule", {"title": "Shop welcome offer"}),
			"valid_upto": valid_upto,
			"maximum_use": maximum_use,
			"used": used,
		}
	).insert(ignore_permissions=True)
	return code


class TestCouponLifecycle(IntegrationTestCase):
	def setUp(self):
		frappe.db.delete("Shop Cart")
		fresh_request()

	def test_coupon_held_in_a_cart_can_still_be_deleted(self):
		from shop.api import discounts

		discounts.save_coupon(
			{"coupon_code": "HELDINCART", "discount_type": "Percentage", "value": 10, "enabled": True}
		)
		coupon = next(c for c in discounts.get_coupons() if c["coupon_code"] == "HELDINCART")
		cart.add_item("SHOP-DEMO-003")
		cart.apply_coupon("HELDINCART")
		discounts.delete_coupon(coupon["name"])
		self.assertFalse(frappe.db.exists("Coupon Code", coupon["name"]))
		self.assertIsNone(cart.get_cart()["coupon"])

	def test_disabled_coupon_is_dropped_from_the_cart(self):
		from shop.api import discounts

		discounts.save_coupon(
			{"coupon_code": "GOESAWAY", "discount_type": "Percentage", "value": 10, "enabled": True}
		)
		coupon = next(c for c in discounts.get_coupons() if c["coupon_code"] == "GOESAWAY")
		cart.add_item("SHOP-DEMO-003")
		cart.apply_coupon("GOESAWAY")
		discounts.set_enabled(coupon["name"], False)
		payload = cart.get_cart()
		self.assertIsNone(payload["coupon"])
		self.assertEqual(payload["total"], payload["subtotal"])
		name = frappe.db.get_value("Shop Cart", {"status": "Active"})
		self.assertIsNone(frappe.db.get_value("Shop Cart", name, "coupon_code"))
		discounts.delete_coupon(coupon["name"])


class TestCouponRates(IntegrationTestCase):
	"""A percentage coupon in the products' rates: what it is for, a product's Max Discount, and
	trade accounts."""

	ITEM, OTHER = "SHOP-DEMO-011", "SHOP-DEMO-003"
	GROUP, CUSTOMER = "_Test Coupon Trade", "_Test Coupon Trade Customer"

	def setUp(self):
		frappe.db.delete("Shop Cart")
		fresh_request()
		if not frappe.db.exists("Customer Group", self.GROUP):
			frappe.get_doc(
				{
					"doctype": "Customer Group",
					"customer_group_name": self.GROUP,
					"parent_customer_group": "All Customer Groups",
				}
			).insert(ignore_permissions=True)
		if not frappe.db.exists("Customer", self.CUSTOMER):
			frappe.get_doc(
				{"doctype": "Customer", "customer_name": self.CUSTOMER, "customer_group": self.GROUP}
			).insert(ignore_permissions=True)
		self.setting(trade_customer_group=self.GROUP, trade_coupons=0)

	def setting(self, **values):
		for field, value in values.items():
			before = frappe.db.get_single_value("Shop Settings", field)
			frappe.db.set_single_value("Shop Settings", field, value)
			self.addCleanup(frappe.db.set_single_value, "Shop Settings", field, before)
		frappe.clear_document_cache("Shop Settings", "Shop Settings")
		self.addCleanup(frappe.clear_document_cache, "Shop Settings", "Shop Settings")

	def coupon(self, code, value=10, **scope):
		discounts_api.save_coupon(
			{"coupon_code": code, "discount_type": "Percentage", "value": value, "enabled": True, **scope}
		)
		name = frappe.db.get_value("Coupon Code", {"coupon_code": code})
		self.addCleanup(discounts_api.delete_coupon, name)
		return name

	def order(self, coupon, customer=None):
		shopping = cart.resolve_cart()
		if not shopping or not shopping.items:
			for code in (self.ITEM, self.OTHER):
				cart.add_item(code)
			shopping = cart.resolve_cart()
		shopping.coupon_code = coupon
		order = totals.new_order(shopping, customer, totals.company_currency(), None)
		return order, {row.item_code: row for row in order.items}

	def test_a_coupon_for_some_products_or_item_groups(self):
		coupon = self.coupon("ONLYTHIS", items=[self.ITEM], applies_to="Products")
		order, rows = self.order(coupon)
		self.assertAlmostEqual(rows[self.ITEM].rate, rows[self.ITEM].price_list_rate * 0.9, places=2)
		self.assertEqual(rows[self.OTHER].rate, rows[self.OTHER].price_list_rate)
		self.assertAlmostEqual(order.shop_coupon_discount, rows[self.ITEM].price_list_rate * 0.1, places=2)
		listed = next(row for row in discounts_api.get_coupons() if row.name == coupon)
		self.assertEqual(
			(listed.applies_to, [i["value"] for i in listed["items"]]), ("Products", [self.ITEM])
		)

		group = frappe.db.get_value("Item", self.OTHER, "item_group")
		coupon = self.coupon("ONLYGROUP", item_groups=[group], applies_to="Item Groups")
		order, rows = self.order(coupon)
		self.assertAlmostEqual(rows[self.OTHER].rate, rows[self.OTHER].price_list_rate * 0.9, places=2)
		same = frappe.db.get_value("Item", self.ITEM, "item_group") == group
		self.assertEqual(rows[self.ITEM].rate < rows[self.ITEM].price_list_rate, same)
		with self.assertRaises(frappe.ValidationError):
			discounts_api.save_coupon(
				{
					"coupon_code": "AMOUNTSOME",
					"discount_type": "Amount",
					"value": 5,
					"applies_to": "Products",
					"items": [self.ITEM],
				}
			)

	def test_a_coupon_keeps_to_a_products_max_discount(self):
		frappe.db.set_value("Item", self.ITEM, "max_discount", 2.5)
		self.addCleanup(frappe.db.set_value, "Item", self.ITEM, "max_discount", 0)
		frappe.clear_document_cache("Item", self.ITEM)
		self.addCleanup(frappe.clear_document_cache, "Item", self.ITEM)
		for coupon in (
			self.coupon("CAPPED10"),
			frappe.db.get_value("Coupon Code", {"coupon_code": "WELCOME10"}),
		):
			_order, rows = self.order(coupon)
			self.assertAlmostEqual(
				rows[self.ITEM].rate, rows[self.ITEM].price_list_rate * 0.975, delta=0.01, msg=coupon
			)
			self.assertAlmostEqual(
				rows[self.OTHER].rate, rows[self.OTHER].price_list_rate * 0.9, delta=0.01, msg=coupon
			)

	def test_trade_accounts_get_the_better_of_their_rate_and_a_coupon_only_when_allowed(self):
		coupon = self.coupon("TRADETEN")
		pricing_api.save_rates(
			"trade", "Product", self.ITEM, [{"from_qty": 1, "kind": "discount", "value": 5}]
		)
		self.addCleanup(pricing_api.remove_rates, "trade", "Product", self.ITEM)
		order, rows = self.order(coupon, self.CUSTOMER)
		self.assertIsNone(order.coupon_code)
		self.assertAlmostEqual(rows[self.ITEM].rate, rows[self.ITEM].price_list_rate * 0.95, places=2)

		self.setting(trade_coupons=1)
		order, rows = self.order(coupon, self.CUSTOMER)
		self.assertEqual(order.coupon_code, coupon)
		self.assertAlmostEqual(rows[self.ITEM].rate, rows[self.ITEM].price_list_rate * 0.9, places=2)
		self.assertAlmostEqual(
			order.shop_coupon_discount,
			rows[self.ITEM].price_list_rate * 0.05 + rows[self.OTHER].price_list_rate * 0.1,
			places=2,
		)

		pricing_api.save_rates(
			"trade", "Product", self.ITEM, [{"from_qty": 1, "kind": "discount", "value": 20}]
		)
		order, rows = self.order(coupon, self.CUSTOMER)
		self.assertAlmostEqual(rows[self.ITEM].rate, rows[self.ITEM].price_list_rate * 0.8, places=2)
		self.assertAlmostEqual(rows[self.OTHER].rate, rows[self.OTHER].price_list_rate * 0.9, places=2)

	def test_a_coupon_for_one_customer_is_theirs_alone(self):
		other = "_Test Coupon Other Customer"
		if not frappe.db.exists("Customer", other):
			frappe.get_doc(
				{"doctype": "Customer", "customer_name": other, "customer_group": self.GROUP}
			).insert(ignore_permissions=True)
		self.setting(trade_coupons=1)
		coupon = self.coupon("JUSTFORONE", customer=self.CUSTOMER)
		rule = frappe.get_doc("Pricing Rule", frappe.db.get_value("Coupon Code", coupon, "pricing_rule"))
		self.assertEqual((rule.applicable_for, rule.customer), ("Customer", self.CUSTOMER))

		order, rows = self.order(coupon, self.CUSTOMER)
		self.assertEqual(order.coupon_code, coupon)
		self.assertAlmostEqual(rows[self.OTHER].rate, rows[self.OTHER].price_list_rate * 0.9, places=2)

		order, rows = self.order(coupon, other)
		self.assertIsNone(order.coupon_code)
		self.assertEqual(rows[self.OTHER].rate, rows[self.OTHER].price_list_rate)

		self.assertEqual(coupons.not_usable_by(coupon, None, None), "Sign in to use this code")
		self.assertEqual(coupons.not_usable_by(coupon, other, self.GROUP), "This code isn't for your account")
		cart.add_item(self.ITEM)
		with self.assertRaisesRegex(frappe.ValidationError, "Sign in to use this code"):
			cart.apply_coupon("JUSTFORONE")

		listed = next(row for row in discounts_api.get_coupons() if row["name"] == coupon)
		self.assertEqual(listed["customer"], self.CUSTOMER)

		discounts_api.save_coupon(
			{
				"name": coupon,
				"coupon_code": "JUSTFORONE",
				"discount_type": "Percentage",
				"value": 10,
				"enabled": True,
			}
		)
		rule.reload()
		self.assertFalse(rule.applicable_for)
		self.assertFalse(rule.customer)
