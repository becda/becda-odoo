"""Kurulum ve iş akışı testleri. Akış testleri GERÇEK yerel Becda sunucusuna karşı çalışır (BECDA_TEST_* ortam değişkenleri)."""
import json
import uuid
from datetime import timedelta
import time
from unittest.mock import patch

from odoo import fields
from odoo.tests import tagged

from odoo.addons.becda_odoo.models import becda_job
from .common import SERIE, BecdaCommon, gercek_api


def _gun(geri):
    """Bugünden `geri` gün önceki tarih (YYYYMMDD). Sunucu, geçmişi zamana yayılmış ister; tek güne yığılmış kayıt "erken öneri" kalır."""
    return int((fields.Date.today() - timedelta(days=geri)).strftime("%Y%m%d"))


def _durum(cfg):
    import urllib.request
    istek = urllib.request.Request("%s/v2/tenants/%s/status" % (cfg["url"], cfg["tenant"]),
                                   headers={"Authorization": "Bearer " + cfg["key"]})
    with urllib.request.urlopen(istek, timeout=10) as r:
        return json.loads(r.read())


@tagged("post_install", "-at_install", "becda")
class TestKurulum(BecdaCommon):
    def test_modul_kurulu_ve_gorunumler_yukleniyor(self):
        form = self.env["account.move"].get_view(self.env.ref("account.view_move_form").id, "form")
        self.assertIn("becda_state", form["arch"])
        self.assertIn("action_becda_suggest", form["arch"])
        cron = self.env.ref("becda_odoo.cron_isle")
        self.assertTrue(cron.active)
        if "numbercall" in cron._fields:       # yalnız 17
            self.assertEqual(cron.numbercall, -1)
        self.env["res.config.settings"].get_view(self.env.ref("base.res_config_settings_view_form").id, "form")
        for ad in ("action_becda_warmup", "action_becda_feedback", "action_becda_job"):
            self.assertTrue(self.env.ref("becda_odoo." + ad))

    def test_turkce_ceviri_yukleniyor(self):
        self.env["res.lang"]._activate_lang("tr_TR")
        self.env["ir.module.module"].search([("name", "=", "becda_odoo")])._update_translations(["tr_TR"])
        eylem = self.env.ref("becda_odoo.action_becda_warmup").with_context(lang="tr_TR")
        self.assertEqual(eylem.name, "Becda ısınma")
        menu = self.env.ref("becda_odoo.menu_becda_feedback").with_context(lang="tr_TR")
        self.assertEqual(menu.name, "Geri bildirim")
        alan = self.env["ir.model.fields"]._get("account.move.line", "becda_state").with_context(lang="tr_TR")
        self.assertEqual(alan.field_description, "Becda")

    def test_istemci_basligi_surume_gore(self):
        self.assertEqual(becda_api_istemci(), "odoo-%s/1.0" % SERIE)
        self.assertIn(SERIE, (17, 18))


def becda_api_istemci():
    from odoo.addons.becda_odoo.models.becda_api import ISTEMCI_BASLIGI
    return ISTEMCI_BASLIGI


