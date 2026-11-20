import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def load_module(name, path, modules):
	spec = importlib.util.spec_from_file_location(name, ROOT / path)
	module = importlib.util.module_from_spec(spec)
	with patch.dict("sys.modules", modules):
		spec.loader.exec_module(module)
	return module


class TestScannerAccess(TestCase):
	def setUp(self):
		def throw(message, exc):
			raise exc(message)

		self.frappe = SimpleNamespace(
			_=str, PermissionError=PermissionError, throw=throw,
			session=SimpleNamespace(user="operator@example.test"),
			local=SimpleNamespace(request=None), get_request_header=lambda _: None,
			get_roles=lambda user: ["Stock User"] if user == "operator@example.test" else ["Employee"],
		)
		self.access = load_module("scanner_access_under_test", "scanner_access.py", {"frappe": self.frappe})

	def test_stock_user_uses_the_authenticated_identity(self):
		self.assertEqual(self.access.require_warehouse_operator(), "operator@example.test")

	def test_guest_and_other_roles_are_denied(self):
		for user in ("Guest", "other@example.test"):
			self.frappe.session.user = user
			with self.assertRaises(PermissionError):
				self.access.require_warehouse_operator()

	def test_stale_scanner_page_cannot_act_after_user_switch(self):
		self.frappe.local.request = object()
		self.frappe.get_request_header = lambda _: "someone-else%40example.test"
		with self.assertRaisesRegex(PermissionError, "account changed"):
			self.access.require_warehouse_operator()


class TestStockLogAttribution(TestCase):
	def setUp(self):
		self.frappe = SimpleNamespace(_=str, session=SimpleNamespace(user="receiver@example.test"))
		module = load_module(
			"stock_log_under_test", "warehouse_management_hub/doctype/stock_log/stock_log.py",
			{
				"frappe": self.frappe,
				"frappe.model.document": SimpleNamespace(Document=object),
				"frappe.utils": SimpleNamespace(flt=float, now_datetime=lambda: "test-timestamp"),
				"warehouse_manager.dispatch": SimpleNamespace(
					carton_quantity=None, get_delivery_note_progress=None, scanner_progress=None,
				),
			},
		)
		self.log = module.StockLog()
		self.previous = None
		self.log.get_doc_before_save = lambda: self.previous

	def test_server_replaces_forged_operator_on_insert(self):
		self.log.movement_status = "Logged"
		self.log.recorded_by = "someone-else@example.test"
		self.log.reversed_by = "someone-else@example.test"
		self.log.before_validate()
		self.assertEqual(self.log.recorded_by, "receiver@example.test")
		self.assertIsNone(self.log.reversed_by)

	def test_reversal_keeps_original_operator_and_records_actual_reverser(self):
		self.previous = SimpleNamespace(
			recorded_by="receiver@example.test", reversed_by=None, reversed_at=None, movement_status="Logged",
		)
		self.frappe.session.user = "supervisor@example.test"
		self.log.movement_status = "Cancelled"
		self.log.before_validate()
		self.assertEqual(self.log.recorded_by, "receiver@example.test")
		self.assertEqual(self.log.reversed_by, "supervisor@example.test")
		self.assertEqual(self.log.reversed_at, "test-timestamp")

	def test_edit_does_not_attribute_legacy_scan(self):
		self.previous = SimpleNamespace(
			recorded_by=None, reversed_by=None, reversed_at=None, movement_status="Logged",
		)
		self.log.movement_status = "Verified"
		self.log.recorded_by = "operator@example.test"
		self.log.before_validate()
		self.assertIsNone(self.log.recorded_by)
