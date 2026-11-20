import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch


class TestDispatchQuantities(TestCase):
	def setUp(self):
		def fail(message):
			raise ValueError(message)

		frappe = SimpleNamespace(_=str, throw=fail)
		utils = SimpleNamespace(flt=lambda value, precision=None: (
			round(float(value or 0), precision) if precision is not None else float(value or 0)
		))
		root = Path(__file__).resolve().parents[1]
		spec = importlib.util.spec_from_file_location("dispatch_under_test", root / "dispatch.py")
		self.dispatch = importlib.util.module_from_spec(spec)
		with patch.dict("sys.modules", {
			"frappe": frappe, "frappe.utils": utils,
			"warehouse_manager.stock_queries": SimpleNamespace(active_log=lambda alias: alias),
		}):
			spec.loader.exec_module(self.dispatch)
		self.item = SimpleNamespace(name="TEST-ITEM", item_name="Test Item", stock_uom="Set", uoms=[])

	def line(self, uom, qty, factor=1):
		return SimpleNamespace(
			uom=uom, qty=qty, stock_uom=self.item.stock_uom, conversion_factor=factor,
			stock_qty=qty * factor, item_name=self.item.item_name,
		)

	def test_carton_delivery_counts_one_scan_regardless_of_contents(self):
		progress = self.dispatch.get_item_target(self.item, [self.line("Carton", 2, 48)])
		self.assertEqual(progress["qty"], 2)
		self.assertEqual(progress["uom"], "CTN")
		self.assertEqual(self.dispatch.carton_quantity(progress, 48, "Set"), 1)

	def test_set_delivery_counts_carton_contents(self):
		progress = self.dispatch.get_item_target(self.item, [self.line("Set", 48)])
		self.assertEqual(progress["qty"], 48)
		self.assertEqual(self.dispatch.carton_quantity(progress, 48, "Set"), 48)
		self.assertEqual(self.dispatch.carton_quantity(progress, 48, None), 48)

	def test_mixed_line_units_are_combined_in_the_stock_unit(self):
		progress = self.dispatch.get_item_target(self.item, [self.line("Carton", 1, 48), self.line("Set", 24)])
		self.assertEqual(progress["qty"], 72)
		self.assertEqual(progress["uom"], "Set")
		self.assertEqual(self.dispatch.carton_quantity(progress, 1, "Carton"), 48)

	def test_packing_conversion_is_used_where_units_differ(self):
		self.item.uoms = [SimpleNamespace(uom="Dozen", conversion_factor=12)]
		progress = self.dispatch.get_item_target(self.item, [self.line("Set", 48)])
		self.assertEqual(self.dispatch.carton_quantity(progress, 4, "Dozen"), 48)
		with self.assertRaisesRegex(ValueError, "UOM conversion"):
			self.dispatch.carton_quantity(progress, 1, "Bag")

	def test_fractional_carton_target_is_rejected(self):
		with self.assertRaisesRegex(ValueError, "whole numbers"):
			self.dispatch.get_item_target(self.item, [self.line("Carton", 0.5, 48)])