@tagged("post_install", "-at_install", "becda")
class TestGercekSunucuAkisi(BecdaCommon):
    def setUp(self):
        super().setUp()
        self.cfg = gercek_api()
        if not self.cfg:
            self.skipTest("BECDA_TEST_* tanimli degil")
        # Paylaşılan kiracıda testler birbirinin satıcı geçmişini görmesin: her test kendi tuzuyla başlar.
        self.ayarla(self.cfg["url"], self.cfg["tenant"], self.cfg["key"], hash_vat=True, salt="tuz-%s" % uuid.uuid4().hex)
        # Taze kiracı az gözlemle "erken öneri" modunda kalır ve otomatik onay vermez; temel birikim bir kez yüklenir.
        eksik = 500 - _durum(self.cfg)["observations"]
        if eksik > 0:
            dolgu = [{"fields": {"supplier": "dolgu%d" % (i % 7), "product": str(i % 5)}, "code": "760",
                      "date": _gun(60 - i * 59 // eksik)} for i in range(eksik)]
            self.api.call(self.company, "POST", "learn-batch", {"records": dolgu}, timeout=120)

    def _ogret(self, partner, kod, adet=40):
        """Satıcı için gerçek sunucuya toplu geçmiş öğretir (ısınma sihirbazının gönderdiği alanlarla); sunucu bu desene
        "erken öneri" demeyi bırakana dek (en çok 10 tur) öğretmeyi sürdürür."""
        taslak = self.fatura(partner, self.acc_770)
        cfg = self.api.get_cfg(self.company)
        taslak_satir = self.satirlar(taslak)[0]
        f = self.api.line_fields(taslak_satir, cfg)
        tarih = self.api.line_date(taslak_satir)
        taslak.unlink()
        kayitlar = [{"fields": f, "code": kod, "date": tarih} for i in range(adet)]
        ogretilen = 0
        for _ in range(10):
            self.api.call(self.company, "POST", "learn-batch", {"records": kayitlar}, timeout=120)
            ogretilen += adet
            r = self.api.call(self.company, "POST", "predict", {"fields": f})
            if r["code"] == kod and r["route"] == "confident":
                return ogretilen
        self.fail("server never became confident for %s: %s" % (f, r))

    def test_tam_is_akisi_oneri_post_ogret_taslaga_cek_geri_al(self):
        istekler = self.kaydet_istekler()
        onceki = _durum(self.cfg)["observations"]
        ogretilen = self._ogret(self.vendor_a, "760")
        self.assertEqual(_durum(self.cfg)["observations"], onceki + ogretilen)

        # 1) Öneri: satır oluşturulunca otomatik; hesap 760 ile dolar ve rozet görünür.
        istekler.clear()
        move = self.fatura(self.vendor_a, self.acc_770)
        satir = self.satirlar(move)
        self.assertTrue([i for i in istekler if i["url"].endswith("/predict")], "predict cagrilmadi")
        self.assertIn(satir.becda_state, ("auto", "hint"), satir.becda_reason)     # hint: rastgele kalite denetimi
        self.assertEqual(satir.becda_code, "760")
        self.oner_ve_bekle(move)
        self.assertEqual(satir.account_id, self.acc_760)
        for i in istekler:
            self.assertEqual(i["client"], "odoo-%s/1.0" % SERIE)
            self.assertIsNotNone(i["timeout"])
        govde = [i for i in istekler if i["url"].endswith("/predict")][0]["body"]
        self.assertEqual(govde["item_id"], "odoo-line-%s" % satir.id)
        self.assertNotIn("1111111111", json.dumps(govde))      # VKN düz gitmez, tuzlu özet gider
        self.assertNotIn("kalem", json.dumps(govde))           # fatura metni gitmez

        # 2) Hesap planında olmayan kod: otomatik onaylı olsa bile hesap doldurulmaz, ipucu olarak görünür.
        self._ogret(self.vendor_b, "760")
        self.acc_760.code = "760999"
        ipucu = self.satirlar(self.fatura(self.vendor_b, self.acc_770))
        self.acc_760.code = "760"
        self.assertEqual(ipucu.becda_state, "hint")
        self.assertEqual(ipucu.becda_code, "760")
        self.assertEqual(ipucu.account_id, self.acc_770)
        self.assertIn("760", ipucu.becda_reason)
        self.assertIn("chart of accounts", ipucu.becda_reason)

        # 3) Onay (post) ve öğretme: item_id ile /learn, gönderim arka plan işiyle.
        istekler.clear()
        move.action_post()
        self.assertEqual(move.state, "posted")
        self.assertFalse([i for i in istekler if "/learn" in i["url"]], "post ag cagrisi beklememeli")
        isler = self.env["becda.job"].search([("job_type", "=", "learn"), ("item_id", "=", "odoo-line-%s" % satir.id)])
        self.assertEqual(len(isler), 1)
        self.assertEqual(isler.state, "pending")
        self.assertEqual(satir.becda_taught_code, "760")
        gozlem = _durum(self.cfg)["observations"]
        self.isleri_bitir()
        self.assertEqual(isler.state, "done")
        ogren = [i for i in istekler if i["url"].endswith("/learn")]
        self.assertEqual(len(ogren), 1)
        self.assertEqual(ogren[0]["body"]["item_id"], "odoo-line-%s" % satir.id)
        self.assertEqual(ogren[0]["body"]["code"], "760")
        self.assertEqual(_durum(self.cfg)["observations"], gozlem + 1)

        # 4) Taslağa çek: geri alma asenkron iş olarak, gerçek sunucuda kayıt çıkar.
        istekler.clear()
        move.button_draft()
        self.assertEqual(move.state, "draft")
        rb = self.env["becda.job"].search([("job_type", "=", "rollback"), ("item_id", "=", "odoo-line-%s" % satir.id)])
        self.assertEqual(len(rb), 1)
        self.assertFalse(satir.becda_taught_code)
        self.isleri_bitir()
        self.assertEqual(rb.state, "done", rb.message)
        self.assertTrue([i for i in istekler if i["url"].endswith("/rollback")])
        self.assertTrue([i for i in istekler if "/jobs/" in i["url"]])
        self.assertEqual(_durum(self.cfg)["observations"], gozlem)

    def test_iptal_de_geri_alir(self):
        self._ogret(self.vendor_a, "760")
        move = self.fatura(self.vendor_a, self.acc_760, post=True)
        self.isleri_bitir()
        gozlem = _durum(self.cfg)["observations"]
        move.button_draft()
        move.button_cancel()          # ikinci kez rollback açmamalı: öğretilmiş kod zaten temizlendi
        self.isleri_bitir()
        self.assertEqual(len(self.env["becda.job"].search([("job_type", "=", "rollback")])), 1)
        self.assertEqual(_durum(self.cfg)["observations"], gozlem - 1)

    def test_post_oncesi_taslaga_cekme_bekleyen_ogretmeyi_iptal_eder(self):
        self._ogret(self.vendor_a, "760")
        move = self.fatura(self.vendor_a, self.acc_760, post=True)
        gozlem = _durum(self.cfg)["observations"]
        move.button_draft()                   # öğretme işi henüz gönderilmedi
        self.isleri_bitir()
        self.assertFalse(self.env["becda.job"].search([("job_type", "=", "rollback")]))
        self.assertEqual(self.env["becda.job"].search([("job_type", "=", "learn")]).state, "cancelled")
        self.assertEqual(_durum(self.cfg)["observations"], gozlem)

    def test_isinma_sihirbazi_1000_lik_parcalar(self):
        # Gerçek sabit 1000 olmalı; test için parça 7'ye indirilir (20 satır -> 7 + 7 + 6).
        self.assertEqual(becda_job.PARCA, 1000)
        moves = [self.fatura(self.vendor_a, self.acc_760, adet=4, post=True) for _ in range(5)]
        self.env["becda.job"].search([]).unlink()
        onceki = _durum(self.cfg)["observations"]
        istekler = self.kaydet_istekler()
        w = self.env["becda.warmup"].create({"months": 6})
        self.assertEqual(w.line_count, 20)
        with patch.object(becda_job, "PARCA", 7):
            sonuc = w.action_start()
            job = self.env["becda.job"].browse(sonuc["res_id"])
            self.assertEqual((job.state, job.progress_total), ("pending", 20))
            self.isleri_bitir("warmup")
        self.assertEqual(job.state, "done")
        self.assertEqual((job.progress_done, job.progress_failed, job.progress), (20, 0, 100.0))
        parcalar = [len(i["body"]["records"]) for i in istekler if i["url"].endswith("/learn-batch")]
        self.assertEqual(parcalar, [7, 7, 6])
        self.assertEqual(_durum(self.cfg)["observations"], onceki + 20)
        del moves

    def test_dugme_becda_oner(self):
        self._ogret(self.vendor_a, "760")
        self.ayarla(self.cfg["url"], self.cfg["tenant"], self.cfg["key"], hash_vat=True, suggest_on_create=False)
        move = self.fatura(self.vendor_a, self.acc_770)
        satir = self.satirlar(move)
        self.assertFalse(satir.becda_state)                  # oluşturmada sorulmadı
        r = move.action_becda_suggest()
        self.assertEqual(r["params"]["type"], "success")
        self.oner_ve_bekle(move)
        self.assertEqual(satir.becda_state, "auto")
        self.assertEqual(satir.account_id, self.acc_760)

    def test_geri_bildirim_gercek_sunucuda(self):
        w = self.env["becda.feedback"].create({"kind": "accuracy", "text": "Test notu, fatura icerigi yok."})
        r = w.action_send()
        self.assertEqual(r["tag"], "display_notification")

    def test_baglanti_testi(self):
        s = self.env["res.config.settings"].create({})
        s.becda_base_url, s.becda_tenant, s.becda_api_key, s.becda_enabled = (
            self.cfg["url"], self.cfg["tenant"], self.cfg["key"], True)
        r = s.action_becda_test()
        self.assertEqual(r["params"]["type"], "success", r["params"]["message"])
