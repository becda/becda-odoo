"""Yalnız hata senaryoları için sahte Becda API'si (zaman aşımı, 5xx, salt okunur 403). Gerçek akış testleri gerçek sunucuyla yapılır."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class SahteApi:
    """mod: 'ok' | 'ipucu' | 'yavas' | '500' | 'salt_okunur' | 'kapali'. Gelen istekleri .istekler listesine yazar."""

    def __init__(self, mod="ok", gecikme=3.0):
        self.mod = mod
        self.gecikme = gecikme
        self.istekler = []
        sahte = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _yanit(self, kod, govde):
                ham = json.dumps(govde).encode()
                try:
                    self.send_response(kod)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(ham)))
                    self.end_headers()
                    self.wfile.write(ham)
                except OSError:        # istemci zaman aşımıyla bağlantıyı kapattı
                    pass

            def _isle(self):
                n = int(self.headers.get("Content-Length") or 0)
                govde = json.loads(self.rfile.read(n) or b"{}") if n else {}
                sahte.istekler.append({"method": self.command, "path": self.path, "body": govde,
                                       "client": self.headers.get("X-Becda-Client"),
                                       "auth": self.headers.get("Authorization")})
                if sahte.mod == "yonlendir" and not self.path.startswith("/baska"):
                    self.send_response(302)
                    self.send_header("Location", "/baska" + self.path)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                if sahte.mod == "yavas":
                    time.sleep(sahte.gecikme)
                if sahte.mod == "500":
                    return self._yanit(500, {"error": {"code": "internal_error", "message": "boom"}})
                if sahte.mod == "salt_okunur" and self.command == "POST" and not self.path.endswith(("/predict", "/feedback")):
                    return self._yanit(403, {"error": {"code": "read_only_key", "message": "This key is read-only."}})
                if self.path.endswith("/predict") and sahte.mod == "ipucu":
                    return self._yanit(200, {"code": "770", "confidence": 0.55, "auto_approved": False, "route": "ask_human",
                                             "reason": "Please check this one.", "audit": False, "alarm": False,
                                             "code_change_notice": False, "cold_start": False})
                if self.path.endswith("/predict"):
                    return self._yanit(200, {"code": "770", "confidence": 0.99, "auto_approved": True, "route": "confident",
                                             "reason": "sahte", "audit": False, "alarm": False,
                                             "code_change_notice": False, "cold_start": False})
                if self.path.endswith("/whoami"):
                    return self._yanit(200, {"tenant_id": "t", "read_only": sahte.mod == "salt_okunur"})
                return self._yanit(200, {"status": "ok"})

            do_GET = do_POST = _isle

        self.sunucu = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.sunucu.daemon_threads = True
        self.adres = "http://127.0.0.1:%s" % self.sunucu.server_port
        self._th = threading.Thread(target=self.sunucu.serve_forever, daemon=True)
        self._th.start()

    def kapat(self):
        self.sunucu.shutdown()
        self.sunucu.server_close()
        self._th.join(timeout=3)
