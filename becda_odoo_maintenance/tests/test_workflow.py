"""Kurulum testleri ve GERÇEK yerel Becda sunucusuna karşı uçtan uca akış (BECDA_TEST_* ortam değişkenleri)."""
import uuid
from datetime import timedelta

from odoo import fields
from odoo.tests import tagged

from .common import BecdaMntCommon, gercek_api


def _gun(geri):
    return fields.Date.today() - timedelta(days=geri)


@tagged("post_install", "-at_install", "becda_mnt")
class TestKurulum(BecdaMntCommon):
    def test_gorunumler_ve_veriler(self):
        form = self.env["maintenance.request"].get_view(self.env.ref("maintenance.hr_equipment_request_view_form").id, "form")
        for parca in ("becda_failure_cause_id", "action_becda_suggest", "becda_suggestion_ids", "action_apply"):
            self.assertIn(parca, form["arch"])
        self.env["res.config.settings"].with_user(self.env.ref("base.user_admin")).get_view(
            self.env.ref("base.res_config_settings_view_form").id, "form")
        self.assertGreaterEqual(self.env["becda.failure.cause"].search_count([]), 10)
        for ad in ("action_becda_mnt_warmup", "action_becda_mnt_job", "action_becda_failure_cause"):
            self.assertTrue(self.env.ref("becda_odoo_maintenance." + ad))

    def test_kopyada_neden_ve_oneriler_tasinmaz(self):
        req = self.talep(becda_failure_cause_id=self.cause_seal.id)
        kopya = req.copy()
        self.assertFalse(kopya.becda_failure_cause_id)
        self.assertFalse(kopya.becda_suggestion_ids)


@tagged("post_install", "-at_install", "becda_mnt")
class TestGercekSunucu(BecdaMntCommon):
    def setUp(self):
        super().setUp()
        self.cfg = gercek_api()
        if not self.cfg:
            self.skipTest("BECDA_TEST_* tanimli degil")
        self.ayarla(self.cfg["url"], self.cfg["tenant"], self.cfg["key"])
        # Her test kendi tuzuyla: paylaşılan kiracıda yer özetleri testler arasında karışmasın.
        self.api.set_cfg(self.company, {"salt": "tuz-%s" % uuid.uuid4().hex})
        # Taze kiracı "erken öneri" modunda kalır; temel birikim bir kez yüklenir (ayrı bir karar adıyla).
        eksik = 500 - self._gozlem()
        if eksik > 0:
            dolgu = [{"fields": {"decision": "filler", "equipment": str(i % 9)}, "code": "filler:%s" % (i % 3),
                      "date": int(_gun(60 - i * 59 // eksik).strftime("%Y%m%d"))} for i in range(eksik)]
            self.api.call(self.company, "POST", "learn-batch", {"records": dolgu}, timeout=120)

    def _gozlem(self):
        return int(self.api.call(self.company, "GET", "status").get("observations") or 0)

    def _gecmis(self, adet=30):
        """Pompa için geçmiş: hep Mekanik ekip, Ayşe, yüksek öncelik, conta arızası. Kapanış tarihleri güne yayılır."""
        self.env["becda.api"].set_cfg(self.company, {"enabled": False})         # geçmiş tek tek öğretilmesin
        talepler = self.env["maintenance.request"]
        for i in range(adet):
            talepler |= self.talep(maintenance_team_id=self.team_mech.id, user_id=self.tech_a.id, priority="3",
                                   becda_failure_cause_id=self.cause_seal.id, stage_id=self.stage_done.id,
                                   request_date=_gun(90 - 2 * i))
        for i, t in enumerate(talepler):
            t.with_context(becda_skip=True).close_date = _gun(89 - 2 * i)
        self.env["becda.api"].set_cfg(self.company, {"enabled": True})
        return talepler

    def test_isinma_oneri_kapanis_ogretme_ve_geri_alma(self):
        gecmis = self._gecmis()
        once = self._gozlem()
        admin = self.env.ref("base.user_admin")
        self.env["becda.mnt.warmup"].with_user(admin).create({"months": 6}).action_start()
        self.isleri_bitir()
        is_ = self.isler("mnt_warmup")
        self.assertEqual((is_.state, is_.progress_done), ("done", len(gecmis)), is_.message)
        self.assertEqual(self._gozlem(), once + 4 * len(gecmis))

        # Gerçek sunucu bazen emin yanıtı bilerek insana yollar (kalite denetimi). O karar doldurulmaz, sorulur;
        # kişi Apply ile onaylar ve bu değer kapanışta öğretilir (kişinin onayı).
        req = self.talep()
        for _ in range(6):
            if req.becda_auto_count == 4:
                break
            req.action_becda_suggest()
        denetim = req.becda_suggestion_ids.filtered(lambda s: s.state != "auto")
        for s in denetim:
            self.assertEqual(s.state, "hint")
            self.assertIn("audit", s.reason.lower())
            s.action_apply()
        self.assertGreaterEqual(req.becda_auto_count, 3)
        self.assertEqual((req.maintenance_team_id, req.user_id, req.priority, req.becda_failure_cause_id),
                         (self.team_mech, self.tech_a, "3", self.cause_seal))

        # Kişi nedeni değiştirir ve kapatır: Becda'nın doldurup kimsenin değiştirmediği değerler öğretilmez.
        req.becda_failure_cause_id = self.cause_wear
        req.stage_id = self.stage_done
        ogren = self.isler("mnt_learn")
        beklenen = {"odoo-mnt-%s-%s" % (req.id, k) for k in set(denetim.mapped("decision")) | {"cause"}}
        self.assertEqual(set(ogren.mapped("item_id")), beklenen)
        once = self._gozlem()
        self.isleri_bitir()
        self.assertEqual(set(ogren.mapped("state")), {"done"}, ogren.mapped("message"))
        self.assertEqual(self._gozlem(), once + len(beklenen))

        # Aynı Idempotency-Key ile yeniden gönderim ikinci kez öğretmez.
        import json
        neden = ogren.filtered(lambda j: j.item_id.endswith("-cause"))
        self.api.call(self.company, "POST", "learn", json.loads(neden.payload), idempotency_key=neden.idempotency_key)
        self.assertEqual(self._gozlem(), once + len(beklenen))

        # Silme: öğretilen geri alınır.
        req.unlink()
        geri = self.isler("mnt_rollback")
        self.assertEqual(len(geri), len(beklenen))
        self.isleri_bitir()
        self.assertEqual(set(geri.mapped("state")), {"done"}, geri.mapped("message"))
        self.assertEqual(self._gozlem(), once)

    def test_bilinmeyen_ekipmanda_otomatik_doldurmaz_ya_da_sorar(self):
        self._gecmis(adet=20)
        Job = self.env["becda.job"]
        Job.mnt_enqueue_warmup(self.company, 6)
        self.isleri_bitir()
        req = self.talep(equipment=self.motor)
        for s in req.becda_suggestion_ids:
            self.assertTrue(s.code.startswith(s.decision + ":"), s.code)
            self.assertIn(s.state, ("auto", "hint", "agree"))
            self.assertTrue(s.reason)
