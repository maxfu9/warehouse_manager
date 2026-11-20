import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, now_datetime

from warehouse_manager.dispatch import carton_quantity, get_delivery_note_progress, scanner_progress


CANCELLED_STATUS = "Cancelled"


class StockLog(Document):
	def before_validate(self):
		previous = self.get_doc_before_save()
		operator = frappe.session.user if frappe.session.user != "Guest" else None

		self.recorded_by = previous.recorded_by if previous else operator
		self.reversed_by = previous.reversed_by if previous else None
		self.reversed_at = previous.reversed_at if previous else None
		if self.movement_status == CANCELLED_STATUS and (not previous or previous.movement_status != CANCELLED_STATUS):
			self.reversed_by = operator
			self.reversed_at = now_datetime()

	def validate(self):
		self.normalize_values()
		if self.type == "In" and self.delivery_note:
			frappe.throw(_("Inbound scans cannot be linked to a Delivery Note"))
		if self.type == "Out" and self.delivery_note:
			from warehouse_manager.stock_queries import lock_delivery_note

			lock_delivery_note(self.delivery_note)
		self.validate_item()
		self.validate_quantity()
		self.validate_party_context()
		self.validate_delivery_note()
		self.validate_carton_sequence()

	def after_insert(self):
		self.sync_carton_status()

	def on_update(self):
		if self.carton_no:
			from warehouse_manager.api import sync_carton_status_from_latest_log

			sync_carton_status_from_latest_log(self.carton_no)

	def is_status_only_update(self):
		if self.is_new():
			return False
		fields_that_change_stock = ("type", "carton_no", "item", "qty", "uom", "delivery_note", "source_type")
		return self.has_value_changed("movement_status") and not any(
			self.has_value_changed(fieldname) for fieldname in fields_that_change_stock
		)

	def normalize_values(self):
		if self.type:
			self.type = self.type.strip().title()
		if self.type not in {"In", "Out"}:
			frappe.throw(_("Stock Log Type must be either In or Out"))

		if not self.scan_time:
			self.scan_time = now_datetime()
		if not self.movement_status:
			self.movement_status = "Logged"

		if self.carton_no:
			self.carton_no = self.carton_no.strip()

	def validate_item(self):
		if not frappe.db.exists("Item", self.item):
			frappe.throw(_("Item {0} does not exist").format(self.item))

		item = frappe.db.get_value("Item", self.item, ["disabled", "is_stock_item", "stock_uom"], as_dict=True)
		if item.disabled:
			frappe.throw(_("Item {0} is disabled").format(self.item))
		if not item.is_stock_item:
			frappe.throw(_("Item {0} is not a stock item").format(self.item))
		if not self.uom:
			self.uom = item.stock_uom

	def validate_quantity(self):
		if flt(self.qty) <= 0:
			frappe.throw(_("Quantity must be greater than zero"))

	def validate_party_context(self):
		if self.type == "Out" and self.source_type:
			self.source_type = None
		if self.type == "Out" and self.supplier:
			self.supplier = None

		if self.type == "In" and self.source_type == "Purchase" and not self.supplier:
			frappe.throw(_("Supplier is required for purchase receipts"))
		if self.type == "In" and self.source_type == "Return Stock" and not self.customer:
			frappe.throw(_("Customer is required for return stock receipts"))

	def validate_delivery_note(self):
		if self.type != "Out":
			self.delivery_note = None
			return
		if not self.delivery_note or self.movement_status == CANCELLED_STATUS:
			return
		if self.is_status_only_update() and self.get_doc_before_save().movement_status != CANCELLED_STATUS:
			return
		dn = frappe.db.get_value("Delivery Note", self.delivery_note, ["docstatus", "customer", "is_return"], as_dict=True)
		if not dn or dn.docstatus == 2:
			frappe.throw(_("Delivery Note {0} is missing or cancelled").format(self.delivery_note))
		if dn.is_return:
			frappe.throw(_("A return Delivery Note cannot be picked for outbound dispatch."))

		progress = get_delivery_note_progress(self.delivery_note, self.item, self.name, for_update=True)
		if not progress:
			frappe.throw(_("WRONG PRODUCT: Item {0} is not on Delivery Note {1}.").format(self.item, self.delivery_note))
		target = next(iter(progress.values()))
		remaining = flt(target["qty"] - target["scanned_qty"], 6)
		quantity = flt(carton_quantity(target, self.qty, self.uom), 6)
		if quantity <= 0 or quantity > remaining:
			frappe.throw(_("Item {0}: carton contains {1} {2}, and {3} {2} remain on Delivery Note {4}.").format(
				self.item, quantity, target["uom"], max(remaining, 0), self.delivery_note
			))
		target["scanned_qty"] = flt(target["scanned_qty"] + quantity, 6)
		target["scanned_cartons"] += 1
		self.flags.delivery_progress = scanner_progress(target)
		self.customer = dn.customer

	def validate_carton_sequence(self):
		if not self.carton_no or self.movement_status == CANCELLED_STATUS:
			return
		if self.is_status_only_update():
			return
		if frappe.db.exists("Batch QR Maker Item", {"carton_no": self.carton_no, "status": "Cancelled"}):
			frappe.throw(_("Label {0} was cancelled. Generate a new label before receiving this carton.").format(self.carton_no))

		carton = frappe.db.get_value(
			"Carton QR",
			self.carton_no,
			["name", "item", "status"],
			as_dict=True,
		)
		if not carton:
			is_batch_scan = frappe.db.exists("Batch QR Maker", self.carton_no) or frappe.db.exists("Carton QR", {"batch": self.carton_no})
			if self.type == "Out" and not is_batch_scan:
				frappe.throw(_("Carton {0} must be received before dispatch").format(self.carton_no))
			return

		if carton.item and carton.item != self.item:
			frappe.throw(_("Carton {0} belongs to Item {1}, not {2}").format(self.carton_no, carton.item, self.item))

		if self.type == "In":
			if carton.status == "In Stock":
				frappe.throw(_("Carton {0} is already In Stock").format(self.carton_no))
			if carton.status == "Dispatched" and self.source_type != "Return Stock":
				frappe.throw(_("Use Return Stock to receive dispatched carton {0}").format(self.carton_no))

		if self.type == "Out" and carton.status != "In Stock":
			frappe.throw(_("Carton {0} must be In Stock before dispatch. Current status: {1}").format(
				self.carton_no, carton.status or _("Unknown")
			))

		if self.type == "Out" and self.delivery_note:
			duplicate_scan = frappe.db.sql(
				"""
				SELECT name
				FROM `tabStock Log`
				WHERE carton_no = %(carton_no)s
					AND delivery_note = %(delivery_note)s
					AND type = 'Out'
					AND IFNULL(movement_status, 'Logged') != 'Cancelled'
					AND name != %(name)s
				LIMIT 1
				""",
				{"carton_no": self.carton_no, "delivery_note": self.delivery_note, "name": self.name or ""},
			)
			if duplicate_scan:
				frappe.throw(_("Carton {0} is already scanned against Delivery Note {1}").format(
					self.carton_no, self.delivery_note
				))

	def sync_carton_status(self):
		if not self.carton_no:
			return
		from warehouse_manager.api import sync_carton_status_from_latest_log

		sync_carton_status_from_latest_log(self.carton_no)
