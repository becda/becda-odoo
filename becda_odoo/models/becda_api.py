"""Becda API istemcisi: yalnız standart kütüphane (urllib). Her çağrı zaman aşımlı; hata faturayı asla engellemez."""
import hashlib
import json
import logging
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

from odoo import api, models
from odoo.release import version_info

_logger = logging.getLogger(__name__)

SERIE = version_info[0]                      # 17 ya da 18
ISTEMCI_BASLIGI = "odoo-%s/1.0" % SERIE
VARSAYILAN_ADRES = "https://api.becda.com"
ONEK = "becda_odoo.c%s."                     # şirket başına ir.config_parameter anahtarı öneki
YEREL_ADLAR = ("localhost", "127.0.0.1", "::1")
# Yalnız test altyapısı içindir (Docker'daki Odoo, ana makinedeki yerel Becda'ya http ile bağlanır).
TEST_HTTP_DEGISKENI = "BECDA_ALLOW_INSECURE_HTTP_FOR_TESTS"

VARSAYILANLAR = {
    "base_url": VARSAYILAN_ADRES,
    "tenant": "",
    "api_key": "",
    "salt": "",
    "timeout": "5",
    "hash_vat": "1",
    "send_vat": "1",
    "send_product": "1",
    "send_category": "1",
    "send_uom": "1",
    "send_taxes": "1",
    "send_analytic": "1",
    "suggest_on_create": "1",
    "enabled": "1",
}

# Etkileşimli çağrılarda arka arkaya hata sonrası kısa süre denemeyi bırakır (süreç içi, basit devre kesici).
_ACIK_DEVRE = {}
DEVRE_BEKLEME_SN = 30


class _YonlendirmeYok(urllib.request.HTTPRedirectHandler):
    """3xx yanıtı izlenmez (API anahtarı başka adrese gitmesin); urllib bunu HTTPError olarak yükseltir."""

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


class BecdaError(Exception):
    def __init__(self, message, status=None, code=None, transient=False):
        super().__init__(message)
        self.status = status
        self.code = code
        self.transient = transient


