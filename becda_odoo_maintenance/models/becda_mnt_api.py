"""Bakım eklentisinin Becda istemcisi.

Bağlantı ayarları (adres, kiracı, anahtar, zaman aşımı) becda_odoo'dan okunur; böylece tek yerde durur.
HTTP çağrısı burada ayrıca yapılır, çünkü öbür Becda eklentileriyle aynı güvenlik kuralları gerekir:
  * yalnız https; http yalnız localhost, 127.0.0.1 ve ::1 için,
  * yönlendirme izlenmez; 3xx hata sayılır (anahtar başka adrese taşınmaz),
  * öğretme ve geri almada Idempotency-Key başlığı.
"""
import hashlib
import json
import logging
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

from odoo import api, models
from odoo.release import version_info
from odoo.tools import html2plaintext

from odoo.addons.becda_odoo.models.becda_api import BecdaError

_logger = logging.getLogger(__name__)

SERIE = version_info[0]
ISTEMCI_BASLIGI = "odoo-maint-%s/1.0" % SERIE
ONEK = "becda_odoo_maintenance.c%s."
YEREL_ADLAR = ("localhost", "127.0.0.1", "::1")
# Yalnız test altyapısı içindir (Docker'daki Odoo, ana makinedeki yerel Becda'ya http ile bağlanır).
TEST_HTTP_DEGISKENI = "BECDA_ALLOW_INSECURE_HTTP_FOR_TESTS"

VARSAYILANLAR = {
    "suggest_on_create": "1",
    "auto_fill": "1",
    "decide_team": "1",
    "decide_user": "1",
    "decide_priority": "1",
    "decide_cause": "1",
    "send_location": "1",
    "send_text": "0",
    "salt": "",
}
EVET_HAYIR = [a for a in VARSAYILANLAR if a != "salt"]

_ACIK_DEVRE = {}
DEVRE_BEKLEME_SN = 30

_EPOSTA = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_ADRES = re.compile(r"(https?://|www\.)\S+", re.I)
_TELEFON = re.compile(r"\+?\d[\d\s().-]{5,}\d")


