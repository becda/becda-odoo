"""Sahte API ile birim ve akış testleri: öneri, doldurma kuralları, öğretme, geri alma, güvenlik, hata durumları."""
import json
import os
import time
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from odoo.addons.becda_odoo.models.becda_api import BecdaError
from odoo.addons.becda_odoo_maintenance.models.becda_mnt_api import SERIE, adres_izinli, metni_temizle

from .common import BecdaMntCommon
from .sahte_api import SahteApi


@tagged("post_install", "-at_install", "becda_mnt")
class TestBecdaMaintenance(BecdaMntCommon):
    def _sahte(self, mod="ok", cevaplar=None, **mnt):
        s = SahteApi(mod, cevaplar=cevaplar)
        self.addCleanup(s.kapat)
        self.ayarla(s.adres, "t1", "anahtar", **mnt)
        return s

    def _hepsi_emin(self):
        return {"team": ("team:%s" % self.team_mech.id, True), "user": ("user:%s" % self.tech_a.id, True),
                "priority": ("priority:3", True), "cause": ("cause:%s" % self.cause_seal.id, True)}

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
            req = self.talep()                     # kayıt yine olur; öneri yapılmaz
            self.assertTrue(req.id)
            self.assertFalse(req.becda_suggestion_ids)

    def test_yonlendirme_izlenmez_3xx_hata(self):
        hedef = SahteApi("ok", cevaplar=self._hepsi_emin())
        self.addCleanup(hedef.kapat)
        s = self._sahte("yonlendir")
        s.yonlendir = hedef.adres
        with self.assertRaises(BecdaError) as e:
            self.api.call(self.company, "GET", "whoami")
        self.assertEqual(e.exception.code, "redirect")
        self.assertEqual(e.exception.status, 302)
        req = self.talep()
        self.assertFalse(req.becda_suggestion_ids)
        self.assertEqual(hedef.istekler, [], "anahtar yonlendirilen adrese gitmemeli")

    def test_ayarlari_yalniz_yonetici_degistirir(self):
        mudur = new_test_user(self.env, login="becda_mnt_mgr", groups="base.group_user,maintenance.group_equipment_manager")
        with self.assertRaises(AccessError):
            self.env["res.config.settings"].with_user(mudur).create({"becda_mnt_auto_fill": False})
        self.assertNotIn("becda_mnt_auto_fill", self.env["res.config.settings"].with_user(mudur).fields_get())
        admin = self.env.ref("base.user_admin")
        ayar = self.env["res.config.settings"].with_user(admin).create(
            {"becda_mnt_auto_fill": False, "becda_mnt_decide_user": False})
        ayar.execute()
        m = self.api.get_cfg(self.company)["mnt"]
        self.assertFalse(m["auto_fill"])
        self.assertFalse(m["decide_user"])
        self.assertTrue(m["decide_team"])

    def test_kisisel_veri_gonderilmez(self):
        s = self._sahte(cevaplar=self._hepsi_emin(), send_text=True)
        self.talep(description="<p>Seal leaks. Call ayse@example.com or +90 532 123 45 67, see https://x.example/a</p>",
                   user_id=self.tech_a.id)
        govdeler = [i["body"] for i in s.yollar("/predict")]
        self.assertEqual(len(govdeler), 4)
        ham = json.dumps(govdeler)
        for gizli in ("ayse@example.com", "532 123", "x.example", "Ayse", "Pump P-101", "Hall B", "Mechanical"):
            self.assertNotIn(gizli, ham)
        alanlar = govdeler[0]["fields"]
        self.assertEqual(set(alanlar), {"equipment", "equipment_category", "maintenance_type", "location", "decision"})
        self.assertEqual(alanlar["equipment"], str(self.pump.id))
        self.assertEqual(len(alanlar["location"]), 32)                  # tuzlu özet
        self.assertEqual(govdeler[0]["text"], "Seal leaks. Call or , see")
        self.assertEqual({g["fields"]["decision"] for g in govdeler}, {"team", "user", "priority", "cause"})
        self.assertEqual(s.istekler[0]["client"], "odoo-maint-%s/1.0" % SERIE)
        self.assertEqual(s.istekler[0]["auth"], "Bearer anahtar")

    def test_metin_temizleme(self):
        self.assertEqual(metni_temizle("<p>Mail a.b@c.co tel 0212 555 44 33 www.site.com ok</p>"), "Mail tel ok")
        self.assertEqual(metni_temizle(False), "")

    # ------------------------------------------------------------ doldurma kuralları
    def test_emin_ise_yalniz_bos_alanlari_doldurur(self):
        self._sahte(cevaplar=self._hepsi_emin())
        req = self.talep()
        self.assertEqual(req.maintenance_team_id, self.team_mech)       # genel varsayılan ekip boş sayılır
        self.assertEqual(req.user_id, self.tech_a)
        self.assertEqual(req.priority, "3")
        self.assertEqual(req.becda_failure_cause_id, self.cause_seal)
        self.assertEqual(set(req.becda_suggestion_ids.mapped("state")), {"auto"})
        self.assertEqual(req.becda_auto_count, 4)
        self.assertEqual(self.oneri(req, "team").value_label, "Mechanical")

    def test_kisinin_sectigi_deger_ezilmez(self):
        self._sahte(cevaplar=self._hepsi_emin())
        req = self.talep(user_id=self.tech_b.id, priority="1", maintenance_team_id=self.team_elec.id,
                         becda_failure_cause_id=self.cause_wear.id)
        self.assertEqual((req.user_id, req.priority, req.maintenance_team_id, req.becda_failure_cause_id),
                         (self.tech_b, "1", self.team_elec, self.cause_wear))
        oneriler = req.becda_suggestion_ids
        self.assertEqual(set(oneriler.mapped("state")), {"hint"})
        self.assertEqual(self.oneri(req, "user").confidence, 0.97)
        self.assertIn("A person already chose", self.oneri(req, "user").reason)
        self.assertEqual(req.becda_hint_count, 4)

    def test_ekipman_ekibi_kisinin_secimi_sayilir(self):
        self.pump.maintenance_team_id = self.team_elec
        self._sahte(cevaplar=self._hepsi_emin())
        req = self.talep(maintenance_team_id=self.team_elec.id)        # formdaki onchange ekipmanın ekibini yazar
        self.assertEqual(req.maintenance_team_id, self.team_elec)
        self.assertEqual(self.oneri(req, "team").state, "hint")

    def test_emin_degilse_yalniz_oneri_ve_uygula(self):
        cev = {"cause": ("cause:%s" % self.cause_seal.id, False), "priority": ("priority:2", False)}
        self._sahte(cevaplar=cev)
        req = self.talep()
        self.assertFalse(req.becda_failure_cause_id)
        self.assertFalse(req.priority in ("1", "2", "3"))
        satir = self.oneri(req, "cause")
        self.assertEqual((satir.state, satir.confidence, satir.reason), ("hint", 0.55, "Please check this one."))
        self.assertEqual(satir.value_label, self.cause_seal.name)
        self.assertFalse(self.oneri(req, "team"))                       # no_suggestion: satır yok
        satir.action_apply()
        self.assertEqual(req.becda_failure_cause_id, self.cause_seal)
        self.assertEqual(satir.state, "applied")

    def test_oneri_kapatilinca_doldurmaz(self):
        self._sahte(cevaplar=self._hepsi_emin(), auto_fill=False, decide_user=False)
        req = self.talep()
        self.assertFalse(req.becda_failure_cause_id)
        self.assertEqual(self.oneri(req, "cause").state, "hint")
        self.assertFalse(self.oneri(req, "user"))

    def test_baska_karara_ait_kod_yok_sayilir(self):
        self._sahte(cevaplar={"cause": ("user:%s" % self.tech_a.id, True), "team": ("team:999999", True)})
        req = self.talep()
        self.assertFalse(self.oneri(req, "cause"))
        self.assertFalse(req.becda_failure_cause_id)
        self.assertEqual(req.maintenance_team_id, self.team_default)    # geçersiz ekip doldurulmaz
        self.assertEqual(self.oneri(req, "team").state, "hint")

    def test_dugme_ile_oneri(self):
        s = self._sahte(cevaplar=self._hepsi_emin(), suggest_on_create=False)
        req = self.talep()
        self.assertFalse(s.istekler)
        r = req.action_becda_suggest()
        self.assertEqual(r["params"]["type"], "success")
        self.assertEqual(req.becda_failure_cause_id, self.cause_seal)
        req.stage_id = self.stage_done
        with self.assertRaises(UserError):
            req.action_becda_suggest()

    # ------------------------------------------------------------ öğretme
    def test_bitince_ogretir_becda_degerini_geri_ogretmez(self):
        s = self._sahte(cevaplar=self._hepsi_emin())
        req = self.talep()
        req.becda_failure_cause_id = self.cause_wear                   # kişi Becda'nın değerini değiştirdi
        self.assertEqual(self.oneri(req, "cause").state, "overridden")
        req.stage_id = self.stage_progress
        self.assertFalse(self.isler())
        req.stage_id = self.stage_done
        isler = self.isler("mnt_learn")
        self.assertEqual(isler.mapped("item_id"), ["odoo-mnt-%s-cause" % req.id])
        self.assertFalse(s.yollar("/learn"), "kapanis ag cagrisini beklememeli")
        self.isleri_bitir()
        ogren = s.yollar("/learn")
        self.assertEqual(len(ogren), 1)
        self.assertEqual(ogren[0]["body"]["code"], "cause:%s" % self.cause_wear.id)
        self.assertEqual(ogren[0]["body"]["fields"]["decision"], "cause")
        self.assertEqual(ogren[0]["idem"], isler.idempotency_key)
        self.assertTrue(isler.idempotency_key.startswith("odoo-mnt-learn-"))
        self.assertEqual(isler.state, "done")

    def test_kisinin_degerleri_ogretilir(self):
        s = self._sahte()
        req = self.talep(user_id=self.tech_b.id, priority="2", becda_failure_cause_id=self.cause_wear.id,
                         maintenance_team_id=self.team_elec.id)
        req.stage_id = self.stage_done
        self.isleri_bitir()
        kodlar = {i["body"]["fields"]["decision"]: i["body"]["code"] for i in s.yollar("/learn")}
        self.assertEqual(kodlar, {"team": "team:%s" % self.team_elec.id, "user": "user:%s" % self.tech_b.id,
                                  "priority": "priority:2", "cause": "cause:%s" % self.cause_wear.id})

    def test_yeniden_denemede_ayni_idempotency_anahtari(self):
        s = self._sahte("500", decide_team=False)
        req = self.talep(becda_failure_cause_id=self.cause_wear.id)
        req.stage_id = self.stage_done
        is_ = self.isler("mnt_learn")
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
        s = self._sahte()
        req = self.talep(becda_failure_cause_id=self.cause_wear.id, priority="2")
        req.stage_id = self.stage_done
        self.isleri_bitir()
        req.becda_failure_cause_id = self.cause_seal                   # güvenilirlik mühendisi düzeltti
        self.isleri_bitir()
        geri = s.yollar("/rollback")
        self.assertEqual(len(geri), 1)
        self.assertEqual(geri[0]["body"]["code"], "cause:%s" % self.cause_wear.id)
        self.assertTrue(geri[0]["idem"].startswith("odoo-mnt-rollback-"))
        ogren = [i["body"]["code"] for i in s.yollar("/learn")]
        self.assertEqual(ogren.count("cause:%s" % self.cause_seal.id), 1)
        self.assertEqual(ogren.count("priority:2"), 1)                  # değişmeyen karar yeniden öğretilmez

    # ------------------------------------------------------------ geri alma
    def test_iptal_yeniden_acma_silme_geri_alir(self):
        s = self._sahte(decide_team=False)
        req = self.talep(becda_failure_cause_id=self.cause_wear.id)
        req.stage_id = self.stage_done
        self.isleri_bitir()
        req.archive_equipment_request()                                 # "Cancel" düğmesi
        geri = self.isler("mnt_rollback")
        self.assertEqual(len(geri), 1)
        self.isleri_bitir()
        self.assertEqual(geri.state, "done")
        self.assertEqual(len(s.yollar("/rollback")), 1)
        self.assertEqual(s.yollar("/rollback")[0]["idem"], geri.idempotency_key)
        self.assertTrue(s.yollar("/jobs/j1"))

        req.reset_equipment_request()                                   # yeniden aç, yine kapat
        req.stage_id = self.stage_done
        self.isleri_bitir()
        req.stage_id = self.stage_progress                              # bitmişten geri çekildi
        self.isleri_bitir()
        self.assertEqual(len(s.yollar("/rollback")), 2)
        req.stage_id = self.stage_done
        self.isleri_bitir()
        req.unlink()                                                    # silme
        self.isleri_bitir()
        self.assertEqual(len(s.yollar("/rollback")), 3)
        self.assertEqual(len({i["idem"] for i in s.yollar("/rollback")}), 3)

    def test_gonderilmemis_ogretme_iptal_edilir(self):
        s = self._sahte()
        req = self.talep(becda_failure_cause_id=self.cause_wear.id)
        req.stage_id = self.stage_done
        is_ = self.isler("mnt_learn")
        self.assertEqual(len(is_), 2)                                   # ekip (varsayılan) ve neden
        req.unlink()
        self.assertEqual(set(is_.mapped("state")), {"cancelled"})
        self.assertFalse(self.isler("mnt_rollback"))
        self.isleri_bitir()
        self.assertFalse(s.yollar("/learn"))

    # ------------------------------------------------------------ Becda kapalıyken
    def test_becda_yavasken_kayit_beklemez(self):
        s = self._sahte("yavas", cevaplar=self._hepsi_emin())
        s.gecikme = 3.0
        self.env["becda.api"].set_cfg(self.company, {"timeout": 1})
        t0 = time.monotonic()
        req = self.talep()
        self.assertLess(time.monotonic() - t0, 2.5, "ilk zaman asiminda kalan kararlar beklememeli")
        self.assertEqual(len(s.istekler), 1)
        req2 = self.talep()                                            # devre kesici: hiç beklemez
        self.assertEqual(len(s.istekler), 1)
        req2.write({"becda_failure_cause_id": self.cause_wear.id, "stage_id": self.stage_done.id})
        self.assertTrue(req2.stage_id.done)
        self.assertEqual(set(self.isler("mnt_learn").mapped("state")), {"pending"})
        self.assertFalse(req.becda_suggestion_ids)

    def test_becda_kapaliyken_kayit_engellenmez(self):
        self.ayarla("http://127.0.0.1:9", "t1", "anahtar", decide_team=False)      # dinleyen yok
        req = self.talep()
        self.assertTrue(req.id)
        r = req.action_becda_suggest()
        self.assertEqual(r["params"]["type"], "warning")
        req.write({"becda_failure_cause_id": self.cause_wear.id, "stage_id": self.stage_done.id})
        self.env["becda.job"]._process()
        is_ = self.isler("mnt_learn")
        self.assertEqual((is_.state, is_.attempts), ("pending", 1))

    def test_salt_okunur_anahtar_ogretme_basarisiz_kayit_normal(self):
        self._sahte("salt_okunur", cevaplar=self._hepsi_emin())
        req = self.talep()
        req.becda_failure_cause_id = self.cause_wear
        req.stage_id = self.stage_done
        self.env["becda.job"]._process()
        is_ = self.isler("mnt_learn")
        self.assertEqual(is_.state, "failed")
        self.assertIn("read_only_key", is_.message)

    def test_yapilandirilmamissa_hic_cagri_yok(self):
        req = self.talep()
        req.stage_id = self.stage_done
        self.assertFalse(req.becda_suggestion_ids)
        self.assertFalse(self.isler())

    # ------------------------------------------------------------ ısınma
    def test_isinma_toplu_ogretir(self):
        talepler = self.env["maintenance.request"]
        for i in range(5):
            talepler |= self.talep(becda_failure_cause_id=self.cause_seal.id, priority="2", stage_id=self.stage_done.id)
        self.talep(becda_failure_cause_id=self.cause_seal.id, stage_id=self.stage_done.id).archive_equipment_request()
        s = self._sahte()
        sihirbaz = self.env["becda.mnt.warmup"].with_user(self.env.ref("base.user_admin")).create({"months": 12})
        self.assertEqual(sihirbaz.request_count, 5)
        sihirbaz.action_start()
        self.isleri_bitir()
        toplu = s.yollar("/learn-batch")
        self.assertEqual(len(toplu), 1)
        self.assertTrue(toplu[0]["idem"].startswith("odoo-mnt-warmup-"))
        kayitlar = toplu[0]["body"]["records"]
        self.assertEqual(len(kayitlar), 5 * 3)                          # ekip (varsayılan), öncelik, neden
        is_ = self.isler("mnt_warmup")
        self.assertEqual((is_.state, is_.progress_done), ("done", 5))
        self.assertTrue(all(talepler.sudo().mapped("becda_taught")))
        talepler[0].unlink()                                            # ısınmada öğretilen de geri alınır
        self.assertEqual(len(self.isler("mnt_rollback")), 3)