class BecdaApi(models.AbstractModel):
    _name = "becda.api"
    _description = "Becda API client"

    # ---------------------------------------------------------------- ayarlar
    @api.model
    def get_cfg(self, company):
        icp = self.env["ir.config_parameter"].sudo()
        onek = ONEK % company.id
        cfg = {}
        for ad, varsayilan in VARSAYILANLAR.items():
            deger = icp.get_param(onek + ad)
            cfg[ad] = varsayilan if deger in (None, False) else deger
        for ad in ("hash_vat", "send_vat", "send_product", "send_category", "send_uom", "send_taxes",
                   "send_analytic", "suggest_on_create", "enabled"):
            cfg[ad] = cfg[ad] in ("1", "True", "true")
        try:
            cfg["timeout"] = max(1.0, min(60.0, float(cfg["timeout"])))
        except ValueError:
            cfg["timeout"] = 5.0
        cfg["base_url"] = (cfg["base_url"] or VARSAYILAN_ADRES).rstrip("/")
        cfg["configured"] = bool(cfg["enabled"] and cfg["api_key"] and cfg["tenant"])
        return cfg

    @api.model
    def set_cfg(self, company, degerler):
        icp = self.env["ir.config_parameter"].sudo()
        onek = ONEK % company.id
        for ad, deger in degerler.items():
            if isinstance(deger, bool):
                deger = "1" if deger else "0"
            icp.set_param(onek + ad, str(deger if deger is not None else ""))

    @api.model
    def new_salt(self):
        return secrets.token_hex(16)

    # ---------------------------------------------------------------- HTTP
    @api.model
    def call(self, company, method, path, body=None, timeout=None, interactive=False):
        """Becda'ya bir çağrı yapar; ayrıştırılmış yanıtı döndürür. Hata olursa BecdaError fırlatır."""
        cfg = self.get_cfg(company)
        if not cfg["configured"]:
            raise BecdaError("Becda is not configured for this company.", code="not_configured")
        if interactive:
            ac = _ACIK_DEVRE.get(company.id)
            if ac and time.monotonic() < ac:
                raise BecdaError("Becda was unreachable a moment ago; skipping.", code="circuit_open", transient=True)
        if not adres_izinli(cfg["base_url"]):
            raise BecdaError("The Becda address must start with https:// (plain http:// only for localhost).",
                             code="bad_url")
        url = "%s/v2/tenants/%s/%s" % (cfg["base_url"], urllib.parse.quote(cfg["tenant"], safe=""), path.lstrip("/"))
        veri = json.dumps(body).encode("utf-8") if body is not None else None
        istek = urllib.request.Request(url, data=veri, method=method.upper(), headers={
            "Authorization": "Bearer " + cfg["api_key"],
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-Becda-Client": ISTEMCI_BASLIGI,
            "User-Agent": "becda-odoo/" + ISTEMCI_BASLIGI,
        })
        try:
            with _ACICI.open(istek, timeout=timeout or cfg["timeout"]) as r:   # noqa: S310 - adres yukarıda denetlendi
                ham = r.read()
                durum = r.status
        except urllib.error.HTTPError as e:
            durum = e.code
            ham = e.read() or b""
        except (urllib.error.URLError, OSError, ValueError) as e:      # zaman aşımı, bağlantı reddi, DNS ...
            _ACIK_DEVRE[company.id] = time.monotonic() + DEVRE_BEKLEME_SN
            _logger.info("Becda unreachable: %s", e.__class__.__name__)
            raise BecdaError("Becda is unreachable (%s)." % e.__class__.__name__, code="unreachable", transient=True)
        if 300 <= durum < 400:
            raise BecdaError("Becda answered with a redirect (HTTP %s). Redirects are not followed; check the address."
                             % durum, status=durum, code="redirect")
        try:
            veri = json.loads(ham) if ham else {}
        except ValueError:
            veri = {}
        if durum >= 400:
            hata = veri.get("error", {}) if isinstance(veri, dict) else {}
            gecici = durum >= 500 or durum == 429
            if gecici:
                _ACIK_DEVRE[company.id] = time.monotonic() + DEVRE_BEKLEME_SN
            raise BecdaError(hata.get("message") or "HTTP %s" % durum, status=durum,
                             code=hata.get("code") or "http_%s" % durum, transient=gecici)
        _ACIK_DEVRE.pop(company.id, None)
        return veri

    # ---------------------------------------------------------------- alanlar
    @api.model
    def _ozet(self, cfg, deger):
        deger = str(deger).strip()
        if not cfg["hash_vat"]:
            return deger
        return hashlib.sha256(("%s|%s" % (cfg["salt"], deger)).encode("utf-8")).hexdigest()[:32]

    @api.model
    def line_fields(self, line, cfg):
        """Satırdan gönderilecek alanlar. Yalnız kimlikler ve sayılar; fatura metni asla gönderilmez."""
        f = {}
        move = line.move_id
        partner = move.partner_id.commercial_partner_id
        if cfg["send_vat"] and partner:
            vkn = (partner.vat or "").replace(" ", "")
            f["supplier"] = self._ozet(cfg, vkn or "partner:%s" % partner.id)
        if cfg["send_product"] and line.product_id:
            f["product"] = str(line.product_id.id)
        if cfg["send_category"] and line.product_id.categ_id:
            f["product_category"] = str(line.product_id.categ_id.id)
        if cfg["send_uom"] and line.product_uom_id:
            f["uom"] = str(line.product_uom_id.id)
        if cfg["send_taxes"] and line.tax_ids:
            f["taxes"] = ",".join(str(t) for t in sorted(line.tax_ids.ids))
        if cfg["send_analytic"] and line.analytic_distribution:
            f["analytic"] = ",".join(sorted(str(k) for k in line.analytic_distribution))
        return f

    @api.model
    def line_date(self, line):
        d = line.move_id.invoice_date or line.move_id.date or line.date
        return int(d.strftime("%Y%m%d")) if d else int(time.strftime("%Y%m%d"))

    @api.model
    def item_id(self, line):
        return "odoo-line-%s" % line.id

    @api.model
    def line_code(self, line):
        account = line.account_id.with_company(line.company_id)
        return (account.code or "").strip()