class _YonlendirmeYok(urllib.request.HTTPRedirectHandler):
    """3xx yanıtı izlenmez; urllib bunu HTTPError olarak yükseltir."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_ACICI = urllib.request.build_opener(_YonlendirmeYok)


def adres_izinli(url):
    """https her yerde; http yalnız bu makinede (ya da test değişkeni açıkken)."""
    try:
        p = urllib.parse.urlsplit(url or "")
    except ValueError:
        return False
    if not p.hostname:
        return False
    if p.scheme == "https":
        return True
    if p.scheme == "http":
        return p.hostname in YEREL_ADLAR or os.environ.get(TEST_HTTP_DEGISKENI) == "1"
    return False


def metni_temizle(html, uzunluk=300):
    """Açıklama metni: HTML, e-posta, telefon numarası ve bağlantılar çıkarılır, kısaltılır."""
    metin = html2plaintext(html or "") if html else ""
    metin = _EPOSTA.sub(" ", metin)
    metin = _ADRES.sub(" ", metin)
    metin = _TELEFON.sub(" ", metin)
    metin = re.sub(r"\s+", " ", metin).strip()
    return metin[:uzunluk]


class BecdaMaintenanceApi(models.AbstractModel):
    _name = "becda.mnt.api"
    _description = "Becda maintenance API client"

    # ---------------------------------------------------------------- ayarlar
    @api.model
    def get_cfg(self, company):
        """becda_odoo bağlantı ayarları + bu eklentinin ayarları."""
        cfg = dict(self.env["becda.api"].get_cfg(company))
        icp = self.env["ir.config_parameter"].sudo()
        onek = ONEK % company.id
        m = {}
        for ad, varsayilan in VARSAYILANLAR.items():
            deger = icp.get_param(onek + ad)
            m[ad] = varsayilan if deger in (None, False) else deger
        for ad in EVET_HAYIR:
            m[ad] = m[ad] in ("1", "True", "true")
        if not m["salt"]:
            m["salt"] = secrets.token_hex(16)
            icp.set_param(onek + "salt", m["salt"])
        cfg["mnt"] = m
        return cfg

    @api.model
    def set_cfg(self, company, degerler):
        icp = self.env["ir.config_parameter"].sudo()
        onek = ONEK % company.id
        for ad, deger in degerler.items():
            if ad not in VARSAYILANLAR:
                continue
            if isinstance(deger, bool):
                deger = "1" if deger else "0"
            icp.set_param(onek + ad, str(deger if deger is not None else ""))

    @api.model
    def hash_value(self, cfg, deger):
        deger = " ".join(str(deger).lower().split())
        return hashlib.sha256(("%s|%s" % (cfg["mnt"]["salt"], deger)).encode("utf-8")).hexdigest()[:32]

    # ---------------------------------------------------------------- HTTP
    @api.model
    def call(self, company, method, path, body=None, timeout=None, interactive=False, idempotency_key=None):
        """Becda'ya bir çağrı. Ayrıştırılmış yanıtı döndürür; her hatada BecdaError fırlatır."""
        cfg = self.get_cfg(company)
        if not cfg["configured"]:
            raise BecdaError("Becda is not configured for this company.", code="not_configured")
        if not adres_izinli(cfg["base_url"]):
            raise BecdaError("The Becda address must start with https:// (plain http:// only for localhost).",
                             code="bad_url")
        if interactive:
            ac = _ACIK_DEVRE.get(company.id)
            if ac and time.monotonic() < ac:
                raise BecdaError("Becda was unreachable a moment ago; skipping.", code="circuit_open", transient=True)
        url = "%s/v2/tenants/%s/%s" % (cfg["base_url"], urllib.parse.quote(cfg["tenant"], safe=""), path.lstrip("/"))
        basliklar = {
            "Authorization": "Bearer " + cfg["api_key"],
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-Becda-Client": ISTEMCI_BASLIGI,
            "User-Agent": "becda-odoo/" + ISTEMCI_BASLIGI,
        }
        if idempotency_key:
            basliklar["Idempotency-Key"] = str(idempotency_key)[:200]
        veri = json.dumps(body).encode("utf-8") if body is not None else None
        istek = urllib.request.Request(url, data=veri, method=method.upper(), headers=basliklar)
        try:
            with _ACICI.open(istek, timeout=timeout or cfg["timeout"]) as r:   # noqa: S310 - adres yukarıda denetlendi
                ham = r.read()
                durum = r.status
        except urllib.error.HTTPError as e:
            durum = e.code
            ham = e.read() or b""
        except (urllib.error.URLError, OSError, ValueError) as e:
            _ACIK_DEVRE[company.id] = time.monotonic() + DEVRE_BEKLEME_SN
            _logger.info("Becda unreachable: %s", e.__class__.__name__)
            raise BecdaError("Becda is unreachable (%s)." % e.__class__.__name__, code="unreachable", transient=True)
        if 300 <= durum < 400:
            raise BecdaError("Becda answered with a redirect (HTTP %s). Redirects are not followed; check the address."
                             % durum, status=durum, code="redirect")
        try:
            yanit = json.loads(ham) if ham else {}
        except ValueError:
            yanit = {}
        if durum >= 400:
            hata = yanit.get("error", {}) if isinstance(yanit, dict) else {}
            gecici = durum >= 500 or durum in (409, 429)
            if durum >= 500 or durum == 429:
                _ACIK_DEVRE[company.id] = time.monotonic() + DEVRE_BEKLEME_SN
            raise BecdaError(hata.get("message") or "HTTP %s" % durum, status=durum,
                             code=hata.get("code") or "http_%s" % durum, transient=gecici)
        _ACIK_DEVRE.pop(company.id, None)
        return yanit
