"""Kurulum testleri ve GERÇEK yerel Becda sunucusuna karşı uçtan uca akış (BECDA_TEST_* ortam değişkenleri)."""
import json
from datetime import timedelta

from odoo import fields
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common import BecdaQncCommon, gercek_api


def _gun(geri):
    return fields.Date.today() - timedelta(days=geri)


@tagged("post_install", "-at_install", "becda_qnc")
class TestKurulum(BecdaQncCommon):
    def test_gorunumler_ve_veriler(self):
        form = self.Nc.get_view(self.env.ref("mgmtsystem_nonconformity.view_mgmtsystem_nonconformity_form").id, "form")
        for parca in ("action_becda_suggest", "becda_suggestion_ids", "action_apply", "becda_hint_count"):
            self.assertIn(parca, form["arch"])
        self.env["res.config.settings"].with_user(self.env.ref("base.user_admin")).get_view(
            self.env.ref("base.res_config_settings_view_form").id, "form")
        for ad in ("action_becda_qnc_warmup", "action_becda_qnc_job", "menu_becda_qnc_warmup"):
            self.assertTrue(self.env.ref("becda_odoo_quality." + ad))
        self.assertFalse(self.Nc._fields["responsible_user_id"].required)
        self.assertFalse(self.Nc._fields["origin_ids"].required)

    def test_bakim_eklentisi_gerekmez(self):
        self.assertNotIn("becda_odoo_maintenance", self.env["ir.module.module"].search(
            [("name", "=", "becda_odoo_quality")]).dependencies_id.mapped("name"))

    def test_kopyada_oneriler_tasinmaz(self):
        nc = self.uyg()
        self.env["becda.qnc.suggestion"].sudo().create({"nonconformity_id": nc.id, "decision": "cause",
                                                        "code": "cause:%s" % self.cause_tech.id, "state": "hint"})
        kopya = nc.copy()
        self.assertFalse(kopya.becda_suggestion_ids)
        self.assertFalse(kopya.sudo().becda_taught)


@tagged("post_install", "-at_install", "becda_qnc")
class TestGercekSunucu(BecdaQncCommon):
    def setUp(self):
        super().setUp()
        self.cfg = gercek_api()
        if not self.cfg:
            self.skipTest("BECDA_TEST_* tanimli degil")
        self.ayarla(self.cfg["url"], self.cfg["tenant"], self.cfg["key"])
        # Taze kiracı "erken öneri" modunda kalır; temel birikim bir kez yüklenir (ayrı bir karar adıyla).
        eksik = 500 - self._gozlem()
        if eksik > 0:
            dolgu = [{"fields": {"decision": "filler", "equipment": str(i % 9)}, "code": "filler:%s" % (i % 3),
                      "date": int(_gun(60 - i * 59 // eksik).strftime("%Y%m%d"))} for i in range(eksik)]
            self.api.call(self.company, "POST", "learn-batch", {"records": dolgu}, timeout=120)
        self.mudur = new_test_user(self.env, login="becda_qnc_e2e_mgr",
                                   groups="base.group_user,mgmtsystem.group_mgmtsystem_manager")

    def _gozlem(self):
        return int(self.api.call(self.company, "GET", "status").get("observations") or 0)

    def _gecmis(self, adet=30):
        """Tedarikçi parçası için geçmiş: hep giriş kontrolü kökenli, teknik arıza, büyük önem, Ayşe sorumlu."""
        self.env["becda.api"].set_cfg(self.company, {"enabled": False})         # geçmiş tek tek öğretilmesin
        kayitlar = self.Nc
        for _i in range(adet):
            nc = self.uyg(origin_ids=[(6, 0, [self.origin_qc.id])], cause_ids=[(6, 0, [self.cause_tech.id])],
                          severity_id=self.sev_major.id, responsible_user_id=self.qa_a.id)
            self.kapat(nc)
            kayitlar |= nc
        for i, nc in enumerate(kayitlar):
            nc.with_context(becda_skip=True, is_writing=True).closing_date = fields.Datetime.now() - timedelta(
                days=89 - 2 * i)
        self.env["becda.api"].set_cfg(self.company, {"enabled": True})
        return kayitlar

    def test_isinma_oneri_kapanis_ogretme_ve_geri_alma(self):
        gecmis = self._gecmis()
        once = self._gozlem()
        self.env["becda.qnc.warmup"].with_user(self.mudur).create({"months": 6}).action_start()
        self.isleri_bitir()
        is_ = self.isler("qnc_warmup")
        self.assertEqual((is_.state, is_.progress_done), ("done", len(gecmis)), is_.message)
        self.assertEqual(self._gozlem(), once + 4 * len(gecmis))

        # Gerçek sunucu bazen emin yanıtı bilerek insana yollar (kalite denetimi). O karar doldurulmaz, sorulur;
        # kişi Apply ile onaylar ve bu değer kapanışta öğretilir (kişinin onayı).
        nc = self.uyg()
        for _ in range(6):
            if nc.becda_auto_count == 4:
                break
            nc.action_becda_suggest()
        denetim = nc.becda_suggestion_ids.filtered(lambda s: s.state != "auto")
        for s in denetim:
            self.assertEqual(s.state, "hint")
            self.assertIn("audit", s.reason.lower())
            s.action_apply()
        self.assertGreaterEqual(nc.becda_auto_count, 3)
        self.assertEqual((nc.origin_ids, nc.cause_ids, nc.severity_id, nc.responsible_user_id),
                         (self.origin_qc, self.cause_tech, self.sev_major, self.qa_a))

        # Kişi önemi değiştirir ve kapatır: Becda'nın doldurup kimsenin değiştirmediği değerler öğretilmez.
        nc.severity_id = self.sev_minor
        self.kapat(nc)
        ogren = self.isler("qnc_learn")
        yuva = {"origin": "origin-%s" % self.origin_qc.id, "cause": "cause-%s" % self.cause_tech.id,
                "user": "user", "severity": "severity"}
        beklenen = {"odoo-qnc-%s-%s" % (nc.id, yuva[k]) for k in set(denetim.mapped("decision")) | {"severity"}}
        self.assertEqual(set(ogren.mapped("item_id")), beklenen)
        once = self._gozlem()
        self.isleri_bitir()
        self.assertEqual(set(ogren.mapped("state")), {"done"}, ogren.mapped("message"))
        self.assertEqual(self._gozlem(), once + len(beklenen))

        # Aynı Idempotency-Key ile yeniden gönderim ikinci kez öğretmez.
        onem = ogren.filtered(lambda j: j.item_id.endswith("-severity"))
        self.api.call(self.company, "POST", "learn", json.loads(onem.payload), idempotency_key=onem.idempotency_key)
        self.assertEqual(self._gozlem(), once + len(beklenen))

        # Silme: öğretilen geri alınır.
        nc.unlink()
        geri = self.isler("qnc_rollback")
        self.assertEqual(len(geri), len(beklenen))
        self.isleri_bitir()
        self.assertEqual(set(geri.mapped("state")), {"done"}, geri.mapped("message"))
        self.assertEqual(self._gozlem(), once)

    def test_bilinmeyen_girdide_kodlar_dogru_karara_ait(self):
        self._gecmis(adet=20)
        self.env["becda.job"].qnc_enqueue_warmup(self.company, 6)
        self.isleri_bitir()
        nc = self.uyg(partner=self.customer, **({"product": self.product_b} if self.has_product else {}))
        for s in nc.becda_suggestion_ids:
            self.assertTrue(s.code.startswith(s.decision + ":"), s.code)
            self.assertIn(s.state, ("auto", "hint", "agree"))
            self.assertTrue(s.reason)
