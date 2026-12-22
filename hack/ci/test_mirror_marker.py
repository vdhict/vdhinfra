#!/usr/bin/env python3
"""marker.py measures the lag of the standby mirror: every fault must leave the marker time old, never fresh."""
import importlib.util
import pathlib
import unittest
from unittest import mock

CANARY = pathlib.Path(__file__).parents[2] / "kubernetes/main/apps/minio-canary"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


marker = load("marker", CANARY / "mirror-alarm/app/marker.py")
s3lib = load("s3lib", CANARY / "switch/app/s3lib.py")


class Server:
    def __init__(self, status=200, body=b"", error=None):
        self.status, self.body, self.error, self.calls = status, body, error, []

    def request(self, method, path, body=b""):
        self.calls.append((method, path, body))
        if self.error:
            raise self.error
        return self.status, self.body


class Marker(unittest.TestCase):
    def measure(self, destination, source=None):
        seen = {"cnpg": 1700000000}
        with mock.patch.object(marker.time, "time", return_value=1700000500.0), mock.patch("builtins.print"):
            marker.measure(source or Server(), destination, seen)
        return seen["cnpg"]

    def test_fresh_marker_is_taken(self):
        source = Server()
        self.assertEqual(self.measure(Server(body=b"1700000490"), source), 1700000490)
        self.assertEqual(source.calls, [("PUT", "/cnpg/mirror-marker", b"1700000500")])

    def test_faults_keep_the_old_time(self):
        for bad in (Server(status=404), Server(status=503, body=b"1700000490"), Server(body=b""), Server(body=b"x"),
                    Server(body=b"1700009999"), Server(error=ConnectionRefusedError()), Server(error=TimeoutError())):
            self.assertEqual(self.measure(bad), 1700000000)

    def test_source_down_still_reads_the_destination(self):
        self.assertEqual(self.measure(Server(body=b"1700000200"), Server(error=ConnectionRefusedError())), 1700000200)

    def test_page_names_every_bucket_also_never_seen(self):
        page = marker.page({"cnpg": 1700000490, "forge": 0})
        self.assertIn('silo_mirror_marker_timestamp_seconds{bucket="cnpg"} 1700000490\n', page)
        self.assertIn('silo_mirror_marker_timestamp_seconds{bucket="forge"} 0\n', page)

    def test_signature_equals_the_client_proven_on_the_cluster(self):
        """s3lib.py signed every request of proof points 1 and 2 against real MinIO and Silo."""
        sent = {}

        class Conn:
            def __init__(self, *_, **__):
                pass

            def request(self, _method, _path, body=b"", headers=None):
                sent.update(headers)

            def getresponse(self):
                return mock.Mock(status=200, read=lambda: b"")

            def close(self):
                pass

        now = marker.datetime.datetime(2026, 12, 22, 20, 0, tzinfo=marker.datetime.timezone.utc)
        client = marker.S3("http://127.0.0.1:9100", "u", "p")
        client.kind = Conn
        with mock.patch.object(marker.datetime, "datetime", mock.Mock(now=lambda _tz: now)):
            client.request("PUT", "/cnpg/mirror-marker", b"1700000500")
            want = s3lib.S3("127.0.0.1", "u", "p", port=9100)._headers(
                "PUT", "/cnpg/mirror-marker", "", s3lib.sha(b"1700000500"))
        self.assertEqual(sent, want)


if __name__ == "__main__":
    unittest.main()
