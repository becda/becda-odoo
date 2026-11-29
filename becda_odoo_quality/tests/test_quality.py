"""Sahte API ile birim ve akış testleri: öneri, doldurma kuralları, öğretme, geri alma, güvenlik, hata durumları."""
import json
import os
import time
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from odoo.addons.becda_odoo.models.becda_api import BecdaError
from odoo.addons.becda_odoo_quality.models.becda_qnc_api import SERIE, adres_izinli, metni_temizle

from .common import BecdaQncCommon
from .sahte_api import SahteApi


@tagged("post_install", "-at_install", "becda_qnc")
class TestBecdaQuality(BecdaQncCommon):
    def _sahte(self, mod="ok", cevaplar=None, **qnc):
        s = SahteApi(mod, cevaplar=cevaplar)
        self.addCleanup(s.kapat)
        self.ayarla(s.adres, "t1", "anahtar", **qnc)
        return s

    def _hepsi_emin(self):
        return {"origin": ("origin:%s" % self.origin_qc.id, True), "cause": ("cause:%s" % self.cause_tech.id, True),
                "severity": ("severity:%s" % self.sev_major.id, True), "user": ("user:%s" % self.qa_a.id, True)}

    # ------------------------------------------------------------ güvenlik kuralları
    def test_adres_kurali_yalniz_https_http_yalniz_yerel(self):
        with patch.dict(os.environ, {"BECDA_ALLOW_INSECURE_HTTP_FOR_TESTS": "0"}):
            self.assertTrue(adres_izinli("https://api.becda.com"))
            self.assertTrue(adres_izinli("http://localhost:8000"))
            self.assertTrue(adres_izinli("http://127.0.0.1:9000"))
            self.assertTrue(adres_izinli("http://[::1]:9000"))
            self.assertFalse(adres_izinli("http://api.becda.com"))
            self.assertFalse(adres_izinli("http://localhost.evil.com"))
            self.assertFalse(adres_izinli("ftp://api.becda.com"))
            self.assertFalse(adres_izinli("api.becda.com"))
            self.assertFalse(adres_izinli(""))
            self.env["becda.api"].set_cfg(self.company, {"enabled": True, "base_url": "http://api.becda.com",
                                                         "tenant": "t", "api_key": "k"})
            with self.assertRaises(BecdaError) as e:
                self.api.call(self.company, "GET", "whoami")
            self.assertEqual(e.exception.code, "bad_url")
            nc = self.uyg()                       # kayıt yine olur; öneri yapılmaz
            self.assertTrue(nc.id)
            self.assertFalse(nc.becda_suggestion_ids)

    def test_yonlendirme_izlenmez_3xx_hata(self):
        hedef = SahteApi("ok", cevaplar=self._hepsi_emin())
        self.addCleanup(hedef.kapat)
        s = self._sahte("yonlendir")
        s.yonlendir = hedef.adres
        with self.assertRaises(BecdaError) as e:
            self.api.call(self.company, "GET", "whoami")
        self.assertEqual(e.exception.code, "redirect")
        self.assertEqual(e.exception.status, 302)
        nc = self.uyg()
        self.assertFalse(nc.becda_suggestion_ids)
        self.assertEqual(hedef.istekler, [], "anahtar yonlendirilen adrese gitmemeli")

    def test_ayarlari_yalniz_yonetici_degistirir(self):
        mudur = new_test_user(self.env, login="becda_qnc_mgr", groups="base.group_user,mgmtsystem.group_mgmtsystem_manager")
        with self.assertRaises(AccessError):
            self.env["res.config.settings"].with_user(mudur).create({"becda_qnc_auto_fill": False})
        self.assertNotIn("becda_qnc_auto_fill", self.env["res.config.settings"].with_user(mudur).fields_get())
        admin = self.env.ref("base.user_admin")
        ayar = self.env["res.config.settings"].with_user(admin).create(
            {"becda_qnc_auto_fill": False, "becda_qnc_decide_user": False})
        ayar.execute()
        m = self.api.get_cfg(self.company)["qnc"]
        self.assertFalse(m["auto_fill"])
        self.assertFalse(m["decide_user"])
        self.assertTrue(m["decide_cause"])

    def test_kisisel_veri_gonderilmez(self):
        s = self._sahte(send_text=True)
        self.uyg(description="Housing scratched. Call ayse@example.com or +90 532 123 45 67, see https://x.example/a",
                 origin_ids=[(6, 0, [self.origin_qc.id])], responsible_user_id=self.qa_a.id)
        govdeler = [i["body"] for i in s.yollar("/predict")]
        self.assertEqual(len(govdeler), 4)
        ham = json.dumps(govdeler)
        for gizli in ("ayse@example.com", "532 123", "x.example", "Ayse", "Steel Parts", "steelparts", "555 44",
                      "Pump housing", "Quality Manager", "Scratches on the housing"):
            self.assertNotIn(gizli, ham)
        alanlar = {g["fields"]["decision"]: g["fields"] for g in govdeler}
        self.assertEqual(set(alanlar), {"origin", "cause", "severity", "user"})
        beklenen = {"partner_type", "origin", "decision"} | ({"product", "product_category"} if self.has_product else set())
        self.assertEqual(set(alanlar["cause"]), beklenen)
        self.assertEqual(set(alanlar["origin"]), beklenen - {"origin"})   # köken kararında köken girdi değildir
        self.assertEqual(alanlar["cause"]["partner_type"], "supplier")
        self.assertEqual(alanlar["cause"]["origin"], str(self.origin_qc.id))
        if self.has_product:
            self.assertEqual(alanlar["cause"]["product"], str(self.product.id))
        self.assertEqual(govdeler[0]["text"], "Housing scratched. Call or , see")
        self.assertEqual(s.istekler[0]["client"], "odoo-quality-%s/1.0" % SERIE)
        self.assertEqual(s.istekler[0]["auth"], "Bearer anahtar")

    def test_metin_varsayilan_kapali(self):
        s = self._sahte()
        self.uyg(description="Call ayse@example.com")
        self.assertTrue(s.yollar("/predict"))
        self.assertFalse(any("text" in i["body"] for i in s.yollar("/predict")))

    def test_metin_temizleme(self):
        self.assertEqual(metni_temizle("Mail a.b@c.co tel 0212 555 44 33 www.site.com ok"), "Mail tel ok")
        self.assertEqual(metni_temizle(False), "")

    def test_is_ortagi_turu(self):
        self._sahte()
        self.assertEqual(self.uyg()._becda_partner_type(), "supplier")
        self.assertEqual(self.uyg(partner=self.customer)._becda_partner_type(), "customer")
        self.assertEqual(self.uyg(partner=self.company.partner_id)._becda_partner_type(), "internal")
        kisi = self.env["res.partner"].create({"name": "Someone", "parent_id": self.supplier.id})
        self.assertEqual(self.uyg(partner=kisi)._becda_partner_type(), "supplier")

    # ------------------------------------------------------------ doldurma kuralları
    def test_emin_ise_yalniz_bos_alanlari_doldurur(self):
        s = self._sahte(cevaplar=self._hepsi_emin())
        nc = self.uyg()
        self.assertEqual(nc.origin_ids, self.origin_qc)
        self.assertEqual(nc.cause_ids, self.cause_tech)
        self.assertEqual(nc.severity_id, self.sev_major)
        self.assertEqual(nc.responsible_user_id, self.qa_a)
        self.assertEqual(set(nc.becda_suggestion_ids.mapped("state")), {"auto"})
        self.assertEqual(nc.becda_auto_count, 4)
        self.assertEqual(self.oneri(nc, "severity").value_label, self.sev_major.name)
        # Becda'nın doldurduğu köken, sonraki kararlara girdi olarak gider.
        neden = [i["body"]["fields"] for i in s.yollar("/predict") if i["body"]["fields"]["decision"] == "cause"]
        self.assertEqual(neden[0]["origin"], str(self.origin_qc.id))

    def test_kisinin_sectigi_deger_ezilmez(self):
        self._sahte(cevaplar=self._hepsi_emin())
        nc = self.uyg(origin_ids=[(6, 0, [self.origin_client.id])], cause_ids=[(6, 0, [self.cause_proc.id])],
                      severity_id=self.sev_minor.id, responsible_user_id=self.qa_b.id)
        self.assertEqual((nc.origin_ids, nc.cause_ids, nc.severity_id, nc.responsible_user_id),
                         (self.origin_client, self.cause_proc, self.sev_minor, self.qa_b))
        self.assertEqual(set(nc.becda_suggestion_ids.mapped("state")), {"hint"})
        self.assertEqual(self.oneri(nc, "user").confidence, 0.97)
        self.assertIn("A person already chose", self.oneri(nc, "user").reason)
        self.assertEqual(nc.becda_hint_count, 4)

    def test_emin_degilse_yalniz_oneri_ve_uygula(self):
        cev = {"cause": ("cause:%s" % self.cause_tech.id, False), "severity": ("severity:%s" % self.sev_major.id, False)}
        self._sahte(cevaplar=cev)
        nc = self.uyg(cause_ids=[(6, 0, [self.cause_proc.id])])
        self.assertFalse(nc.severity_id)
        satir = self.oneri(nc, "severity")
        self.assertEqual((satir.state, satir.confidence, satir.reason), ("hint", 0.55, "Please check this one."))
        self.assertEqual(satir.value_label, self.sev_major.name)
        self.assertFalse(self.oneri(nc, "origin"))                      # no_suggestion: satır yok
        satir.action_apply()
        self.assertEqual(nc.severity_id, self.sev_major)
        self.assertEqual(satir.state, "applied")
        self.oneri(nc, "cause").action_apply()                          # çoklu alanda Apply değeri ekler
        self.assertEqual(nc.cause_ids, self.cause_proc | self.cause_tech)

    def test_doldurma_kapatilinca_doldurmaz(self):
        self._sahte(cevaplar=self._hepsi_emin(), auto_fill=False, decide_user=False)
        nc = self.uyg()
        self.assertFalse(nc.cause_ids)
        self.assertFalse(nc.origin_ids)
        self.assertEqual(self.oneri(nc, "cause").state, "hint")
        self.assertFalse(self.oneri(nc, "user"))

    def test_baska_karara_ait_kod_yok_sayilir(self):
        self._sahte(cevaplar={"cause": ("user:%s" % self.qa_a.id, True), "severity": ("severity:999999", True)})
        nc = self.uyg()
        self.assertFalse(self.oneri(nc, "cause"))
        self.assertFalse(nc.cause_ids)
        self.assertFalse(nc.severity_id)                                # geçersiz değer doldurulmaz
        self.assertEqual(self.oneri(nc, "severity").state, "hint")

    def test_dugme_ile_oneri(self):
        s = self._sahte(cevaplar=self._hepsi_emin(), suggest_on_create=False)
        nc = self.uyg()
        self.assertFalse(s.istekler)
        r = nc.action_becda_suggest()
        self.assertEqual(r["params"]["type"], "success")
        self.assertEqual(nc.cause_ids, self.cause_tech)
        self.kapat(nc)
        with self.assertRaises(UserError):
            nc.action_becda_suggest()

    def test_analize_gecince_yeniden_sorar(self):
        s = self._sahte(cevaplar={"origin": ("origin:%s" % self.origin_qc.id, True),
                                  "user": ("user:%s" % self.qa_a.id, True)})
        nc = self.uyg()
        once = len(s.yollar("/predict"))
        s.cevaplar["cause"] = ("cause:%s" % self.cause_tech.id, True)
        nc.stage_id = self.st_analysis
        self.assertGreater(len(s.yollar("/predict")), once)
        self.assertEqual(nc.cause_ids, self.cause_tech)

    def test_taslakta_bos_kalir_taslak_disinda_zorunlu(self):
        self._sahte()
        nc = self.uyg()
        self.assertFalse(nc.responsible_user_id)
        with self.assertRaises(ValidationError):
            nc.stage_id = self.st_analysis
        nc.stage_id = self.st_cancel                                    # iptal boşken de olur
        nc2 = self.uyg(origin_ids=[(6, 0, [self.origin_qc.id])], responsible_user_id=self.qa_a.id)
        nc2.stage_id = self.st_analysis
        self.assertEqual(nc2.state, "analysis")

    # ------------------------------------------------------------ öğretme
    def test_kapaninca_ogretir_becda_degerini_geri_ogretmez(self):
        s = self._sahte(cevaplar=self._hepsi_emin())
        nc = self.uyg()
        nc.severity_id = self.sev_minor                                 # kişi Becda'nın değerini değiştirdi
        self.assertEqual(self.oneri(nc, "severity").state, "overridden")
        nc.cause_ids = [(4, self.cause_proc.id)]                        # kişi ikinci bir neden ekledi
        self.assertEqual(self.oneri(nc, "cause").state, "auto")         # Becda'nın nedeni duruyor
        nc.stage_id = self.st_analysis
        self.assertFalse(self.isler())
        self.kapat(nc)
        isler = self.isler("qnc_learn")
        self.assertEqual(set(isler.mapped("item_id")), {"odoo-qnc-%s-severity" % nc.id,
                                                        "odoo-qnc-%s-cause-%s" % (nc.id, self.cause_proc.id)})
        self.assertFalse(s.yollar("/learn"), "kapanis ag cagrisini beklememeli")
        self.isleri_bitir()
        ogren = {i["body"]["fields"]["decision"]: i for i in s.yollar("/learn")}
        self.assertEqual(len(ogren), 2)
        self.assertEqual(ogren["severity"]["body"]["code"], "severity:%s" % self.sev_minor.id)
        self.assertEqual(ogren["cause"]["body"]["code"], "cause:%s" % self.cause_proc.id)
        is_ = isler.filtered(lambda j: j.item_id.endswith("-severity"))
        self.assertEqual(ogren["severity"]["idem"], is_.idempotency_key)
        self.assertTrue(is_.idempotency_key.startswith("odoo-qnc-learn-"))
        self.assertEqual(set(isler.mapped("state")), {"done"})

    def test_kisinin_degerleri_ogretilir(self):
        s = self._sahte()
        nc = self.uyg(origin_ids=[(6, 0, [self.origin_qc.id, self.origin_client.id])],
                      cause_ids=[(6, 0, [self.cause_tech.id, self.cause_proc.id])],
                      severity_id=self.sev_major.id, responsible_user_id=self.qa_b.id)
        self.kapat(nc)
        self.isleri_bitir()
        kodlar = sorted(i["body"]["code"] for i in s.yollar("/learn"))
        self.assertEqual(kodlar, sorted(["origin:%s" % self.origin_qc.id, "origin:%s" % self.origin_client.id,
                                         "cause:%s" % self.cause_tech.id, "cause:%s" % self.cause_proc.id,
                                         "severity:%s" % self.sev_major.id, "user:%s" % self.qa_b.id]))
        self.assertEqual(len({i["body"]["item_id"] for i in s.yollar("/learn")}), 6)

    def test_yeniden_denemede_ayni_idempotency_anahtari(self):
        s = self._sahte("500", decide_origin=False, decide_user=False, decide_severity=False)
        nc = self.uyg(origin_ids=[(6, 0, [self.origin_qc.id])], responsible_user_id=self.qa_a.id,
                      cause_ids=[(6, 0, [self.cause_tech.id])])
        self.kapat(nc)
        is_ = self.isler("qnc_learn")
        self.assertEqual(len(is_), 1)
        self.env["becda.job"]._process()
        self.assertEqual((is_.state, is_.attempts), ("pending", 1))
        s.mod = "ok"
        self.isleri_bitir()
        anahtarlar = [i["idem"] for i in s.yollar("/learn")]
        self.assertEqual(len(anahtarlar), 2)
        self.assertEqual(anahtarlar[0], anahtarlar[1])
        self.assertEqual(is_.state, "done")

    def test_kapandiktan_sonra_duzeltme_eskiyi_geri_alir(self):
        s = self._sahte(decide_origin=False, decide_user=False)
        nc = self.uyg(origin_ids=[(6, 0, [self.origin_qc.id])], responsible_user_id=self.qa_a.id,
                      cause_ids=[(6, 0, [self.cause_tech.id])], severity_id=self.sev_minor.id)
        self.kapat(nc)
        self.isleri_bitir()
        nc.severity_id = self.sev_major                                 # kalite müdürü düzeltti
        self.isleri_bitir()
        geri = s.yollar("/rollback")
        self.assertEqual(len(geri), 1)
        self.assertEqual(geri[0]["body"]["code"], "severity:%s" % self.sev_minor.id)
        self.assertTrue(geri[0]["idem"].startswith("odoo-qnc-rollback-"))
        ogren = [i["body"]["code"] for i in s.yollar("/learn")]
        self.assertEqual(ogren.count("severity:%s" % self.sev_major.id), 1)
        self.assertEqual(ogren.count("cause:%s" % self.cause_tech.id), 1)   # değişmeyen karar yeniden öğretilmez

    # ------------------------------------------------------------ geri alma
    def test_iptal_yeniden_acma_silme_geri_alir(self):
        s = self._sahte(decide_origin=False, decide_user=False, decide_severity=False)
        nc = self.uyg(origin_ids=[(6, 0, [self.origin_qc.id])], responsible_user_id=self.qa_a.id,
                      cause_ids=[(6, 0, [self.cause_tech.id])])
        self.kapat(nc)
        self.isleri_bitir()
        nc.stage_id = self.st_cancel                                    # iptal
        geri = self.isler("qnc_rollback")
        self.assertEqual(len(geri), 1)
        self.isleri_bitir()
        self.assertEqual(geri.state, "done")
        self.assertEqual(len(s.yollar("/rollback")), 1)
        self.assertEqual(s.yollar("/rollback")[0]["idem"], geri.idempotency_key)
        self.assertTrue(s.yollar("/jobs/j1"))

        self.kapat(nc)                                                  # yine kapat, sonra yeniden aç
        self.isleri_bitir()
        nc.stage_id = self.st_analysis
        self.isleri_bitir()
        self.assertEqual(len(s.yollar("/rollback")), 2)
        self.kapat(nc)
        self.isleri_bitir()
        nc.unlink()                                                     # silme
        self.isleri_bitir()
        self.assertEqual(len(s.yollar("/rollback")), 3)
        self.assertEqual(len({i["idem"] for i in s.yollar("/rollback")}), 3)

    def test_gonderilmemis_ogretme_iptal_edilir(self):
        s = self._sahte()
        nc = self.uyg(origin_ids=[(6, 0, [self.origin_qc.id])], responsible_user_id=self.qa_a.id,
                      cause_ids=[(6, 0, [self.cause_tech.id])])
        self.kapat(nc)
        is_ = self.isler("qnc_learn")
        self.assertEqual(len(is_), 3)                                   # köken, neden, sorumlu
        nc.unlink()
        self.assertEqual(set(is_.mapped("state")), {"cancelled"})
        self.assertFalse(self.isler("qnc_rollback"))
        self.isleri_bitir()
        self.assertFalse(s.yollar("/learn"))

    # ------------------------------------------------------------ Becda kapalıyken
    def test_becda_yavasken_kayit_beklemez(self):
        s = self._sahte("yavas", cevaplar=self._hepsi_emin())
        s.gecikme = 3.0
        self.env["becda.api"].set_cfg(self.company, {"timeout": 1})
        t0 = time.monotonic()
        nc = self.uyg()
        self.assertLess(time.monotonic() - t0, 2.5, "ilk zaman asiminda kalan kararlar beklememeli")
        self.assertEqual(len(s.istekler), 1)
        nc2 = self.uyg(origin_ids=[(6, 0, [self.origin_qc.id])], responsible_user_id=self.qa_a.id)  # devre kesici
        self.assertEqual(len(s.istekler), 1)
        self.kapat(nc2)
        self.assertEqual(nc2.state, "done")
        self.assertEqual(set(self.isler("qnc_learn").mapped("state")), {"pending"})
        self.assertFalse(nc.becda_suggestion_ids)

    def test_becda_kapaliyken_kayit_engellenmez(self):
        self.ayarla("http://127.0.0.1:9", "t1", "anahtar")              # dinleyen yok
        nc = self.uyg(origin_ids=[(6, 0, [self.origin_qc.id])], responsible_user_id=self.qa_a.id)
        self.assertTrue(nc.id)
        r = nc.action_becda_suggest()
        self.assertEqual(r["params"]["type"], "warning")
        self.kapat(nc)
        self.env["becda.job"]._process()
        is_ = self.isler("qnc_learn")
        self.assertTrue(is_)
        self.assertEqual({(j.state, j.attempts) for j in is_}, {("pending", 1)})

    def test_salt_okunur_anahtar_ogretme_basarisiz_kayit_normal(self):
        self._sahte("salt_okunur", cevaplar=self._hepsi_emin())
        nc = self.uyg()
        nc.severity_id = self.sev_minor
        self.kapat(nc)
        self.env["becda.job"]._process()
        is_ = self.isler("qnc_learn")
        self.assertEqual(is_.state, "failed")
        self.assertIn("read_only_key", is_.message)

    def test_yapilandirilmamissa_hic_cagri_yok(self):
        nc = self.uyg(origin_ids=[(6, 0, [self.origin_qc.id])], responsible_user_id=self.qa_a.id)
        self.kapat(nc)
        self.assertFalse(nc.becda_suggestion_ids)
        self.assertFalse(self.isler())

    # ------------------------------------------------------------ ısınma
    def test_isinma_toplu_ogretir(self):
        ortak = {"origin_ids": [(6, 0, [self.origin_qc.id])], "responsible_user_id": self.qa_a.id,
                 "cause_ids": [(6, 0, [self.cause_tech.id])], "severity_id": self.sev_major.id}
        kayitlar = self.Nc
        for _i in range(5):
            nc = self.uyg(**ortak)
            self.kapat(nc)
            kayitlar |= nc
        iptal = self.uyg(**ortak)
        iptal.stage_id = self.st_cancel
        s = self._sahte()
        kullanici = new_test_user(self.env, login="becda_qnc_wu", groups="base.group_user")
        with self.assertRaises(AccessError):
            self.env["becda.qnc.warmup"].with_user(kullanici).create({"months": 12})
        mudur = new_test_user(self.env, login="becda_qnc_wu_mgr",
                              groups="base.group_user,mgmtsystem.group_mgmtsystem_manager")
        sihirbaz = self.env["becda.qnc.warmup"].with_user(mudur).create({"months": 12})
        self.assertEqual(sihirbaz.record_count, 5)
        sihirbaz.action_start()
        self.isleri_bitir()
        toplu = s.yollar("/learn-batch")
        self.assertEqual(len(toplu), 1)
        self.assertTrue(toplu[0]["idem"].startswith("odoo-qnc-warmup-"))
        self.assertEqual(len(toplu[0]["body"]["records"]), 5 * 4)
        is_ = self.isler("qnc_warmup")
        self.assertEqual((is_.state, is_.progress_done), ("done", 5))
        self.assertTrue(all(kayitlar.sudo().mapped("becda_taught")))
        kayitlar[0].unlink()                                            # ısınmada öğretilen de geri alınır
        self.assertEqual(len(self.isler("qnc_rollback")), 4)
