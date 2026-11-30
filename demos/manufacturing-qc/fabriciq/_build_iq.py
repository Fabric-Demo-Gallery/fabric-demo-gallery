"""Build the manufacturing-QC Fabric IQ ontology package (`manufacturing_qc_ontology_package.iq`).

The `.iq` file is a ZIP with the parts the Fabric IQ accelerator wheel consumes:

    definition/entity_types.csv          ontology schema (entities + properties)
    definition/relationship_types.csv    named relationships between entities
    binding/binding_entity_types.csv     each property -> table + column (LH or Kusto)
    binding/binding_relationship_types.csv relationships -> source/target key columns
    instance_data/*.csv                  -> Lakehouse delta tables (static attributes)
    events_data/*.csv                    -> Eventhouse/Kusto tables (time-series)

It reuses the manufacturing-qc demo's own CSVs (../data/*.csv) and generates the
Scenario B traceability tables (the seal-lot recall) from traceability_seed.json.

Run:  python demos/manufacturing-qc/fabriciq/_build_iq.py
Output: demos/manufacturing-qc/fabriciq/manufacturing_qc_ontology_package.iq

Entities (11; ProductionBatch + SensorReading span Lakehouse + Eventhouse, the
seven traceability entities are Lakehouse only):
  Machine         PK machine_id;     FK production_line -> ProductionLine
  ProductionLine  PK line_id         (derived from distinct production_line values)
  ProductionBatch PK batch_id;       FK machine_id -> Machine, production_line -> ProductionLine
  SensorReading   PK reading_id;     FK machine_id -> Machine
  Supplier        PK supplier_id
  Material        PK material_id
  MaterialLot     PK lot_id;         FK supplier_id -> Supplier, material_id -> Material
  LotConsumption  PK consumption_id; FK lot_id -> MaterialLot, batch_id -> ProductionBatch
  SerialUnit      PK serial_number;  FK batch_id -> ProductionBatch, shipment_id -> Shipment
  Shipment        PK shipment_id;    FK customer_id -> Customer
  Customer        PK customer_id
"""

from __future__ import annotations

import csv
import json
import os
import random
import sys
from collections import OrderedDict, defaultdict

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "_scenarios"))
from fabriciq_common import Entity, Prop, write_iq  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "data")
OUT = os.path.join(HERE, "manufacturing_qc_ontology_package.iq")
SEED = os.path.join(HERE, "traceability_seed.json")

# Cap the time-series rows so the package stays small.
SENSOR_EVENT_CAP = 20000
# Every generated traceability table stays below this many rows.
TRACE_ROW_LIMIT = 5000

ENTITIES = [
    Entity("Machine", "machines", [
        Prop("MachineId", "machine_id", ident=True),
        Prop("MachineName", "machine_name", display=True),
        Prop("MachineType", "machine_type"),
        Prop("ProductionLine", "production_line"),
        Prop("InstallDate", "install_date", "DateTime"),
    ]),
    Entity("ProductionLine", "production_lines", [
        Prop("LineId", "line_id", ident=True, display=True),
        Prop("LineName", "line_name"),
    ]),
    Entity("ProductionBatch", "production_batches", [
        Prop("BatchId", "batch_id", ident=True, display=True),
        Prop("MachineId", "machine_id"),
        Prop("ProductionLine", "production_line"),
        Prop("Product", "product"),
        Prop("PlannedUnits", "planned_units", "BigInt"),
        Prop("FailureEvent", "failure_event", "BigInt"),
        Prop("UnitsProduced", "units_produced", "BigInt", ts=True),
        Prop("DefectCount", "defect_count", "BigInt", ts=True),
        Prop("DowntimeMinutes", "downtime_minutes", "Double", ts=True),
    ]),
    Entity("SensorReading", "sensor_readings", [
        Prop("ReadingId", "reading_id", ident=True, display=True),
        Prop("MachineId", "machine_id"),
        Prop("ProductionLine", "production_line"),
        Prop("Temperature", "temperature", "Double", ts=True),
        Prop("Pressure", "pressure", "Double", ts=True),
        Prop("Vibration", "vibration", "Double", ts=True),
        Prop("Humidity", "humidity", "Double", ts=True),
    ]),
    # Scenario B traceability, static and Lakehouse only.
    Entity("Supplier", "suppliers", [
        Prop("SupplierId", "supplier_id", ident=True),
        Prop("SupplierName", "supplier_name", display=True),
        Prop("Country", "country"),
    ]),
    Entity("Material", "materials", [
        Prop("MaterialId", "material_id", ident=True),
        Prop("MaterialName", "material_name", display=True),
        Prop("MaterialType", "material_type"),
    ]),
    Entity("MaterialLot", "material_lots", [
        Prop("LotId", "lot_id", ident=True, display=True),
        Prop("MaterialId", "material_id"),
        Prop("SupplierId", "supplier_id"),
        Prop("QuantityReceived", "quantity_received", "BigInt"),
        Prop("QualityStatus", "quality_status"),
    ]),
    Entity("LotConsumption", "lot_consumptions", [
        Prop("ConsumptionId", "consumption_id", ident=True, display=True),
        Prop("LotId", "lot_id"),
        Prop("BatchId", "batch_id"),
        Prop("QuantityUsed", "quantity_used", "BigInt"),
    ]),
    Entity("SerialUnit", "serial_units", [
        Prop("SerialNumber", "serial_number", ident=True, display=True),
        Prop("BatchId", "batch_id"),
        Prop("ShipmentId", "shipment_id"),
    ]),
    Entity("Shipment", "shipments", [
        Prop("ShipmentId", "shipment_id", ident=True, display=True),
        Prop("CustomerId", "customer_id"),
    ]),
    Entity("Customer", "customers", [
        Prop("CustomerId", "customer_id", ident=True),
        Prop("CustomerName", "customer_name", display=True),
        Prop("Country", "country"),
        Prop("Industry", "industry"),
    ]),
]

