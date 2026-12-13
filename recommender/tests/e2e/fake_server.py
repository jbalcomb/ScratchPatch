"""Fake Deezer, MusicBrainz, model host and preview CDN, with injected failures."""
import json, os, random, re, socket, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

FAULTS = float(os.environ.get("FAULTS", "0.25"))
rng = random.Random(42)
lock = threading.Lock()
stats = {}
ARTISTS = list(range(1, 11))
LIST_SONGS = {i: (f"Song {i}", (i % 10) + 1) for i in range(1, 31)}   # deezer id -> (title, artist)

def track(tid):
    if tid in LIST_SONGS:
        title, a = LIST_SONGS[tid]
    else:
        title, a = f"Pool Track {tid}", tid // 100
    return {"id": tid, "title": title, "artist": {"id": a, "name": f"Artist {a}"}, "rank": 1000 + tid,
            "bpm": 120.0 if tid % 3 else 0, "gain": -8.0, "isrc": f"XXA11{tid:07d}", "readable": True,
            "release_date": "2020-01-01", "preview": f"http://127.0.0.1:9911/preview/{tid}.mp3"}

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass

    def fault(self, kind_ok):
        with lock:
            r = rng.random()
        if r >= FAULTS:
            return None
        kinds = ["503", "reset", "cut", "html"] + (["quota"] if kind_ok else [])
        with lock:
            k = rng.choice(kinds)
            stats[k] = stats.get(k, 0) + 1
        return k

    def send(self, status, body, ctype="application/json", headers=()):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_fault(self, k, body=b'{"x": 1}'):
        if k == "503":
            return self.send(503, b"busy", headers=[("Retry-After", "0")])
        if k == "reset":
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
            self.connection.close()
            return
        if k == "cut":
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body) + 5000))
            self.end_headers()
            self.wfile.write(body[: max(1, len(body) // 2)])
            self.wfile.flush()
            self.connection.close()
            return
        if k == "html":
            return self.send(200, b"<html>Down for maintenance</html>", "text/html")
        if k == "quota":
            return self.send(200, b'{"error": {"type": "Exception", "message": "Quota limit exceeded", "code": 4}}')

    def do_GET(self):
        u = urlparse(self.path)
        p, q = u.path, parse_qs(u.query)
        with lock:
            stats["requests"] = stats.get("requests", 0) + 1
        if p.startswith("/models/"):
            name = os.path.basename(p)
            path = os.environ.get("E2E", "/tmp/e2e") + "/models/" + name
            if not os.path.exists(path):
                return self.send(404, b"not found", "text/plain")
            data = open(path, "rb").read()
            k = self.fault(False)
            if k and k != "html":
                return self.do_fault(k, data)
            rng_h = self.headers.get("Range")
            if rng_h:
                start = int(re.match(r"bytes=(\d+)-", rng_h).group(1))
                if start >= len(data):
                    return self.send(416, b"", "text/plain")
                self.send_response(206)
                self.send_header("Content-Length", str(len(data) - start))
                self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                self.end_headers()
                self.wfile.write(data[start:])
                return
            return self.send(200, data, "application/octet-stream")
        if p.startswith("/preview/"):
            tid = int(re.search(r"(\d+)", p).group(1))
            data = open(os.environ.get("E2E", "/tmp/e2e") + f"/previews/{tid % 6}.mp3", "rb").read()
            k = self.fault(False)
            if k in ("reset", "cut", "503"):
                return self.do_fault(k, data)
            return self.send(200, data, "audio/mpeg")
        k = self.fault(p.startswith("/deezer"))
        if k:
            return self.do_fault(k, b'{"data": []}')
        body = self.route(p, q)
        if body is None:
            return self.send(404, b'{"error": "not found"}')
        return self.send(200, json.dumps(body).encode())

    def route(self, p, q):
        m = re.match(r"/deezer/track/isrc:XXA11(\d+)$", p)
        if m:
            tid = int(m.group(1))
            return track(tid) if tid in LIST_SONGS else {"error": {"type": "DataException", "message": "no data", "code": 800}}
        m = re.match(r"/deezer/track/(\d+)$", p)
        if m:
            return track(int(m.group(1)))
        if p == "/deezer/search/track":
            qq = q.get("q", [""])[0]
            m = re.search(r"Song (\d+)", qq)
            if m and int(m.group(1)) in LIST_SONGS:
                return {"data": [track(int(m.group(1)))]}
            return {"data": []}
        m = re.match(r"/deezer/artist/(\d+)/top$", p)
        if m:
            a = int(m.group(1))
            mine = [t for t, (_, aa) in LIST_SONGS.items() if aa == a][:2]
            return {"data": [track(t) for t in mine] + [track(a * 100 + k) for k in range(1, 9)]}
        m = re.match(r"/deezer/artist/(\d+)/related$", p)
        if m:
            a = int(m.group(1))
            return {"data": [{"id": 20 + a * 3 + k} for k in range(3)] + [{"id": (a % 10) + 1}]}
        m = re.match(r"/mb/isrc/(\w+)$", p)
        if m:
            return {"recordings": [{"id": "rec-" + m.group(1)}]}
        m = re.match(r"/mb/recording/([\w-]+)$", p)
        if m:
            return {"id": m.group(1), "artist-credit": [{"artist": {"id": "art-1"}}], "genres": [{"name": "house", "count": 2}]}
        m = re.match(r"/mb/artist/([\w-]+)$", p)
        if m:
            return {"genres": [{"name": "nu-disco", "count": 3}]}
        return None

if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", 9911), H)
    def report():
        import time
        while True:
            time.sleep(30)
            print(json.dumps(stats), flush=True)
    threading.Thread(target=report, daemon=True).start()
    srv.serve_forever()
