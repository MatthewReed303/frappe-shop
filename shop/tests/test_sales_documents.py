"""Quotes, estimates and invoices made in the store's admin: priced for the customer, sent, accepted or
declined, and paid at checkout, where the customer chooses the shipping and how to pay."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt

from shop import sales_documents as sd
from shop.api import sales_documents as api
from shop.install import ESTIMATE_HEADING, QUOTE_DECLINED
from shop.storefront import cart, checkout, documents, stock, totals
from shop.tests.utils import company_bank_account, fresh_request, sellable, service

ITEM = "SHOP-DEMO-003"
CUSTOM = "_Test Shop Custom Line"
EMAIL = "documents.buyer@example.com"


class TestSalesDocuments(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete("Shop Cart")
		fresh_request()
		self.settings = frappe.get_doc("Shop Settings")
		self.country = frappe.get_cached_value("Company", self.settings.company, "country")
		self.address = {
			"address_line1": "12 Industrial Way",
			"city": "Town",
			"pincode": "3204",
			"country": self.country,
		}
		self.customer = self.make_customer()
		original = {
			f: self.settings.get(f)
			for f in ("quote_line_item", "card_fee_item", "enable_bank_transfer", "bank_transfer_days")
		}
		banks = [row.as_dict() for row in self.settings.bank_accounts]

		def restore():
			doc = frappe.get_doc("Shop Settings")
			doc.update(original)
			doc.bank_accounts = []
			for row in banks:
				doc.append(
					"bank_accounts",
					{k: row[k] for k in ("bank_account", "label", "conversion_fee_percent", "instructions")},
				)
			doc.save(ignore_permissions=True)
			frappe.clear_cache(doctype="Shop Settings")

		self.addCleanup(restore)
		self.settings.quote_line_item = service(CUSTOM, self.settings.company)
		self.settings.card_fee_item = None
		self.settings.enable_bank_transfer = 1
		self.settings.bank_accounts = []
		self.settings.append(
			"bank_accounts",
			{"bank_account": company_bank_account(self.settings.company, self.settings.currency)},
		)
		self.settings.save(ignore_permissions=True)
		frappe.clear_cache(doctype="Shop Settings")
		self.price = flt(
			frappe.db.get_value(
				"Item Price",
				{"item_code": ITEM, "price_list": self.settings.price_list},
				"price_list_rate",
			)
		)
		sendmail = patch("frappe.sendmail")
		self.sent = sendmail.start()
		self.addCleanup(sendmail.stop)

	def tearDown(self):
		frappe.set_user("Administrator")

	def make_customer(self) -> str:
		name = frappe.db.get_value("Customer", {"customer_name": "Documents Buyer"})
		if not name:
			customer = frappe.get_doc(
				{
					"doctype": "Customer",
					"customer_name": "Documents Buyer",
					"customer_group": frappe.db.get_value("Customer Group", {"is_group": 0}),
					"customer_type": "Company",
				}
			).insert(ignore_permissions=True)
			name = customer.name
			frappe.get_doc(
				{
					"doctype": "Address",
					"address_title": "Documents Buyer",
					"address_type": "Shipping",
					"links": [{"link_doctype": "Customer", "link_name": name}],
					**self.address,
				}
			).insert(ignore_permissions=True)
		return name

	def sent_quote(self, qty=1, **details):
		saved = api.save_document(
			sd.QUOTE,
			self.customer,
			[{"item_code": ITEM, "qty": qty}],
			{"contact_email": EMAIL, **details},
		)
		link = api.send_document(saved["doctype"], saved["name"])["link"]
		return frappe.get_doc("Quotation", saved["name"]), link.split("token=")[1]

	def test_lines_are_priced_for_the_customer_and_keep_what_staff_set(self):
		preview = api.price(
			sd.QUOTE,
			self.customer,
			[
				{"item_code": ITEM, "qty": 2},
				{"item_code": ITEM, "qty": 1, "rate": self.price - 5},
				{"item_code": CUSTOM, "qty": 3, "rate": 40, "item_name": "Set-up and testing"},
			],
		)
		lines = preview["lines"]
		self.assertEqual(lines[0]["rate"], self.price)
		self.assertEqual(lines[1]["rate"], self.price - 5)
		self.assertGreater(lines[1]["discount_percentage"], 0)
		self.assertEqual(
			(lines[2]["item_name"], lines[2]["rate"], lines[2]["custom"]), ("Set-up and testing", 40, True)
		)
		with self.assertRaises(frappe.ValidationError):
			api.price(sd.QUOTE, self.customer, [{"item_code": CUSTOM, "qty": 1, "rate": 5}])

	def test_a_draft_is_saved_edited_and_kept_at_its_prices(self):
		saved = api.save_document(
			sd.ESTIMATE,
			self.customer,
			[{"item_code": ITEM, "qty": 2, "rate": self.price - 1}],
			{
				"note": "Built to order",
				"lead_time": "3 weeks",
				"customer_reference": "PO-9",
				"made_to_order": 1,
			},
		)
		doc = frappe.get_doc("Quotation", saved["name"])
		self.assertEqual(doc.select_print_heading, ESTIMATE_HEADING)
		self.assertEqual(sd.kind_of(doc), sd.ESTIMATE)
		self.assertEqual(
			(doc.shop_note, doc.shop_lead_time, doc.shop_customer_reference),
			("Built to order", "3 weeks", "PO-9"),
		)
		self.assertTrue(doc.ignore_pricing_rule)
		self.assertEqual(doc.items[0].rate, self.price - 1)
		api.save_document(sd.ESTIMATE, self.customer, [{"item_code": ITEM, "qty": 5}], {}, name=doc.name)
		doc.reload()
		self.assertEqual((len(doc.items), doc.items[0].qty), (1, 5))
		self.assertEqual(api.get_document("Quotation", doc.name)["status"], "Draft")

	def test_a_quote_is_sent_accepted_and_made_into_an_order_and_an_invoice(self):
		quotation, token = self.sent_quote(pay_now=0)
		self.assertEqual((quotation.docstatus, sd.status(quotation)), (1, "Sent"))
		self.assertTrue(self.sent.called)
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			documents.accept(quotation.name, "wrong-token")
		documents.accept(quotation.name, token)
		frappe.set_user("Administrator")
		quotation.reload()
		self.assertEqual(sd.status(quotation), "Accepted")
		invoice = api.make_invoice(quotation.name)
		self.assertEqual(api.make_invoice(quotation.name), invoice)
		draft = api.get_document("Sales Invoice", invoice["name"])
		# an editable invoice at the quoted prices, to choose its shipping and send
		self.assertTrue(draft["editable"])
		self.assertEqual(draft["lines"][0]["rate"], quotation.items[0].rate)
		api.send_document("Sales Invoice", invoice["name"])
		quotation.reload()
		self.assertEqual(sd.status(quotation), "Ordered")
		made = {row["doctype"] for row in api.get_document("Quotation", quotation.name)["made"]}
		self.assertEqual(made, {"Sales Order", "Sales Invoice"})
		self.assertEqual(frappe.db.get_value("Sales Invoice", invoice["name"], "docstatus"), 1)

	def test_a_quote_paid_online_cant_be_accepted_without_paying(self):
		quotation, token = self.sent_quote(pay_now=1)
		frappe.set_user("Guest")
		with self.assertRaises(frappe.ValidationError):
			documents.accept(quotation.name, token)

	def test_a_declined_quote_is_lost_with_the_reason(self):
		quotation, token = self.sent_quote()
		frappe.set_user("Guest")
		documents.decline(quotation.name, token, "Found it cheaper")
		frappe.set_user("Administrator")
		quotation.reload()
		self.assertEqual(quotation.status, "Lost")
		self.assertEqual(quotation.order_lost_reason, "Found it cheaper")
		self.assertEqual(quotation.lost_reasons[0].lost_reason, QUOTE_DECLINED)
		self.assertEqual(sd.status(quotation), "Declined")
		with self.assertRaises(frappe.ValidationError):
			frappe.set_user("Guest")
			documents.decline(quotation.name, token)

	def pay(self, quotation, token, **values):
		summary = checkout.get_checkout_summary(quotation.name, token)
		quote = checkout.quote(
			address=self.address, payment_method=totals.BANK, quote=quotation.name, token=token
		)
		result = checkout.place_order(
			customer={"email": EMAIL, "full_name": "Documents Buyer"},
			address=self.address,
			payment_method=totals.BANK,
			quote=quotation.name,
			token=token,
			accept_terms=1,
			expected_total=quote["total"],
			**values,
		)
		return summary, result

	def test_a_made_to_order_quote_is_paid_at_checkout_with_none_in_stock(self):
		available = stock.get_stock([ITEM], sellable=True).get(ITEM, 0)
		quotation, token = self.sent_quote(
			qty=max(available, 0) + 5, made_to_order=1, customer_reference="PO-55"
		)
		# the shopper's own cart, which paying the quote leaves alone
		own = cart.resolve_cart(create=True)
		own.append("items", {"item_code": ITEM, "qty": 1})
		own.save(ignore_permissions=True)
		own_cart = own.name
		frappe.set_user("Guest")
		summary, result = self.pay(quotation, token)
		frappe.set_user("Administrator")
		self.assertEqual(summary["document"]["name"], quotation.name)
		self.assertEqual(summary["prefill"]["email"], EMAIL)
		order = frappe.get_doc("Sales Order", result["sales_order"])
		self.assertEqual(order.customer, self.customer)
		self.assertEqual(order.po_no, "PO-55")
		self.assertEqual(order.items[0].prevdoc_docname, quotation.name)
		self.assertEqual(order.items[0].rate, quotation.items[0].rate)
		quotation.reload()
		self.assertEqual(sd.status(quotation), "Ordered")
		self.assertEqual(frappe.db.get_value("Shop Cart", own_cart, "status"), "Active")
		with self.assertRaises(frappe.ValidationError):
			frappe.set_user("Guest")
			checkout.get_checkout_summary(quotation.name, token)

	def test_a_quote_sold_from_stock_cant_be_paid_for_more_than_is_in_stock(self):
		sellable(ITEM, 1)
		available = stock.get_stock([ITEM], sellable=True).get(ITEM, 0)
		quotation, token = self.sent_quote(qty=available + 1)
		frappe.set_user("Guest")
		with self.assertRaises(frappe.ValidationError):
			self.pay(quotation, token)

	def test_the_list_shows_each_kind_with_its_status(self):
		quotation, _token = self.sent_quote()
		api.save_document(sd.ESTIMATE, self.customer, [{"item_code": ITEM, "qty": 1}], {})
		rows = api.get_documents()["documents"]
		kinds = {row["name"]: (row["kind"], row["status"]) for row in rows}
		self.assertEqual(kinds[quotation.name], (sd.QUOTE, "Sent"))
		self.assertIn((sd.ESTIMATE, "Draft"), kinds.values())
		self.assertTrue(
			all(row["kind"] == sd.ESTIMATE for row in api.get_documents(kind=sd.ESTIMATE)["documents"])
		)

	def sent_invoice(self, qty=1, **details):
		saved = api.save_document(
			sd.INVOICE,
			self.customer,
			[{"item_code": ITEM, "qty": qty}],
			{"contact_email": EMAIL, **details},
		)
		link = api.send_document("Sales Invoice", saved["name"])["link"]
		return frappe.get_doc("Sales Invoice", saved["name"]), link.split("token=")[1]

	def test_an_invoice_paid_at_checkout_is_made_out_with_its_own_number(self):
		from shop.storefront import payment

		invoice, token = self.sent_invoice(qty=2, made_to_order=1)
		self.assertEqual((invoice.docstatus, sd.status(invoice)), (0, "Sent"))
		page = documents.page_summary(invoice.name, token, "Sales Invoice")
		self.assertIn(f"checkout?invoice={invoice.name}", page["pay_url"])
		frappe.set_user("Guest")
		quote = checkout.quote(
			address=self.address, payment_method=totals.BANK, invoice=invoice.name, token=token
		)
		result = checkout.place_order(
			customer={"email": EMAIL, "full_name": "Documents Buyer"},
			address=self.address,
			payment_method=totals.BANK,
			invoice=invoice.name,
			token=token,
			accept_terms=1,
			expected_total=quote["total"],
		)
		frappe.set_user("Administrator")
		order = frappe.get_doc("Sales Order", result["sales_order"])
		invoice.reload()
		self.assertEqual((invoice.docstatus, sd.status(invoice)), (0, "Ordered"))
		self.assertFalse(documents.page_summary(invoice.name, token, "Sales Invoice")["pay_url"])
		# the transfer arrives: the order is invoiced, on the invoice the customer was sent
		self.assertEqual(payment.invoice_paid_order(order), invoice.name)
		invoice.reload()
		self.assertEqual(invoice.docstatus, 1)
		self.assertEqual({row.sales_order for row in invoice.items}, {order.name})
		self.assertEqual(totals.order_total(invoice), totals.order_total(order))

	def test_a_bank_transfer_invoice_is_made_out_when_sent(self):
		invoice, token = self.sent_invoice(qty=1, pay_now=0, lead_time="2 weeks")
		invoice.reload()
		self.assertEqual(invoice.docstatus, 1)
		orders = {row.sales_order for row in invoice.items}
		self.assertEqual(len(orders), 1)
		self.assertFalse(frappe.db.get_value("Sales Order", orders.pop(), "shop_shipping_option"))
		page = documents.page_summary(invoice.name, token, "Sales Invoice")
		self.assertIn(invoice.name, page["payment_html"])
		self.assertIn("Pay by bank transfer", page["payment_html"])
		self.assertFalse(page["pay_url"])
		self.assertIn(f"token={token}", page["pdf_url"])
		self.assertEqual(page["lead_time"], "Lead time: 2 weeks")

	def test_a_bank_transfer_invoice_is_sent_with_the_shipping_staff_chose(self):
		saved = api.save_document(
			sd.INVOICE, self.customer, [{"item_code": ITEM, "qty": 1}], {"contact_email": EMAIL, "pay_now": 0}
		)
		options = api.shipping_options(saved["name"])["options"]
		self.assertTrue(options)
		api.set_shipping(saved["name"], options[0]["id"])
		self.assertEqual(
			frappe.db.get_value("Sales Invoice", saved["name"], "shop_shipping_option"), options[0]["id"]
		)
		api.send_document("Sales Invoice", saved["name"])
		invoice = frappe.get_doc("Sales Invoice", saved["name"])
		self.assertEqual(invoice.docstatus, 1)
		order = frappe.get_doc("Sales Order", invoice.items[0].sales_order)
		self.assertIn(options[0]["id"], order.shop_shipping_option)

	def test_a_quotes_discount_isnt_taken_off_the_shipping_duties_and_fees(self):
		quotation, token = self.sent_quote(qty=2, made_to_order=1, discount_percentage=10)
		discount = flt(quotation.discount_amount)
		self.assertGreater(discount, 0)
		frappe.set_user("Guest")
		_summary, result = self.pay(quotation, token)
		frappe.set_user("Administrator")
		order = frappe.get_doc("Sales Order", result["sales_order"])
		self.assertEqual(flt(order.discount_amount), discount)
		self.assertFalse(flt(order.additional_discount_percentage))

	def test_a_bank_transfer_invoice_is_due_after_the_stores_bank_transfer_days(self):
		frappe.db.set_single_value("Shop Settings", "bank_transfer_days", 7)
		frappe.clear_cache(doctype="Shop Settings")
		doc = sd.build(sd.INVOICE, self.customer, [{"item_code": ITEM, "qty": 1}])
		self.assertEqual(str(doc.due_date), str(frappe.utils.add_days(doc.posting_date, 7)))

	def test_a_sent_quote_comes_as_a_pdf_too(self):
		from shop import printing

		self.sent.reset_mock()
		quotation, token = self.sent_quote(qty=1, note="Thanks for asking.")
		attachments = self.sent.call_args.kwargs["attachments"]
		self.assertEqual(attachments[0]["fname"], f"{quotation.name}.pdf")
		self.assertTrue(attachments[0]["fcontent"].startswith(b"%PDF"))
		shown = printing.document_print(quotation)
		self.assertEqual(
			(shown["title"], shown["number"], shown["note"]), (sd.QUOTE, quotation.name, "Thanks for asking.")
		)
		self.assertIn("token=", shown["payment"]["link"])
		page = documents.page_summary(quotation.name, token, "Quotation")
		self.assertIn("documents.pdf", page["pdf_url"])
		frappe.set_user("Guest")
		documents.pdf("Quotation", quotation.name, token)
		self.assertEqual(frappe.local.response.type, "pdf")
		with self.assertRaises(frappe.PermissionError):
			documents.pdf("Quotation", quotation.name, "wrong-token")

	def test_a_bank_transfer_invoice_prints_the_bank_details(self):
		from shop import printing

		invoice, _token = self.sent_invoice(qty=1, pay_now=0)
		invoice.reload()
		shown = printing.document_print(invoice)
		self.assertEqual(shown["title"], sd.INVOICE)
		self.assertIn(("Reference", invoice.name), shown["payment"]["rows"])
		self.assertIn(f"Please use {invoice.name} as the reference when you pay.", shown["payment"]["lines"])
		self.assertIn(
			"data-payment-details",
			frappe.get_print("Sales Invoice", invoice.name, print_format="Shop Invoice"),
		)

	def test_estimates_take_their_own_naming_series(self):
		series = frappe.get_meta("Quotation").get_field("naming_series").options.split("\n")[-1]
		frappe.db.set_single_value("Shop Settings", "estimate_naming_series", series)
		frappe.clear_cache(doctype="Shop Settings")
		self.addCleanup(frappe.db.set_single_value, "Shop Settings", "estimate_naming_series", None)
		self.assertEqual(
			sd.build(sd.ESTIMATE, self.customer, [{"item_code": ITEM, "qty": 1}]).naming_series, series
		)
		self.assertNotEqual(
			sd.build(sd.QUOTE, self.customer, [{"item_code": ITEM, "qty": 1}]).naming_series, series
		)
