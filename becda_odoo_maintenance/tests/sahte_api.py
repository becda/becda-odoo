"""Sahte Becda API'si (yalnız testler için, 127.0.0.1 üzerinde).

cevaplar: {karar: (kod, auto_approved)}. Listede olmayan karar için "no_suggestion" döner.
mod: 'ok' | 'yavas' | '500' | 'yonlendir' | 'salt_okunur'. Gelen istekler .istekler listesine yazılır (başlıklarla).
"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class SahteApi:
    def __init__(self, mod="ok", gecikme=3.0, cevaplar=None, yonlendir=None):
        self.mod = mod
        self.gecikme = gecikme
        self.cevaplar = dict(cevaplar or {})
        self.yonlendir = yonlendir
        self.istekler = []
        self.is_durumu = "done"
        sahte = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _yanit(self, kod, govde, basliklar=None):
                ham = json.dumps(govde).encode()
                try:
                    self.send_response(kod)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(ham)))
                    for k, v in (basliklar or {}).items():
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(ham)
                except OSError:
                    pass

            def _isle(self):
                n = int(self.headers.get("Content-Length") or 0)
                govde = json.loads(self.rfile.read(n) or b"{}") if n else {}
                sahte.istekler.append({
                    "method": self.command, "path": self.path, "body": govde,
                    "client": self.headers.get("X-Becda-Client"), "auth": self.headers.get("Authorization"),
                    "idem": self.headers.get("Idempotency-Key")})
                if sahte.mod == "yavas":
                    time.sleep(sahte.gecikme)
                if sahte.mod == "500":
                    return self._yanit(500, {"error": {"code": "internal_error", "message": "boom"}})
                if sahte.mod == "yonlendir":
                    return self._yanit(302, {}, {"Location": (sahte.yonlendir or "https://example.invalid") + self.path})
                if sahte.mod == "salt_okunur" and self.command == "POST" and not self.path.endswith("/predict"):
                    return self._yanit(403, {"error": {"code": "read_only_key", "message": "This key is read-only."}})
                if self.path.endswith("/predict"):
                    karar = (govde.get("fields") or {}).get("decision")
                    if karar not in sahte.cevaplar:
                        return self._yanit(200, {"code": None, "confidence": 0.0, "auto_approved": False,
                                                 "route": "no_suggestion", "reason": "No similar past decisions."})
                    kod, oto = sahte.cevaplar[karar]
                    return self._yanit(200, {
                        "code": kod, "confidence": 0.97 if oto else 0.55, "auto_approved": oto,
                        "route": "confident" if oto else "ask_human",
                        "reason": "Consistent with your past approved decisions." if oto else "Please check this one.",
                        "audit": False, "alarm": False, "code_change_notice": False, "cold_start": False})
                if self.path.endswith("/rollback"):
                    return self._yanit(202, {"job_id": "j1", "status": "accepted"})
                if "/jobs/" in self.path:
                    return self._yanit(200, {"job_id": "j1", "type": "rollback", "status": sahte.is_durumu})
                if self.path.endswith("/learn-batch"):
                    recs = govde.get("records") or []
                    return self._yanit(200, {"processed": len(recs), "succeeded": len(recs),
                                             "results": [{"index": i, "status": "learned"} for i in range(len(recs))]})
                if self.path.endswith("/whoami"):
                    return self._yanit(200, {"tenant_id": "t", "read_only": sahte.mod == "salt_okunur"})
                return self._yanit(200, {"status": "learned", "observations": 1})

            do_GET = do_POST = _isle

        self.sunucu = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.sunucu.daemon_threads = True
        self.adres = "http://127.0.0.1:%s" % self.sunucu.server_port
        self._th = threading.Thread(target=self.sunucu.serve_forever, daemon=True)
        self._th.start()

    def yollar(self, son):
        return [i for i in self.istekler if i["path"].endswith(son)]

    def kapat(self):
        self.sunucu.shutdown()
        self.sunucu.server_close()
        self._th.join(timeout=3)
