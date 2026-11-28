import json
import os
import time
import urllib.request

from odoo import fields
from odoo.tests.common import TransactionCase

from odoo.addons.becda_odoo.models import becda_api


def gercek_api():
    """Ortam değişkenlerinden gerçek (yerel) Becda sunucusu bilgisi; yoksa None."""
    u, t, k = (os.environ.get(x) for x in ("BECDA_TEST_URL", "BECDA_TEST_TENANT", "BECDA_TEST_KEY"))
    if not (u and t and k):
        return None
    return {"url": u, "tenant": t, "key": k, "ro_key": os.environ.get("BECDA_TEST_RO_KEY")}


class BecdaCommon(TransactionCase):
    """Satıcı faturası, hesaplar ve Becda ayarı için ortak hazırlık."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.api = cls.env["becda.api"]
        Account = cls.env["account.account"]
        cls.acc_770 = cls._hesap("770", "expense", "Test 770")
        cls.acc_760 = cls._hesap("760", "expense", "Test 760")
        cls.acc_pay = Account.search([("account_type", "=", "liability_payable")], limit=1) or \
            cls._hesap("440999", "liability_payable", "Test payable", reconcile=True)
        cls.journal = cls.env["account.journal"].search([("type", "=", "purchase"), ("company_id", "=", cls.company.id)], limit=1)
        if not cls.journal:
            cls.journal = cls.env["account.journal"].create({
                "name": "Test purchases", "code": "TPUR", "type": "purchase", "default_account_id": cls.acc_770.id})
        cls.categ = cls.env["product.category"].create({"name": "Becda test category"})
        cls.product = cls.env["product.product"].create({"name": "Becda test product", "categ_id": cls.categ.id})
        cls.vendor_a = cls._satici("Vendor A", "1111111111")
        cls.vendor_b = cls._satici("Vendor B", "2222222222")

    def setUp(self):
        super().setUp()
        becda_api._ACIK_DEVRE.clear()          # devre kesici süreç içi; testler birbirini etkilemesin
        self.addCleanup(becda_api._ACIK_DEVRE.clear)

    def oner_ve_bekle(self, move, deneme=10):
        """Gerçek sunucu rastgele kalite denetimi yapar (güvenli yanıtı bilerek insana yollar); otomatik olana dek yeniden sorar."""
        for _ in range(deneme):
            move.action_becda_suggest()
            if all(l.becda_state == "auto" for l in self.satirlar(move)):
                return
        self.fail("auto-approved answer never came: %s" % self.satirlar(move).mapped("becda_reason"))

    @classmethod
    def _hesap(cls, kod, tur, ad, **kw):
        A = cls.env["account.account"]
        var = A.search([("code", "=", kod)], limit=1)
        return var or A.create({"code": kod, "name": ad, "account_type": tur, **kw})

    @classmethod
    def _satici(cls, ad, vkn):
        p = cls.env["res.partner"].create({"name": ad, "vat": vkn})
        p.property_account_payable_id = cls.acc_pay
        return p

    def ayarla(self, url, tenant, key, **extra):
        """Bu şirket için Becda ayarlarını yazar; her çağrıya kısa zaman aşımı."""
        ayar = {"enabled": True, "base_url": url, "tenant": tenant, "api_key": key, "salt": "test-tuz",
                "timeout": 5, "suggest_on_create": True}
        ayar.update(extra)
        self.api.set_cfg(self.company, ayar)

    def fatura(self, partner, hesap, adet=1, post=False, **satir):
        vals = [(0, 0, dict({"name": "kalem %s" % i, "quantity": 1, "price_unit": 10.0, "account_id": hesap.id,
                             "product_id": self.product.id}, **satir)) for i in range(adet)]
        move = self.env["account.move"].create({
            "move_type": "in_invoice", "partner_id": partner.id, "invoice_date": fields.Date.today(),
            "journal_id": self.journal.id, "invoice_line_ids": vals})
        if post:
            move.action_post()
        return move

    def satirlar(self, move):
        return move.invoice_line_ids.filtered(lambda l: l.display_type == "product")

    def kaydet_istekler(self):
        """urllib.request.urlopen çağrılarını kaydeder, gerçek çağrıya devam eder."""
        kayit = []
        asil = urllib.request.urlopen

        def sar(istek, *a, **k):
            govde = json.loads(istek.data) if istek.data else None
            kayit.append({"method": istek.get_method(), "url": istek.full_url, "body": govde,
                          "client": istek.get_header("X-becda-client"), "timeout": k.get("timeout")})
            return asil(istek, *a, **k)

        self.patch(urllib.request, "urlopen", sar)
        return kayit

    def isleri_bitir(self, tur=None, en_cok_sn=240):
        """Kuyruğu iş kalmayana dek işler (geri alma sorgulaması için vadeyi öne çeker). Geri alma gerçek sunucuda
        kiracının geçmişini yeniden oynattığı için saniyeler sürebilir."""
        Job = self.env["becda.job"].sudo()
        bitis = time.monotonic() + en_cok_sn
        while time.monotonic() < bitis:
            acik = Job.search([("state", "in", ("pending", "running"))] + ([("job_type", "=", tur)] if tur else []))
            if not acik:
                return
            acik.write({"next_try": fields.Datetime.now()})
            Job._process()
            time.sleep(0.3)
        self.fail("jobs did not finish: %s" % Job.search([("state", "in", ("pending", "running"))]).mapped("message"))


SERIE = becda_api.SERIE
