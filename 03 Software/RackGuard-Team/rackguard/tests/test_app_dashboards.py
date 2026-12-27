"""Offline dashboard checks plus read-only Flux fixtures for the native test harness."""
import json
from pathlib import Path
import unittest


DASHBOARDS = Path(__file__).resolve().parents[1] / "backend/grafana/dashboards"
ROLE_FOLDERS = {
    "rackguard-noc": "NOC",
    "rackguard-facilities": "Critical Facilities",
    "rackguard-it": "IT Infrastructure",
    "rackguard-security": "Security",
    "rackguard-manager": "Management",
    "rackguard-control-room": "Control room",
}


def dashboards():
    return {doc["uid"]: doc for path in DASHBOARDS.rglob("*.json")
            for doc in [json.loads(path.read_text(encoding="utf-8"))]}


def query(doc, panel_id, ref="A"):
    panel = next(p for p in doc["panels"] if p["id"] == panel_id)
    return next(t["query"] for t in panel["targets"] if t["refId"] == ref)


class AppDashboardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = dashboards()

    def test_role_links_resolve_to_provisioned_dashboards(self):
        self.assertEqual(set(self.docs), set(ROLE_FOLDERS) | {"datacenter-monitor"})
        for uid, folder in ROLE_FOLDERS.items():
            with self.subTest(uid=uid):
                (path,) = (DASHBOARDS / folder).glob("*.json")
                doc = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(doc["uid"], uid)
                self.assertIn("rackguard", doc["tags"])
                self.assertTrue(any("rackguard" in link.get("tags", []) for link in doc["links"]))

    def test_live_and_kpi_queries_use_the_bridge_history_tag(self):
        for uid, doc in self.docs.items():
            for panel in doc["panels"]:
                for target in panel.get("targets", []):
                    with self.subTest(uid=uid, panel=panel["id"], ref=target["refId"]):
                        q = target["query"]
                        self.assertNotRegex(q, r"\br\.hist\b")
                        if '"telemetry"' in q and panel["type"] in {"stat", "gauge", "bargauge", "table"}:
                            self.assertIn("not exists r.history", q)
        for uid, number in (("rackguard-facilities", 15), ("rackguard-it", 15), ("rackguard-it", 21)):
            self.assertIn("not exists r.history", query(self.docs[uid], number))

    def test_latest_disconnect_wins_for_racks_and_doors(self):
        for uid in ("rackguard-noc", "rackguard-security"):
            q = query(self.docs[uid], 2)
            self.assertLess(q.index("last()"), q.index("r._value == 1"))
            self.assertIn("contains(value: r.node, set: online)", q)
            self.assertNotIn("range(start: -1h)", q)
        rack = query(self.docs["rackguard-noc"], 2)
        self.assertIn("range(start: -30s)", rack)
        self.assertIn('rowKey: ["node", "_time"]', rack)
        door = query(self.docs["rackguard-security"], 2)
        self.assertIn("range(start: -85s)", door)
        self.assertIn("date.sub(d: 30s", door)
        self.assertIn('on: ["node", "_time"]', door)

    def test_equipment_freshness_and_prediction_timestamps(self):
        general = self.docs["datacenter-monitor"]
        for number in (30, 31, 32, 33):
            stale, offline = (85, 150) if number == 33 else (30, 60)
            q = query(general, number)
            self.assertIn(f"date.sub(d: {stale}s", q)
            self.assertIn(f"date.sub(d: {offline}s", q)
            self.assertIn("r._value == 0", q)
        for doc in self.docs.values():
            for p in doc["panels"]:
                if p["type"] not in {"stat", "gauge", "bargauge"}:
                    continue
                q = query(doc, p["id"])
                if '"predictions"' in q:
                    self.assertIn("range(start: -120s)", q)
                    self.assertIn("fresh._value == 1 and r._time == fresh._time", q)
                if '"telemetry"' in q and 'node = "' in q:
                    self.assertIn('r._time == latest._time', q)
                    self.assertLess(q.index("latest = samples"), q.rindex("r._field =="))
                if '"predictions"' in q or ('"telemetry"' in q and 'node = "' in q):
                    self.assertIn("online._value == 1", q)
                    self.assertIn("range(start: -85s)" if 'node = "room"' in q else "range(start: -30s)", q)

    def test_savings_require_matched_comparison_time(self):
        general = self.docs["datacenter-monitor"]
        for number in (11, 53, 54, 55, 56, 57):
            q = query(general, number)
            self.assertIn('r._field == "comparison_seconds"', q)
            self.assertIn("comparison._value >= 900.0" if number == 54 else "comparison._value > 0.0", q)
            self.assertIn("r._time == comparison._time", q)
        self.assertIn("r.comparison_seconds > 0.0", query(self.docs["rackguard-manager"], 13))

    def test_resolution_overrides_the_older_severity_tagged_alert(self):
        for doc in self.docs.values():
            for p in doc["panels"]:
                if p["type"] != "table":
                    continue
                q = query(doc, p["id"])
                if '"active_alert"' in q:
                    with self.subTest(uid=doc["uid"], panel=p["id"]):
                        grouped = q.index('group(columns: ["node", "rule"])')
                        newest = q.index('sort(columns: ["_time"], desc: true) |> limit(n: 1)')
                        self.assertLess(grouped, newest)
                        self.assertLess(newest, q.index("r.active == 1"))

    def test_periods_use_expected_device_minutes_and_complete_thermal_coverage(self):
        doc = self.docs["rackguard-manager"]
        for ref in ("A", "B"):
            availability = query(doc, 3, ref)
            thermal = query(doc, 4, ref)
            for node in ("rack_01", "rack_02", "power", "room"):
                self.assertIn(f'r.node == "{node}"', availability)
            self.assertIn("fn: last, createEmpty: false", availability)
            self.assertIn("float(v: 4 * minutes)", availability)
            self.assertIn("exists r.rack_01 and exists r.rack_02", thermal)
            self.assertIn("r.observed == minutes", thermal)
            self.assertIn("r.rack_01 <= 27.0 and r.rack_02 <= 27.0", thermal)
        panel = next(p for p in doc["panels"] if p["id"] == 4)
        self.assertEqual(panel["fieldConfig"]["defaults"]["noValue"], "Insufficient coverage")


