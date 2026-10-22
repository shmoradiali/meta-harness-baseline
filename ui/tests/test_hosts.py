"""Offline tests for the UI server's trust check (server.Handler._trusted): the page through a port
forward, which may put it at another local port (VS Code's, ssh -L), and never a foreign name.

    python -m unittest discover -s ui/tests -p test_hosts.py -v
"""

import http.client
import sys
import threading
import types
import unittest
from pathlib import Path

UI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(UI.parent / "runner"))
sys.path.append(str(UI))

import server


class LoopbackPortTests(unittest.TestCase):
    def test_a_loopback_name_with_any_port_or_none_names_this_machine(self):
        for host, port in (("127.0.0.1:8766", "8766"), ("localhost:51234", "51234"), ("LocalHost:80", "80"),
                           ("[::1]:9000", "9000"), ("localhost", ""), ("[::1]", "")):
            with self.subTest(host=host):
                self.assertEqual(server.loopback_port(host), port)

    def test_any_other_name_does_not(self):
        for host in ("evil.example", "evil.example:8766", "localhost.evil.example:8766", "127.0.0.1.nip.io:8766",
                     "10.0.0.5:8766", "", None, "localhost:87a6", ":8766"):
            with self.subTest(host=host):
                self.assertIsNone(server.loopback_port(host))


class TrustTests(unittest.TestCase):
    """Requests on a real socket, Host and Origin as a browser behind a port forward sends them."""

    @classmethod
    def setUpClass(cls):
        cls.server = server.Server(("127.0.0.1", 0), types.SimpleNamespace(), "a-token")
        cls.port = cls.server.server_port
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def status(self, method, path, headers, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for name, value in headers.items():
                connection.putheader(name, value)
            data = body.encode() if body is not None else None
            if data is not None:
                connection.putheader("Content-Length", str(len(data)))
            connection.endheaders(data)
            return connection.getresponse().status
        finally:
            connection.close()

    def test_the_page_loads_at_the_servers_port_and_through_a_forward_at_another(self):
        for host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}", "localhost:51234", "127.0.0.1:9000",
                     "[::1]:9000"):
            with self.subTest(host=host):
                self.assertEqual(self.status("GET", "/static/api.js", {"Host": host}), 200)

    def test_a_foreign_host_is_refused_whatever_its_port(self):
        for host in ("evil.example", f"evil.example:{self.port}", f"localhost.evil.example:{self.port}",
                     f"127.0.0.1.nip.io:{self.port}"):
            with self.subTest(host=host):
                self.assertEqual(self.status("GET", "/static/api.js", {"Host": host}), 403)

    def test_a_call_from_another_origin_is_refused_even_on_this_machine(self):
        host = "localhost:51234"  # the page through a forward at local port 51234
        refused = ("http://evil.example", "http://localhost:51235", "https://localhost:51234",
                   "http://localhost.evil.example:51234")
        for origin in refused:
            with self.subTest(origin=origin):
                status = self.status("POST", "/api/export", {"Host": host, "Origin": origin,
                                                             "Content-Type": "application/json"}, "{}")
                self.assertEqual(status, 403)
        # Its own origin, by either loopback name, passes the check and meets the token's (401).
        for origin in (f"http://{host}", "http://127.0.0.1:51234"):
            with self.subTest(origin=origin):
                status = self.status("POST", "/api/export", {"Host": host, "Origin": origin,
                                                             "Content-Type": "application/json"}, "{}")
                self.assertEqual(status, 401)


if __name__ == "__main__":
    unittest.main()
