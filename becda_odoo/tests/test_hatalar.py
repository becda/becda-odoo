"""Hata senaryoları: zaman aşımı, 5xx, erişilemez sunucu, salt okunur anahtar (403) ve yetki. Odoo her durumda normal çalışır."""
import os
import time
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from ..models.becda_api import TEST_HTTP_DEGISKENI, BecdaError
from .common import SERIE, BecdaCommon, gercek_api
from .sahte_api import SahteApi


@tagged("post_install", "-at_install", "becda")
class TestHatalar(BecdaCommon):
    def _sahte(self, mod, gecikme=3.0, **extra):
        s = SahteApi(mod, gecikme)
        self.addCleanup(s.kapat)
        self.ayarla(s.adres, "t1", "anahtar", **extra)
        return s

    def test_zaman_asimi_fatura_normal_calisir(self):
        s = self._sahte("yavas", gecikme=3.0, timeout=1)
        t0 = time.monotonic()
        move = self.fatura(self.vendor_a, self.acc_770, adet=3)       # oluşturma: ilk zaman aşımında vazgeçer
        gecen = time.monotonic() - t0
        self.assertLess(gecen, 2.5, "ilk zaman asiminda kalan satirlar beklememeli")
        self.assertEqual(len(self.satirlar(move)), 3)
        self.assertEqual(self.satirlar(move)[0].account_id, self.acc_770)
        self.assertFalse(self.satirlar(move).filtered("becda_state"))
        self.assertEqual(len(s.istekler), 1)
        r = move.action_becda_suggest()                               # devre kesici açık değil: düğme yine dener
        self.assertEqual(r["params"]["type"], "warning")

    def test_otomatik_degilse_ipucu_hesap_degismez(self):
        s = self._sahte("ipucu")
        move = self.fatura(self.vendor_a, self.acc_760)
        satir = self.satirlar(move)
        self.assertEqual((satir.becda_state, satir.becda_code, satir.becda_reason), ("hint", "770", "Please check this one."))
        self.assertEqual(satir.account_id, self.acc_760)            # muhasebeci seçer; hesap dokunulmadı
        self.assertEqual(s.istekler[0]["client"], "odoo-%s/1.0" % SERIE)
        self.assertEqual(s.istekler[0]["auth"], "Bearer anahtar")

    def test_5xx_oneri_yok_post_ve_ogretme_kuyrukta(self):
        s = self._sahte("500")
        move = self.fatura(self.vendor_a, self.acc_770, adet=2)
        self.assertFalse(self.satirlar(move).filtered("becda_state"))
        move.action_post()                                            # asla engellenmez
        self.assertEqual(move.state, "posted")
        isler = self.env["becda.job"].search([("job_type", "=", "learn")])
        self.assertEqual(len(isler), 2)
        self.env["becda.job"]._process()
        self.assertEqual(set(isler.mapped("state")), {"pending"})     # tekrar denenecek
        self.assertEqual(set(isler.mapped("attempts")), {1})
        self.assertTrue(all(j.next_try > j.create_date for j in isler))
        s.mod = "ok"                                                   # sunucu düzelince
        isler.write({"next_try": "2000-01-01 00:00:00"})
        self.env["becda.job"]._process()
        self.assertEqual(set(isler.mapped("state")), {"done"})

    def test_5xx_en_cok_deneme_sonra_basarisiz(self):
        self._sahte("500")
        move = self.fatura(self.vendor_a, self.acc_770, post=True)
        j = self.env["becda.job"].search([("job_type", "=", "learn")])
        for _ in range(10):
            j.write({"next_try": "2000-01-01 00:00:00"})
            self.env["becda.job"]._process()
        self.assertEqual(j.state, "failed")
        self.assertEqual(move.state, "posted")

    def test_erisilemeyen_sunucu(self):
        self.ayarla("http://127.0.0.1:1", "t1", "anahtar", timeout=1)
        move = self.fatura(self.vendor_a, self.acc_770, post=True)
        self.assertEqual(move.state, "posted")
        move.button_draft()
        self.assertEqual(move.state, "draft")
        move.button_cancel()
        self.assertEqual(move.state, "cancel")

    def test_yonlendirme_izlenmez_anahtar_baska_adrese_gitmez(self):
        s = self._sahte("yonlendir")
        move = self.fatura(self.vendor_a, self.acc_760)
        self.assertFalse(self.satirlar(move).filtered("becda_state"))      # öneri yok, hesap dokunulmadı
        self.assertEqual(self.satirlar(move).account_id, self.acc_760)
        self.assertTrue(s.istekler)
        self.assertFalse([i for i in s.istekler if i["path"].startswith("/baska")])   # yönlendirilen adrese gidilmedi
        with self.assertRaises(BecdaError) as hata:
            self.api.call(self.company, "GET", "whoami")
        self.assertEqual(hata.exception.code, "redirect")

    def test_http_yalniz_bu_makinede(self):
        self.ayarla("http://ornek.invalid", "t1", "anahtar", timeout=1)
        ortam = {k: v for k, v in os.environ.items() if k != TEST_HTTP_DEGISKENI}   # Docker testinde http izni açık
        with patch.dict(os.environ, ortam, clear=True), self.assertRaises(BecdaError) as hata:
            self.api.call(self.company, "GET", "whoami")
        self.assertEqual(hata.exception.code, "bad_url")
        move = self.fatura(self.vendor_a, self.acc_770, post=True)      # fatura yine çalışır
        self.assertEqual(move.state, "posted")

    def test_ayar_yoksa_hicbir_sey_yapilmaz(self):
        self.api.set_cfg(self.company, {"enabled": True, "api_key": "", "tenant": ""})
        move = self.fatura(self.vendor_a, self.acc_770, post=True)
        self.assertFalse(self.env["becda.job"].search([]))
        with self.assertRaises(UserError):
            self.env["becda.warmup"].create({"months": 3}).action_start()
        self.assertEqual(move.state, "posted")

    def test_salt_okunur_anahtar_ogretme_reddedilir_oneri_calisir(self):
        cfg = gercek_api()
        if not (cfg and cfg["ro_key"]):
            self.skipTest("gercek sunucu ya da salt okunur anahtar yok")
        self.ayarla(cfg["url"], cfg["tenant"], cfg["ro_key"])
        move = self.fatura(self.vendor_a, self.acc_770)               # predict salt okunur anahtarla çalışır
        self.assertNotIn("error", str(self.satirlar(move).becda_reason or "").lower())
        move.action_post()
        self.assertEqual(move.state, "posted")
        self.env["becda.job"]._process()
        j = self.env["becda.job"].search([("job_type", "=", "learn")])
        self.assertEqual(j.state, "failed", j.message)                 # kalıcı hata: yeniden denenmez
        self.assertIn("read_only_key", j.message)
        s = self.env["res.config.settings"].create({})
        s.becda_base_url, s.becda_tenant, s.becda_api_key, s.becda_enabled = cfg["url"], cfg["tenant"], cfg["ro_key"], True
        self.assertEqual(s.action_becda_test()["params"]["type"], "warning")

    def test_geri_bildirim_hatasi_kullaniciya_sade_mesaj(self):
        self._sahte("500")
        with self.assertRaises(UserError):
            self.env["becda.feedback"].create({"kind": "bug", "text": "deneme"}).action_send()

    def test_ayarlar_yalniz_yonetici(self):
        self.api.set_cfg(self.company, {"api_key": "gizli-anahtar", "tenant": "t1", "enabled": True})
        muhasebeci = self.env["res.users"].create({
            "name": "Muhasebeci", "login": "muhasebeci_becda",
            "groups_id": [(6, 0, [self.env.ref("base.group_user").id, self.env.ref("account.group_account_user").id])]})
        env_u = self.env(user=muhasebeci)
        with self.assertRaises(AccessError):
            env_u["ir.config_parameter"].search([("key", "like", "becda_odoo.%")])
        with self.assertRaises(AccessError):
            env_u["res.config.settings"].create({})
        # Kod yolu (post, öneri) muhasebeci olarak yine çalışır: ayar sudo ile okunur.
        self.assertTrue(env_u["becda.api"].get_cfg(self.company)["configured"])
        field = self.env["res.config.settings"]._fields["becda_api_key"]
        self.assertEqual(field.groups, "base.group_system")
        self.assertEqual(self.env["res.config.settings"]._fields["becda_salt"].groups, "base.group_system")
