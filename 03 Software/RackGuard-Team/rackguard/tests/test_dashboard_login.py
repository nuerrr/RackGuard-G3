import http.client
import json
import secrets
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import mobile_api
import mobile_dashboards


class DashboardLoginTests(unittest.TestCase):
    def start(self, live=False):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = {"RACKGUARD_MODE": "live" if live else "simulation", "GRAFANA_HOST_PORT":"12345"}
        api = mobile_api.Gateway(env,Path(folder.name)/'test.db',None if live else secrets.token_hex(12),
                                 usb_role="HVAC" if live else None)
        server = mobile_api.ThreadingHTTPServer(("127.0.0.1",0),mobile_api.handler(api))
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_port
        origin = f"http://127.0.0.1:{self.port}"
        api.grafana = mobile_dashboards.dashboard_links(env,"http://127.0.0.1:18765" if live else origin+"/grafana")
        api.handoff = mobile_dashboards.ViewerHandoff(origin,"viewer-fixture","private-fixture")
        self.api = api
        self.auth = {"Authorization":"Bearer "+(api.usb_code if live else api.demo_codes["IT"])}

    def post(self,path,body="{}",headers=None):
        c = http.client.HTTPConnection("127.0.0.1",self.port,timeout=5)
        try:
            c.request("POST",path,body,headers or {})
            r=c.getresponse()
            return r.status,r.headers,r.read()
        finally:
            c.close()

    def grant(self):
        code,headers,body=self.post("/v1/dashboard-ticket",headers=self.auth)
        self.assertEqual(code,200)
        self.assertEqual(headers["Cache-Control"],"no-store")
        data=json.loads(body)
        self.assertEqual(set(data),{"ticket"})
        return "ticket="+data["ticket"]

    def test_bearer_required_role_and_target_are_not_client_options(self):
        self.start()
        self.assertEqual(self.post("/v1/dashboard-ticket")[0],401)
        self.assertEqual(self.post("/v1/dashboard-ticket",'{"role":"MANAGER"}',self.auth)[0],400)
        self.api.handoff = None
        self.assertEqual(self.post("/v1/dashboard-ticket",headers=self.auth)[0],403)
        self.assertEqual(self.post("/grafana/session")[0],404)

    def test_simulation_ticket_single_use_scoped_cookie(self):
        self.start()
        form = self.grant()
        with patch.object(self.api.handoff,"viewer_cookies",return_value={"grafana_session":"fixture"}) as login:
            code,headers,body = self.post("/grafana/session",form)
            self.assertEqual(code,303)
            self.assertEqual(headers["Location"],self.api.grafana["IT"])
            self.assertNotIn(form[7:],str(headers))
            self.assertIn("Path=/grafana/",headers["Set-Cookie"])
            self.assertIn("HttpOnly",headers["Set-Cookie"])
            self.assertFalse(body)
            self.assertEqual(self.post("/grafana/session",form)[0],403)
            login.assert_called_once_with("12345")

    def test_expired_and_foreign_requests_are_rejected(self):
        self.start()
        form=self.grant()
        for key in ("Host","Origin"):
            self.assertEqual(self.post("/grafana/session",form,{key:"other.invalid"})[0],403)
        with patch.object(mobile_dashboards.time,"monotonic",return_value=time.monotonic()+31):
            self.assertEqual(self.post("/grafana/session",form)[0],403)

    def test_live_usb_uses_local_destination_and_respects_pair_expiry(self):
        self.start(True)
        with patch.object(self.api.handoff,"viewer_cookies",return_value={"grafana_session":"fixture"}):
            code,headers,_=self.post("/grafana/session",self.grant())
            self.assertEqual(code,303)
            self.assertTrue(headers["Location"].startswith("http://127.0.0.1:18765/d/rackguard-facilities?"))
            self.assertIn("Path=/;",headers["Set-Cookie"])
            form=self.grant()
            self.api.pair_until=0
            self.assertEqual(self.post("/grafana/session",form)[0],403)
            self.assertEqual(self.post("/v1/dashboard-ticket",headers=self.auth)[0],401)

    def test_grafana_outage_allows_normal_viewer_login_only(self):
        self.start()
        with patch.object(self.api.handoff,"viewer_cookies",side_effect=TimeoutError):
            code,headers,_=self.post("/grafana/session",self.grant())
            self.assertEqual(code,303)
            self.assertEqual(headers["Location"],self.api.grafana["IT"])
            self.assertIsNone(headers.get("Set-Cookie"))
