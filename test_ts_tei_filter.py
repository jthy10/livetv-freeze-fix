import random
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ts_tei_filter import Server, TSFilter


def packet(n, bad=False):
    return bytes([0x47, 0x80 if bad else 0, 0x31, 0x10]) + bytes([n % 64]) * 184


GOOD = b"".join(packet(n) for n in range(50))
MIXED = b"".join(packet(n) + (packet(n, True) if n % 5 == 0 else b"") for n in range(50))


class FilterTest(unittest.TestCase):
    def run_filter(self, data, size):
        f = TSFilter()
        out = b"".join(f.feed(data[i:i + size]) for i in range(0, len(data), size))
        return out + f.flush(), f

    def test_clean_stream_is_unchanged(self):
        out, f = self.run_filter(GOOD, 1000)
        self.assertEqual(out, GOOD)
        self.assertEqual((f.packets, f.dropped, f.skipped), (50, 0, 0))

    def test_damaged_packets_dropped_at_any_chunk_size(self):
        for size in (1, 7, 187, 188, 189, 4096, len(MIXED)):
            with self.subTest(size=size):
                out, f = self.run_filter(MIXED, size)
                self.assertEqual(out, GOOD)
                self.assertEqual(f.dropped, 10)

    def test_realigns_after_junk(self):
        junk = bytes(random.Random(1).choices(range(0x40), k=100))
        out, f = self.run_filter(junk + GOOD[:1880] + junk + GOOD[1880:], 500)
        # The packet right before the junk cannot be confirmed, so it is lost.
        self.assertEqual(out, GOOD[:1692] + GOOD[1880:])
        self.assertGreater(f.skipped, 0)


class Upstream(BaseHTTPRequestHandler):
    def do_GET(self):
        base = "http://127.0.0.1:%d" % self.server.server_address[1]
        kind, body, code = {
            "/list.m3u": ("audio/x-mpegurl",
                          f"#EXTM3U\n#EXTINF:-1 tvg-logo=\"https://x.test/a.png\",A\n{base}/live?p=1\n".encode(), 200),
            "/live?p=1": ("video/mp2t", MIXED, 200),
            "/guide": ("text/xml", b"<tv/>", 200),
        }.get(self.path, ("text/plain", b"no", 404))
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class ProxyTest(unittest.TestCase):
    def setUp(self):
        self.up = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        self.proxy = Server(("127.0.0.1", 0), "http://127.0.0.1:%d" % self.up.server_address[1], 5)
        for s in (self.up, self.proxy):
            threading.Thread(target=s.serve_forever, daemon=True).start()
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)
        self.base = "http://127.0.0.1:%d" % self.proxy.server_address[1]

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=5) as r:
            return r.read()

    def test_playlist_points_at_proxy_and_stream_is_filtered(self):
        text = self.get("/list.m3u").decode()
        self.assertIn("https://x.test/a.png", text)
        url = text.splitlines()[-1]
        self.assertEqual(url, self.base + "/live?p=1")
        self.assertEqual(self.get("/live?p=1"), GOOD)

    def test_other_content_and_errors_pass_through(self):
        self.assertEqual(self.get("/guide"), b"<tv/>")
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get("/missing")
        self.assertEqual(e.exception.code, 404)
        e.exception.close()

    def test_upstream_down_gives_502(self):
        self.up.shutdown()
        self.up.server_close()
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get("/guide")
        self.assertEqual(e.exception.code, 502)
        e.exception.close()


if __name__ == "__main__":
    unittest.main()
