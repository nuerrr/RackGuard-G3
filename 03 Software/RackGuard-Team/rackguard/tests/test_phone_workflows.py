"""Offline phone regression checks. No real token, network endpoint or hardware is needed."""
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import mobile_api as api
from mobile_dashboards import dashboard_links


def stamp(age=0):
    return datetime.fromtimestamp(time.time() - age, timezone.utc).isoformat()


def reading(values, age=0):
    t = stamp(age)
    return {k: {"value": v, "at": t} for k, v in values.items()}


class PhoneTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.sqlite"
        self.gateway = api.Gateway({"RACKGUARD_MODE":"simulation"}, self.path, secrets.token_hex(12))

    def test_raw_diagnostics_are_available_to_equipment_technicians(self):
        for field, node, permitted in (
            ("rssi_dbm", "rack_02", {"IT", "HVAC", "ELEC"}),
            ("fan_pwm", "rack_02", {"IT", "HVAC", "ELEC"}),
            ("supply_pwm", "power", {"HVAC", "ELEC"}),
        ):
            for role in api.ROLE_GROUPS:
                self.assertEqual(api.field_visible(role, node, field), role in permitted)
        self.assertTrue(api.field_visible("NOC", "power", "ac1_rpm"))

    def test_server_assigns_roles_and_rejects_simulator_on_live(self):
        for role, code in self.gateway.demo_codes.items():
            self.assertEqual(self.gateway.identity("Bearer " + code)[-1], role)
        with self.assertRaises(ValueError):
            api.Gateway({"RACKGUARD_MODE":"live"}, self.path, self.gateway.demo_token)
        with self.assertRaises(ValueError):
            api.Gateway({"RACKGUARD_MODE":"simulation"}, self.path, usb_role="NOC")
        usb = api.Gateway({"RACKGUARD_MODE":"live"}, self.path, usb_role="MANAGER")
        with self.assertRaises(api.ApiError):
            usb.identity("Bearer " + self.gateway.demo_token)
        self.assertEqual(usb.identity("Bearer " + usb.usb_code)[2], "MANAGER")
        usb.pair_until = time.monotonic() - 1
        with self.assertRaises(api.ApiError):
            usb.identity("Bearer " + usb.usb_code)

    def test_dashboard_allowlist_and_roles(self):
        simulated = dashboard_links({"RACKGUARD_MODE":"simulation"}, "http://127.0.0.1:28765/grafana")
        self.assertIn("/grafana/d/rackguard-noc-simulation?", simulated["NOC_LEAD"])
        self.assertIn("rackguard-facilities-simulation", simulated["HVAC"])
        with patch.dict(os.environ, {"RG_GRAFANA_BASE_URL":"https://dashboard.example",
                                     "RG_GRAFANA_URLS": json.dumps({"IT":"http://unsafe.example",
                                                                  "SECURITY":"https://name@unsafe.example"})}):
            live = dashboard_links({"RACKGUARD_MODE":"live"})
            self.assertNotIn("IT", live)
            self.assertNotIn("SECURITY", live)
            self.assertIn("/d/rackguard-manager?", live["MANAGER"])
            self.assertNotIn("simulation", live["NOC"])

    @patch.object(time, "time", new=lambda: 1798293600.0)
    def test_latest_packet_and_offline_status(self):
        readings = {**reading({"fan_rpm":1200}, 11), **reading({"inlet_c":24.5}, 1)}
        with patch.object(self.gateway, "latest", side_effect=[readings, {}]):
            self.assertEqual(set(self.gateway.equipment("IT", "rack_01")["readings"]), {"inlet_c"})
        with patch.object(self.gateway, "latest", side_effect=[readings, reading({"online":0})]):
            node = self.gateway.equipment("IT", "rack_01")
            self.assertEqual(node["state"], "Offline")
            self.assertEqual(node["readings"], {})
        for age, state in [(29,"Online"),(30,"Stale"),(60,"Offline")]:
            with patch.object(self.gateway, "latest", side_effect=[reading({"inlet_c":24},age), {}]):
                self.assertEqual(self.gateway.equipment("NOC","rack_02")["state"], state)
        self.assertTrue(api.field_visible("SECURITY","rack_02","door_front"))
        self.assertFalse(api.field_visible("SECURITY","rack_02","inlet_c"))
        self.assertFalse(api.field_visible("HVAC","rack_01","door_rear"))

    def test_current_backup_tach_is_required(self):
        data = {"backup_on":1, "backup_rpm":1600, "backup_failed":0}
        for extra, age, expected in [({},2,True), ({"backup_rpm":0},2,False),
                                     ({"backup_rpm":120},2,False), ({"backup_failed":1},1,False),
                                     ({"backup_on":0},2,None), ({},31,None)]:
            fields = reading({**data, **extra},age)
            node = {"state":"Online","readings":fields,"at":fields["backup_on"]["at"]}
            self.assertIs(api.backup_evidence(node),expected)
        fields = reading(data)
        fields["backup_rpm"] = reading({"backup_rpm":1800},10)["backup_rpm"]
        self.assertIsNone(api.backup_evidence({"state":"Online","readings":fields,
                                                "at":fields["backup_on"]["at"]}))

    def test_stale_predictions_and_history_order(self):
        for status, age, visible in [(0,1,False),(1,130,False),(1,2,True)]:
            model = reading({"fresh":status,"eta_overheat_min":6},age)
            model.update(reading({"fan_health_pct":100},500))
            history = [{"_field":"inlet_c","_value":n,"_time":stamp(t)} for n,t in [(23,2),(22,12)]]
            with patch.object(self.gateway,"equipment",return_value={"state":"Online"}), \
                    patch.object(self.gateway,"latest",return_value=model), \
                    patch.object(self.gateway,"rows",return_value=history):
                details=self.gateway.details("IT","rack_01")
                self.assertEqual([r["value"] for r in details["history"]],[22,23])
                self.assertEqual("eta_overheat_min" in details["predictions"],visible)
                self.assertNotIn("fan_health_pct",details["predictions"])

    def test_measured_zero_or_loss_is_distinct_from_no_measurement(self):
        for mode, hours, saving, expected in [("simulation",1,8,False),("live",0,0,False),
                                             ("live",1,0,True),("live",1,-5,True)]:
            self.gateway.mode=mode
            daily = reading({"comparison_hours":hours,"baseline_wh":20,"saved_pct":saving})
            with patch.object(self.gateway,"latest",side_effect=[daily,{}]):
                result=self.gateway.energy("MANAGER")
                self.assertIs(result["is_measured"],expected)
                self.assertEqual("saved_pct" in result["today"],expected)
                if expected:
                    self.assertEqual(result["today"]["saved_pct"]["value"],saving)
        with self.assertRaises(api.ApiError):
            self.gateway.energy("IT")

    def test_warning_push_routes_deduplicates_and_prunes_dead_tokens(self):
        class Stop(BaseException):
            pass
        class Gone(Exception):
            pass
        deliveries=[]
        def send(m):
            if m.token=="unregistered":
                raise Gone
            deliveries.append((m.token, m.data["incident_id"],m.data["mode"]))
            self.assertEqual(m.android.priority,"high")
            self.assertTrue(m.notification.title)
        messaging=SimpleNamespace(Message=SimpleNamespace,AndroidConfig=SimpleNamespace,
                                  Notification=SimpleNamespace,send=send,UnregisteredError=Gone)
        g=self.gateway
        g.roles={"ops":"NOC","eng":"IT","mgr":"MANAGER","sec":"SECURITY","facility":"HVAC"}
        with closing(g.db()) as db, db:
            for token,who in [("a","ops"),("b","eng"),("c","mgr"),("d","sec"),
                              ("unregistered","facility"),("expired","ops"),("none","unknown")]:
                db.execute("INSERT INTO device VALUES (?,?,?)",(token,who,time.time()-(31*86400 if token=="expired" else 0)))
        def incident(key,targets,level="warning",active=True,age=5):
            return dict(id=key, recipients=targets, severity=level, active=active, at=stamp(age))
        events=[incident("fan",["TECH","NOC"]),incident("ac",["NOC","HVAC"],"critical"),
                incident("old",["TECH"],age=150),incident("closed",["NOC"],active=False),
                incident("silent",["SECURITY"],"info")]
        with patch.dict(sys.modules,{"firebase_admin":SimpleNamespace(messaging=messaging)}), \
                patch.object(g,"incidents",return_value=events),patch.object(api.time,"sleep",side_effect=Stop):
            def scan():
                with self.assertRaises(Stop): g.push_loop()
            scan()
            self.assertEqual(deliveries,[])
            g.mode="live"
            scan()
            scan()
        self.assertEqual(sorted(deliveries),[("a","ac","live"),("a","fan","live"),("b","fan","live")])
        with closing(g.db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM device WHERE token IN ('unregistered','expired')").fetchone()[0],0)


if __name__ == "__main__":
    unittest.main()
