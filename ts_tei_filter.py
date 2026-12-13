#!/usr/bin/env python3
"""HTTP proxy that drops damaged MPEG-TS packets between a TV server and its client.

Tuners set the transport_error_indicator (TEI) bit on packets they could not
repair. This proxy removes those packets, so a corrupted timestamp in one of
them never reaches ffmpeg. Everything else passes through untouched.
"""
import argparse
import http.client
import logging
import signal
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

PACKET = 188
SYNC = 0x47
CHUNK = 64 * 1024
FORWARD_REQUEST = ("User-Agent", "Authorization", "Accept", "Range")
FORWARD_RESPONSE = ("Content-Type", "Content-Disposition", "WWW-Authenticate",
                    "Location", "Cache-Control")
log = logging.getLogger("ts-tei-filter")


class TSFilter:
    """Incremental filter: feed() takes any bytes, returns clean whole packets."""

    def __init__(self):
        self.buf = bytearray()
        self.packets = 0
        self.dropped = 0
        self.skipped = 0  # bytes discarded while looking for packet alignment

    def feed(self, data):
        self.buf += data
        buf = self.buf
        out = bytearray()
        pos = 0
        end = len(buf)
        # Holding one extra byte lets us confirm alignment with the next packet.
        while pos + PACKET < end:
            if buf[pos] != SYNC or buf[pos + PACKET] != SYNC:
                pos += 1
                self.skipped += 1
                continue
            self.packets += 1
            if buf[pos + 1] & 0x80:
                self.dropped += 1
            else:
                out += buf[pos:pos + PACKET]
            pos += PACKET
        del buf[:pos]
        return bytes(out)

    def flush(self):
        """Return the final packet, if the stream ended on a whole one."""
        buf, self.buf = self.buf, bytearray()
        if len(buf) != PACKET or buf[0] != SYNC:
            return b""
        self.packets += 1
        if buf[1] & 0x80:
            self.dropped += 1
            return b""
        return bytes(buf)


class Handler(BaseHTTPRequestHandler):
    server_version = "ts-tei-filter"
    protocol_version = "HTTP/1.0"  # the connection closes when the stream ends

    def do_GET(self):
        self.proxy()

    def do_HEAD(self):
        self.proxy()

    def log_message(self, fmt, *args):
        log.debug("%s %s", self.client_address[0], fmt % args)

    def proxy(self):
        upstream = self.server.upstream
        cls = (http.client.HTTPSConnection if upstream.scheme == "https"
               else http.client.HTTPConnection)
        conn = cls(upstream.netloc, timeout=self.server.upstream_timeout)
        try:
            headers = {k: self.headers[k] for k in FORWARD_REQUEST if k in self.headers}
            try:
                conn.request(self.command, self.path, headers=headers)
                resp = conn.getresponse()
            except (OSError, http.client.HTTPException) as e:
                log.warning("upstream request failed: %s", e)
                self.send_error(502, "Upstream unavailable")
                return
            try:
                self.relay(resp)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the client stopped watching
            except (OSError, http.client.HTTPException) as e:
                log.warning("stream ended early: %s", e)
        finally:
            conn.close()

    def start(self, resp, length=None):
        self.send_response(resp.status)
        for name in FORWARD_RESPONSE:
            if resp.getheader(name):
                self.send_header(name, resp.getheader(name))
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.end_headers()

    def relay(self, resp):
        kind = (resp.getheader("Content-Type") or "").split(";")[0].strip().lower()
        if self.command == "HEAD":
            self.start(resp)
        elif "mpegurl" in kind:
            # Point the playlist's stream URLs back at this proxy.
            upstream = self.server.upstream
            here = self.headers.get("Host") or "%s:%d" % self.server.server_address[:2]
            body = resp.read().replace(
                f"{upstream.scheme}://{upstream.netloc}/".encode(),
                f"http://{here}/".encode())
            self.start(resp, len(body))
            self.wfile.write(body)
        elif kind in ("video/mp2t", "video/mpegts") and resp.status == 200:
            self.start(resp)
            self.stream(resp)
        else:
            self.start(resp, resp.getheader("Content-Length"))
            while data := resp.read1(CHUNK):
                self.wfile.write(data)

    def stream(self, resp):
        path = self.path.split("?")[0]
        ts = TSFilter()
        log.info("start %s", path)
        try:
            while data := resp.read1(CHUNK):
                clean = ts.feed(data)
                if clean:
                    self.wfile.write(clean)
            self.wfile.write(ts.flush())
        finally:
            log.info("stop %s: %d packets, %d damaged dropped, %d bytes skipped",
                     path, ts.packets, ts.dropped, ts.skipped)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, upstream, upstream_timeout=30):
        self.upstream = urlsplit(upstream)
        if self.upstream.scheme not in ("http", "https") or not self.upstream.netloc:
            raise ValueError("upstream must look like http://host:port")
        self.upstream_timeout = upstream_timeout
        super().__init__(address, Handler)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--upstream", default="http://127.0.0.1:9981",
                   help="TV server to read from (default: %(default)s)")
    p.add_argument("--listen", default="127.0.0.1",
                   help="address to listen on (default: %(default)s)")
    p.add_argument("--port", type=int, default=9983,
                   help="port to listen on (default: %(default)s)")
    p.add_argument("--timeout", type=float, default=30,
                   help="seconds to wait for upstream data (default: %(default)s)")
    p.add_argument("-v", "--verbose", action="store_true", help="log every request")
    a = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(message)s", stream=sys.stderr)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        server = Server((a.listen, a.port), a.upstream, a.timeout)
    except ValueError as e:
        p.error(str(e))
    log.info("listening on %s:%d, upstream %s", a.listen, a.port, a.upstream)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
