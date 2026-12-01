from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, now_datetime

from shop.storefront import cart, checkout, online_payment, payment
from shop.storefront.accounts import staff_emails as checkout_staff
from shop.tests.utils import fake_pay_page, fresh_request

BUYER = {"email": "payer@example.com", "full_name": "Pay Er", "phone": "9999900000"}
ADDRESS = {"address_line1": "9 Gateway Rd", "city": "Bengaluru", "country": "India", "pincode": "560002"}


class TestPayments(IntegrationTestCase):
	def setUp(self):
		frappe.db.delete("Shop Cart")
		fresh_request()
		self.settings = frappe.get_doc("Shop Settings")
		# a Payment Request needs a gateway app's controller: the site's gateway account, if any
		self.gateway_account = frappe.db.get_value("Payment Gateway Account", {}, "name")
		self.original_gateways = [row.payment_gateway for row in self.settings.payment_gateways]

	def tearDown(self):
		self.use_gateway(*self.original_gateways)

	def use_gateway(self, *gateways):
		"""Checkout offers these Payment Gateways, or the one of the site's gateway account."""
		if not gateways:
			gateways = (
				frappe.db.get_value("Payment Gateway Account", self.gateway_account, "payment_gateway"),
			)
		settings = frappe.get_doc("Shop Settings")
		settings.payment_gateways = []
		for name in gateways:
			settings.append("payment_gateways", {"payment_gateway": name})
		settings.save(ignore_permissions=True)
		frappe.clear_cache(doctype="Shop Settings")

	def card_checkout(self, item="SHOP-DEMO-003"):
		cart.add_item(item)
		with fake_pay_page():
			return checkout.place_order(customer=BUYER, address=ADDRESS, payment_method="gateway")

	def test_a_card_checkout_makes_no_order_until_it_is_paid(self):
		if not self.gateway_account:
			self.skipTest("no payment gateway account configured")
		self.use_gateway()
		orders = frappe.db.count("Sales Order")
		result = self.card_checkout()
		self.assertEqual(result, {"payment_url": "https://pay.example.com/x"})
		paid = frappe.get_doc("Shop Checkout", {"status": "Pending", "docstatus": 1})
		shop_cart = frappe.get_doc("Shop Cart", paid.cart)
		# nothing is ordered, emailed or held: the cart is as the shopper left it
		self.assertEqual(frappe.db.count("Sales Order"), orders)
		self.assertEqual(shop_cart.status, "Active")
		self.assertGreater(paid.grand_total, 0)

		# the gateway says it's paid: the order is made, paid, and confirmed once
		with patch("shop.storefront.emails.send") as send:
			redirect = paid.run_method("on_payment_authorized", "Completed")
		paid.reload()
		self.assertEqual(paid.status, "Paid")
		order = frappe.get_doc("Sales Order", paid.sales_order)
		self.assertIn(f"/order-confirmation/{order.name}", redirect)
		self.assertEqual(frappe.db.get_value("Shop Cart", paid.cart, "status"), "Converted")
		self.assertEqual(payment.amount_due(order), 0)
		self.assertEqual(frappe.db.count("Payment Entry", {"reference_no": paid.name, "docstatus": 1}), 1)
		# the customer's confirmation, and the staff are told of the new order
		self.assertEqual([c.args[0] for c in send.call_args_list], ["order_confirmed", "order_staff"])
		staff = send.call_args_list[1]
		self.assertIn("Paid by", staff.kwargs["payment"])
		self.assertIn(f"/shop/orders/{order.name}", staff.kwargs["admin_url"])
		# the shopper's return and the webhook both report it: still one order and one payment
		self.assertEqual(paid.run_method("on_payment_authorized", "Completed"), redirect)
		self.assertEqual(frappe.db.count("Payment Entry", {"reference_no": paid.name, "docstatus": 1}), 1)

	def test_staff_are_told_of_a_bank_transfer_order(self):
		cart.add_item("SHOP-DEMO-003")
		with patch("shop.storefront.emails.send") as send:
			result = checkout.place_order(customer=BUYER, address=ADDRESS, payment_method="bank")
		staff = next(c for c in send.call_args_list if c.args[0] == "order_staff")
		self.assertEqual(staff.args[2].name, result["sales_order"])
		self.assertIn("waiting for the payment", staff.kwargs["payment"])
		self.assertIn(result["sales_order"], staff.kwargs["admin_url"])

	def test_going_back_from_the_payment_page_and_paying_again(self):
		if not self.gateway_account:
			self.skipTest("no payment gateway account configured")
		self.use_gateway()
		self.card_checkout()
		first = frappe.get_doc("Shop Checkout", {"status": "Pending", "docstatus": 1})
		# back on the checkout page, the cart is still there and nothing waits for payment
		token = frappe.db.get_value("Shop Cart", first.cart, "token")
		with patch.object(cart, "request_token", return_value=token):
			summary = checkout.get_checkout_summary()
		self.assertIsNone(summary["waiting_order"])
		with fake_pay_page():
			checkout.place_order(customer=BUYER, address=ADDRESS, payment_method="gateway")
		first.reload()
		second = frappe.get_doc("Shop Checkout", {"status": "Pending", "docstatus": 1})
		self.assertEqual((first.status, first.docstatus), ("Abandoned", 2))
		self.assertNotEqual(second.name, first.name)

		# the first page paid after all (an old tab): no order for it, and staff are told to refund it
		with patch("frappe.sendmail") as sendmail:
			self.assertIsNone(first.run_method("on_payment_authorized", "Completed"))
		self.assertEqual(frappe.db.get_value("Shop Checkout", first.name, "status"), "Failed")
		self.assertIsNone(frappe.db.get_value("Shop Checkout", first.name, "sales_order"))
		self.assertTrue(sendmail.called or not checkout_staff())

		second.run_method("on_payment_authorized", "Completed")
		self.assertTrue(frappe.db.get_value("Shop Checkout", second.name, "sales_order"))

	def test_a_payment_that_cant_be_ordered_leaves_nothing_half_made(self):
		if not self.gateway_account:
			self.skipTest("no payment gateway account configured")
		self.use_gateway()
		self.card_checkout()
		paid = frappe.get_doc("Shop Checkout", {"status": "Pending", "docstatus": 1})
		orders, customers = frappe.db.count("Sales Order"), frappe.db.count("Customer")
		with (
			patch.object(checkout, "create_sales_order", side_effect=frappe.ValidationError("no stock")),
			patch("frappe.sendmail"),
		):
			self.assertIsNone(paid.run_method("on_payment_authorized", "Completed"))
		self.assertEqual((frappe.db.count("Sales Order"), frappe.db.count("Customer")), (orders, customers))
		self.assertEqual(frappe.db.get_value("Shop Checkout", paid.name, "status"), "Failed")
		self.assertIn("no stock", frappe.db.get_value("Shop Checkout", paid.name, "error"))
		self.assertEqual(frappe.db.get_value("Shop Cart", paid.cart, "status"), "Active")

	def test_an_order_paid_at_checkout_is_refunded_through_its_checkout(self):
		if not self.gateway_account:
			self.skipTest("no payment gateway account configured")
		self.use_gateway()
		self.card_checkout()
		paid = frappe.get_doc("Shop Checkout", {"status": "Pending", "docstatus": 1})
		paid.run_method("on_payment_authorized", "Completed")
		paid.reload()
		controller = frappe._dict(refund=lambda *args: "re_1")
		with patch.object(payment, "gateway_controller", return_value=controller):
			found, through = payment.online_refund_controller(paid.sales_order)
		self.assertEqual((found.doctype, found.name, through), ("Shop Checkout", paid.name, controller))
		account = checkout.totals.gateway_account(paid.payment_gateway, paid.currency)
		self.assertEqual(payment.paid_into(found), account.payment_account)

	def test_unpaid_checkouts_are_removed(self):
		if not self.gateway_account:
			self.skipTest("no payment gateway account configured")
		self.use_gateway()
		self.card_checkout()
		name = frappe.db.get_value("Shop Checkout", {"status": "Pending", "docstatus": 1})
		frappe.db.set_value("Shop Checkout", name, "creation", add_days(now_datetime(), -3))
		online_payment.remove_unpaid()
		self.assertFalse(frappe.db.exists("Shop Checkout", name))

	def test_a_request_for_an_order_entered_in_desk_is_left_to_erpnext(self):
		from erpnext.accounts.doctype.payment_request.payment_request import make_payment_request

		if not self.gateway_account:
			self.skipTest("no payment gateway account configured")
		self.use_gateway()
		cart.add_item("SHOP-DEMO-004")
		store_order = frappe.get_doc(
			"Sales Order", checkout.place_order(customer=BUYER, address=ADDRESS)["sales_order"]
		)
		desk_order = frappe.copy_doc(store_order)
		for field in ("shop_payment_method", "shop_access_token", "shop_payment_due"):
			if desk_order.meta.has_field(field):
				desk_order.set(field, None)
		desk_order.insert(ignore_permissions=True).submit()
		payment_request = make_payment_request(
			dt="Sales Order", dn=desk_order.name, submit_doc=1, mute_email=1, return_doc=1
		)
		with patch("shop.fulfillment.service.auto_send") as auto_send:
			self.assertIsNone(payment_request.run_method("on_payment_authorized", "Completed"))
		auto_send.assert_not_called()
		self.assertEqual(frappe.db.get_value("Payment Request", payment_request.name, "status"), "Paid")