def check_flux(rows):
    """Run the actual KPI targets against Flux array data using a supplied rows(query) callback."""
    doc = dashboards()["rackguard-manager"]
    data = {3: [], 4: []}
    # Off-minute boundaries exercise alignment. The first ten minutes form the prior period.
    for i in range(20):
        stamp = f"2026-01-01T12:{i:02d}:27Z"
        for node in ("rack_01", "rack_02", "power", "room", "rack_99"):
            if node == "rack_02" and i > 11:
                continue
            online = int(node != "rack_02" or i != 11)
            data[3].append(f'{{_time: {stamp}, _measurement: "status", node: "{node}", '
                           f'_field: "online", _value: {online}}}')
        for node in ("rack_01", "rack_02", "rack_99"):
            # Flux arrays have a fixed schema. An absent history tag is a typed null.
            # Replays cover all the missing minutes and must not satisfy live coverage.
            history = '"backfill"' if node == "rack_02" and i >= 11 else 'debug.null(type: "string")'
            temp = 28.0 if node == "rack_99" or (node == "rack_02" and i == 5) else 27.0
            data[4].append(f'{{_time: {stamp}, _measurement: "telemetry", node: "{node}", '
                           f'_field: "inlet_c", _value: {temp}, history: {history}}}')
    for number, ref, expected in ((3, "A", [77.5]), (3, "B", [100.0]), (4, "A", []), (4, "B", [90.0])):
        source = ('array.from(rows: [' + ",\n".join(data[number]) + '])'
                  ' |> group(columns: ["_measurement", "_field", "node"]) |> sort(columns: ["_time"])')
        q = query(doc, number, ref).replace('from(bucket: "serverroom")', source)
        q = q.replace("v.timeRangeStart", "2026-01-01T12:10:17Z").replace("v.timeRangeStop", "2026-01-01T12:20:17Z")
        assert "from(bucket:" not in q
        imports = 'import "array"\n' + ('import "internal/debug"\n' if number == 4 else '')
        actual = [r["_value"] for r in rows(imports + q)]
        assert actual == expected, (number, ref, actual, expected)


if __name__ == "__main__":
    unittest.main()
