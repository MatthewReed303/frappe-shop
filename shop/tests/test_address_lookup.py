import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from shop.storefront import address_lookup

GEOLOCATION = "shop.storefront.address_lookup.geolocation_settings"
ADDRESS = {"address_line1": "12 Queen Street", "city": "Auckland", "country": "New Zealand"}


class TestAddressLookup(IntegrationTestCase):
	def setUp(self):
		self.settings = frappe.get_single("Geolocation Settings")
		self.settings.update({"enable_address_autocompletion": 1, "provider": "Photon", "base_url": ""})
		self.settings.save()

	def tearDown(self):
		frappe.db.rollback()
		frappe.clear_document_cache("Geolocation Settings", "Geolocation Settings")

	def test_off_in_geolocation_settings(self):
		self.settings.enable_address_autocompletion = 0
		self.settings.save()

		self.assertEqual(address_lookup.suggest("12 Queen Street"), {"enabled": False, "suggestions": []})
		self.assertFalse(address_lookup.status()["enabled"])

	def test_suggestions_that_carry_their_address(self):
		result = {"label": "12 Queen Street", "description": "Auckland", "value": json.dumps(ADDRESS)}
		with patch(f"{GEOLOCATION}.autocomplete", return_value=[result]) as autocomplete:
			reply = address_lookup.suggest("12 Queen", country="New Zealand", session="s1")

		autocomplete.assert_called_once_with("12 Queen", prefer_country="New Zealand", session_token="s1")
		self.assertEqual(reply["attribution"], "Addresses © OpenStreetMap contributors")
		self.assertEqual(
			reply["suggestions"],
			[
				{
					"id": "12 Queen Street|Auckland",
					"label": "12 Queen Street",
					"detail": "Auckland",
					"address": ADDRESS,
				}
			],
		)
		self.assertEqual(address_lookup.status()["service"], "Photon")

	def test_suggestions_that_need_their_address_looked_up(self):
		result = {
			"label": "12 Queen Street",
			"description": "Auckland",
			"value": json.dumps({"place_id": "p1"}),
		}
		with (
			patch(f"{GEOLOCATION}.autocomplete", return_value=[result]),
			patch(f"{GEOLOCATION}.get_address", return_value=ADDRESS) as get_address,
		):
			reply = address_lookup.suggest("12 Queen", session="s1")
			found = address_lookup.address("p1", session="s1")

		self.assertEqual(
			reply["suggestions"], [{"id": "p1", "label": "12 Queen Street", "detail": "Auckland"}]
		)
		get_address.assert_called_once_with("p1", session_token="s1")
		self.assertEqual(found, ADDRESS)

	def test_a_failing_provider_suggests_nothing(self):
		with patch(
			f"{GEOLOCATION}.autocomplete", side_effect=frappe.ValidationError("Address autocomplete failed")
		):
			reply = address_lookup.suggest("12 Queen")

		self.assertEqual(reply["suggestions"], [])

	def test_short_text_asks_nothing(self):
		with patch(f"{GEOLOCATION}.autocomplete") as autocomplete:
			reply = address_lookup.suggest("12")

		autocomplete.assert_not_called()
		self.assertEqual(reply["suggestions"], [])