# (RelationshipName, SourceEntityTypeName, TargetEntityTypeName)
RELATIONSHIP_TYPES = [
    ("MachineOnLine", "Machine", "ProductionLine"),
    ("BatchOnMachine", "ProductionBatch", "Machine"),
    ("BatchOnLine", "ProductionBatch", "ProductionLine"),
    ("SensorReadingFromMachine", "SensorReading", "Machine"),
    ("LotFromSupplier", "MaterialLot", "Supplier"),
    ("LotOfMaterial", "MaterialLot", "Material"),
    ("ConsumptionOfLot", "LotConsumption", "MaterialLot"),
    ("ConsumptionInBatch", "LotConsumption", "ProductionBatch"),
    ("UnitFromBatch", "SerialUnit", "ProductionBatch"),
    ("UnitInShipment", "SerialUnit", "Shipment"),
    ("ShipmentToCustomer", "Shipment", "Customer"),
]

# (RelationshipName, Source, Target, SourceKeyColumnNames, TargetKeyColumnNames, SourceTableName)
# SourceKey = SOURCE entity's identifier column; TargetKey = the FK column IN THE
# SAME SOURCE TABLE that points at the target. BOTH columns live in SourceTableName,
# so lot-to-batch usage needs the LotConsumption link entity.
BINDING_RELATIONSHIP = [
    ("MachineOnLine", "Machine", "ProductionLine", "machine_id", "production_line", "machines"),
    ("BatchOnMachine", "ProductionBatch", "Machine", "batch_id", "machine_id", "production_batches"),
    ("BatchOnLine", "ProductionBatch", "ProductionLine", "batch_id", "production_line", "production_batches"),
    ("SensorReadingFromMachine", "SensorReading", "Machine", "reading_id", "machine_id", "sensor_readings"),
    ("LotFromSupplier", "MaterialLot", "Supplier", "lot_id", "supplier_id", "material_lots"),
    ("LotOfMaterial", "MaterialLot", "Material", "lot_id", "material_id", "material_lots"),
    ("ConsumptionOfLot", "LotConsumption", "MaterialLot", "consumption_id", "lot_id", "lot_consumptions"),
    ("ConsumptionInBatch", "LotConsumption", "ProductionBatch", "consumption_id", "batch_id", "lot_consumptions"),
    ("UnitFromBatch", "SerialUnit", "ProductionBatch", "serial_number", "batch_id", "serial_units"),
    ("UnitInShipment", "SerialUnit", "Shipment", "serial_number", "shipment_id", "serial_units"),
    ("ShipmentToCustomer", "Shipment", "Customer", "shipment_id", "customer_id", "shipments"),
]


