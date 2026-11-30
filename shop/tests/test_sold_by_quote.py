from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from shop.storefront import cart, catalog, product, quotes
from shop.tests.utils import fresh_request

ITEM = "SHOP-DEMO-003"


class TestSoldByQuote(IntegrationTestCase):
	def setUp(self):
		fresh_request()
		self.product = frappe.db.get_value("Shop Product", {"item": ITEM}, ["name", "slug"], as_dict=True)
		frappe.db.set_value(
			"Shop Product", self.product.name, {"sold_by_quote": 1, "quote_note": "Built to <order>"}
		)
		self.addCleanup(frappe.db.rollback)

	def test_the_price_is_where_quotes_start_and_it_cant_be_bought(self):
		detail = product.get_product(self.product.slug)
		self.assertEqual(detail["quote_only"], "true")
		self.assertNotIn("sold_online", detail)
		self.assertTrue(detail["formatted_price"].startswith("From "))
		self.assertFalse(detail["purchasable"])
		self.assertIsNone(detail["stock_status"])
		self.assertEqual(detail["quote_note"], "Built to &lt;order&gt;")

		listed = next(p for p in catalog.get_products(limit=100)["products"] if p.item == ITEM)
		self.assertTrue(listed.formatted_price.startswith("From "))
		self.assertIsNone(listed.can_add)
		self.assertEqual(listed.request_quote, "true")

		with self.assertRaises(frappe.ValidationError):
			cart.add_item(ITEM, 1)

	def test_a_product_sold_online_says_so(self):
		frappe.db.set_value("Shop Product", self.product.name, "sold_by_quote", 0)
		detail = product.get_product(self.product.slug)
		self.assertEqual(detail["sold_online"], "true")
		self.assertNotIn("quote_only", detail)

	def test_a_quote_request_is_an_opportunity_for_the_shoppers_lead(self):
		frappe.set_user("Guest")
		self.addCleanup(frappe.set_user, "Administrator")
		enquiry = {
			"name": "Pat Grower",
			"email": " Pat@Example.com ",
			"phone": "021 555 0101",
			"company": "Grower Farms",
			"country": "Atlantis",
			"message": "Two 7.5 kW pumps",
		}
		with patch("frappe.sendmail") as sendmail:
			quotes.request_product_quote(self.product.slug, enquiry)
		frappe.set_user("Administrator")

		lead = frappe.get_doc("Lead", {"email_id": "pat@example.com"})
		self.assertEqual(lead.lead_name, "Pat Grower")
		opportunity = frappe.get_doc("Opportunity", {"party_name": lead.name})
		self.assertEqual(opportunity.opportunity_from, "Lead")
		self.assertEqual([row.item_code for row in opportunity.items], [ITEM])
		self.assertIn("Two 7.5 kW pumps", opportunity.notes[0].note)
		self.assertIn("Atlantis", opportunity.notes[0].note)
		self.assertEqual(sendmail.call_count, 2)

	def test_an_existing_lead_is_used_as_it_is(self):
		lead = frappe.get_doc(
			{"doctype": "Lead", "lead_name": "Kept Name", "email_id": "kept@example.com"}
		).insert(ignore_permissions=True)
		with patch("frappe.sendmail"):
			quotes.request_product_quote(
				self.product.slug, {"name": "Someone Else", "email": "kept@example.com"}
			)
		self.assertEqual(frappe.db.get_value("Lead", lead.name, "lead_name"), "Kept Name")
		self.assertTrue(frappe.db.exists("Opportunity", {"party_name": lead.name}))

	def test_a_customers_email_makes_an_opportunity_for_the_customer(self):
		customer = frappe.get_doc(
			{"doctype": "Customer", "customer_name": "Quote Customer", "customer_type": "Company"}
		).insert(ignore_permissions=True)
		contact = frappe.get_doc({"doctype": "Contact", "first_name": "Quote"})
		contact.append("email_ids", {"email_id": "buyer@example.com", "is_primary": 1})
		contact.append("links", {"link_doctype": "Customer", "link_name": customer.name})
		contact.insert(ignore_permissions=True)
		with patch("frappe.sendmail"):
			quotes.request_product_quote(self.product.slug, {"name": "Buyer", "email": "buyer@example.com"})
		opportunity = frappe.get_doc("Opportunity", {"party_name": customer.name})
		self.assertEqual(opportunity.opportunity_from, "Customer")
		self.assertTrue(opportunity.currency)
		self.assertFalse(frappe.db.exists("Lead", {"email_id": "buyer@example.com"}))

	def test_what_is_typed_is_kept_to_size(self):
		with patch("frappe.sendmail"):
			quotes.request_product_quote(
				self.product.slug,
				{"name": "N" * 300, "email": "long@example.com", "phone": "021 555 0101 ext. 7", "message": "m" * 5000},
			)
		lead = frappe.get_doc("Lead", {"email_id": "long@example.com"})
		self.assertEqual(len(lead.lead_name), 140)
		self.assertEqual(lead.phone, "021 555 0101  7")

	def test_requests_are_checked(self):
		with self.assertRaises(frappe.ValidationError):
			quotes.request_product_quote(self.product.slug, {"name": "Pat", "email": "not an email"})
		with self.assertRaises(frappe.ValidationError):
			quotes.request_product_quote(self.product.slug, {"email": "pat@example.com"})
		frappe.db.set_value("Shop Product", self.product.name, "sold_by_quote", 0)
		with self.assertRaises(frappe.DoesNotExistError):
			quotes.request_product_quote(self.product.slug, {"name": "Pat", "email": "pat@example.com"})

	def test_a_bot_filling_the_hidden_field_makes_nothing(self):
		before = frappe.db.count("Opportunity")
		quotes.request_product_quote(
			self.product.slug, {"name": "Bot", "email": "bot@example.com", "website": "http://spam"}
		)
		self.assertEqual(frappe.db.count("Opportunity"), before)