def _read_csv(name: str) -> list[dict]:
    with open(os.path.join(DATA, name), newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _traceability(seed: dict, batches: list[dict]) -> dict:
    """Generate the Scenario B rows for the seed's product. Seeded, so rebuilds are identical."""
    rng = random.Random(seed["random_seed"])
    runs = sorted((b for b in batches if b["product"] == seed["product"]),
                  key=lambda b: (b["batch_start"], b["batch_id"]))

    # Each line draws every material from its own open lot, first in first out, one
    # piece per planned unit; a new lot opens when the rest cannot cover the next batch.
    lots, consumptions = [], []
    lot_count: dict[str, int] = defaultdict(int)
    open_lot: dict[tuple[str, str], dict] = {}
    for b in runs:
        need = int(b["planned_units"])
        for m in seed["materials"]:
            key = (b["production_line"], m["material_id"])
            lot = open_lot.get(key)
            if lot is None or lot["left"] < need:
                lot_count[m["material_id"]] += 1
                size = rng.choice(m["lot_sizes"])
                lot = {"lot_id": f"{m['lot_prefix']}-{lot_count[m['material_id']]:04d}",
                       "material_id": m["material_id"], "supplier_id": rng.choice(m["supplier_ids"]),
                       "quantity": size, "left": size}
                lots.append(lot)
                open_lot[key] = lot
            lot["left"] -= need
            consumptions.append([f"LC-{len(consumptions) + 1:05d}", lot["lot_id"], b["batch_id"], need])

    # A capped sample of serialized units per batch, not every unit produced.
    units = []
    for b in runs:
        for _ in range(rng.randint(*seed["serials_per_batch"])):
            units.append([f"VQ-{len(units) + 1:06d}", b["batch_id"]])

    # A shipment carries one or two consecutive batches of one line to one customer.
    by_line: dict[str, list[dict]] = defaultdict(list)
    for b in runs:
        by_line[b["production_line"]].append(b)
    loads = []
    for line in sorted(by_line):
        seq, i = by_line[line], 0
        while i < len(seq):
            group = seq[i:i + rng.randint(*seed["batches_per_shipment"])]
            i += len(group)
            loads.append((group[0]["batch_start"], line, [g["batch_id"] for g in group],
                          rng.choice(seed["customers"])["customer_id"]))
    loads.sort(key=lambda load: (load[0], load[1]))
    shipments, shipment_of = [], {}
    for n, (_, _, batch_ids, customer_id) in enumerate(loads, 1):
        shipments.append([f"SHP-{n:04d}", customer_id])
        for batch_id in batch_ids:
            shipment_of[batch_id] = shipments[-1][0]
    for unit in units:
        unit.append(shipment_of[unit[1]])

    return {"lots": lots, "consumptions": consumptions, "units": units, "shipments": shipments}


def _story_questions(seed: dict, trace: dict) -> list[tuple[str, str]]:
    """Answer the story questions from the generated rows: traversal + filter + count or list."""
    story = seed["story"]
    serial, seal_lot = story["complaint_serial"], story["seal_lot_id"]
    material_type = {m["material_id"]: m["material_type"] for m in seed["materials"]}
    supplier_name = {s["supplier_id"]: s["supplier_name"] for s in seed["suppliers"]}
    customer_name = {c["customer_id"]: c["customer_name"] for c in seed["customers"]}
    lots = {lot["lot_id"]: lot for lot in trace["lots"]}
    unit_batch = {unit[0]: unit[1] for unit in trace["units"]}

    # Backward: serial unit -> batch -> consumed seal lot -> supplier.
    if serial not in unit_batch:
        raise ValueError(f"Story serial {serial} is not a generated serial unit.")
    seal_lots = sorted({c[1] for c in trace["consumptions"]
                        if c[2] == unit_batch[serial] and material_type[lots[c[1]]["material_id"]] == "Seal"})
    supplier_id = lots[seal_lots[0]]["supplier_id"] if seal_lots else None
    if seal_lots != [seal_lot] or supplier_id != story["seal_supplier_id"]:
        raise ValueError(f"Story mismatch: serial {serial} traces to seal lots {seal_lots} from {supplier_id}, "
                         f"the seed expects {seal_lot} from {story['seal_supplier_id']}.")

    # Forward: seal lot -> batches -> serial units -> shipments -> customers.
    lot_batches = {c[2] for c in trace["consumptions"] if c[1] == seal_lot}
    lot_units = [unit for unit in trace["units"] if unit[1] in lot_batches]
    customer_of = dict(trace["shipments"])
    customers = sorted({customer_name[customer_of[unit[2]]] for unit in lot_units})
    return [
        (f"Which supplier provided the material lot with material type Seal that was consumed by the production batch "
         f"that built serial unit {serial}?",
         f"{supplier_name[supplier_id]} (seal lot {seal_lot})"),
        (f"How many serial units were built in production batches that consumed seal lot {seal_lot}?",
         f"{len(lot_units)} serial units"),
        (f"What are the names of the customers that received serial units built from seal lot {seal_lot}?",
         f"{len(customers)} customers: {', '.join(customers)}"),
    ]


def build() -> None:
    with open(SEED, encoding="utf-8") as f:
        seed = json.load(f)

    # ── Read the manufacturing demo's own data ───────────────────────────────
    machines = _read_csv("equipment_catalog.csv")
    batches = _read_csv("production_batches.csv")
    sensors = _read_csv("sensor_readings.csv")

    # ProductionLine: derive distinct lines from machines + batches.
    line_ids: "OrderedDict[str, None]" = OrderedDict()
    for m in machines:
        if m["production_line"]:
            line_ids.setdefault(m["production_line"], None)
    for b in batches:
        if b["production_line"]:
            line_ids.setdefault(b["production_line"], None)

    sensors_capped = sensors[:SENSOR_EVENT_CAP]
    trace = _traceability(seed, batches)
    on_hold = seed["story"]["seal_lot_id"]

    # ProductionBatch and SensorReading: static identity + attrs in LH; the measures
    # as time-series in EH (batches keyed by batch_end).
    instance_tables = {
        "machines": (["machine_id", "machine_name", "machine_type", "production_line", "install_date"],
                     [[m["machine_id"], m["machine_name"], m["machine_type"], m["production_line"], m["install_date"]] for m in machines]),
        "production_lines": (["line_id", "line_name"], [[lid, lid] for lid in line_ids]),
        "production_batches": (["batch_id", "machine_id", "production_line", "product", "planned_units", "failure_event"],
                               [[b["batch_id"], b["machine_id"], b["production_line"], b["product"], b["planned_units"], b["failure_event"]] for b in batches]),
        "sensor_readings": (["reading_id", "machine_id", "production_line"],
                            [[s["reading_id"], s["machine_id"], s["production_line"]] for s in sensors_capped]),
    }
    trace_tables = {
        "suppliers": (["supplier_id", "supplier_name", "country"],
                      [[s["supplier_id"], s["supplier_name"], s["country"]] for s in seed["suppliers"]]),
        "materials": (["material_id", "material_name", "material_type"],
                      [[m["material_id"], m["material_name"], m["material_type"]] for m in seed["materials"]]),
        "material_lots": (["lot_id", "material_id", "supplier_id", "quantity_received", "quality_status"],
                          [[lot["lot_id"], lot["material_id"], lot["supplier_id"], lot["quantity"],
                            "On hold" if lot["lot_id"] == on_hold else "Released"] for lot in trace["lots"]]),
        "lot_consumptions": (["consumption_id", "lot_id", "batch_id", "quantity_used"], trace["consumptions"]),
        "serial_units": (["serial_number", "batch_id", "shipment_id"], trace["units"]),
        "shipments": (["shipment_id", "customer_id"], trace["shipments"]),
        "customers": (["customer_id", "customer_name", "country", "industry"],
                      [[c["customer_id"], c["customer_name"], c["country"], c["industry"]] for c in seed["customers"]]),
    }
    for name, (_, rows) in trace_tables.items():
        if len(rows) >= TRACE_ROW_LIMIT:
            raise ValueError(f"{name} has {len(rows)} rows; traceability tables must stay below {TRACE_ROW_LIMIT}.")
    questions = _story_questions(seed, trace)
    instance_tables.update(trace_tables)

    events_tables = {
        "production_batches": (["batch_id", "timestamp_utc", "units_produced", "defect_count", "downtime_minutes"],
                               [[b["batch_id"], b["batch_end"], b["units_produced"], b["defect_count"], b["downtime_minutes"]] for b in batches]),
        "sensor_readings": (["reading_id", "timestamp_utc", "temperature", "pressure", "vibration", "humidity"],
                            [[s["reading_id"], s["reading_timestamp"], s["temperature"], s["pressure"], s["vibration"], s["humidity"]] for s in sensors_capped]),
    }

    write_iq(OUT, ENTITIES, RELATIONSHIP_TYPES, BINDING_RELATIONSHIP, instance_tables, events_tables)
    print(f"  Machines: {len(machines)}  Lines: {len(line_ids)}")
    print(f"  ProductionBatch: {len(batches)} static / {len(batches)} events")
    print(f"  SensorReading: {len(sensors_capped)} (capped from {len(sensors)})")
    print("  Traceability: " + "  ".join(f"{name}: {len(rows)}" for name, (_, rows) in trace_tables.items()))
    print("Story questions (Scenario B, seal-lot recall):")
    for q, a in questions:
        print(f"  {q}\n    -> {a}")


if __name__ == "__main__":
    build()
