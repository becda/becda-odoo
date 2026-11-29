import os
import time

from odoo import fields
from odoo.tests.common import TransactionCase, new_test_user

from odoo.addons.becda_odoo.models import becda_api
from odoo.addons.becda_odoo_maintenance.models import becda_mnt_api


def gercek_api():
    """Ortam değişkenlerinden yerel (gerçek) Becda sunucusu; yoksa None."""
    u, t, k = (os.environ.get(x) for x in ("BECDA_TEST_URL", "BECDA_TEST_TENANT", "BECDA_TEST_KEY"))
    if not (u and t and k):
        return None
    return {"url": u, "tenant": t, "key": k}


class BecdaMntCommon(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.api = cls.env["becda.mnt.api"]
        Team = cls.env["maintenance.team"]
        cls.team_default = Team.browse(cls.env["maintenance.request"].with_company(cls.company)._get_default_team_id())
        if not cls.team_default:
            cls.team_default = Team.create({"name": "Default team", "company_id": cls.company.id})
        cls.team_mech = Team.create({"name": "Mechanical", "company_id": cls.company.id})
        cls.team_elec = Team.create({"name": "Electrical", "company_id": cls.company.id})
        cls.tech_a = new_test_user(cls.env, login="becda_tech_a", groups="base.group_user", name="Ayse Tech",
                                   email="ayse@example.com")
        cls.tech_b = new_test_user(cls.env, login="becda_tech_b", groups="base.group_user", name="Mehmet Tech")
        Cat = cls.env["maintenance.equipment.category"]
        cls.cat_pump = Cat.create({"name": "Pumps"})
        cls.cat_motor = Cat.create({"name": "Motors"})
        Eq = cls.env["maintenance.equipment"]
        cls.pump = Eq.create({"name": "Pump P-101", "category_id": cls.cat_pump.id, "location": "Hall B, line 2"})
        cls.motor = Eq.create({"name": "Motor M-7", "category_id": cls.cat_motor.id})
        # Odoo ekipmanın teknisyenini varsayılan olarak oluşturan kullanıcı yapar; testte boş başlasın.
        (cls.pump | cls.motor).write({"technician_user_id": False})
        (cls.cat_pump | cls.cat_motor).write({"technician_user_id": False})
        cls.cause_seal = cls.env.ref("becda_odoo_maintenance.cause_seal")
        cls.cause_wear = cls.env.ref("becda_odoo_maintenance.cause_wear")
        cls.stage_new = cls.env.ref("maintenance.stage_0")
        cls.stage_done = cls.env.ref("maintenance.stage_3")
        cls.stage_progress = cls.env.ref("maintenance.stage_1")

    def setUp(self):
        super().setUp()
        becda_mnt_api._ACIK_DEVRE.clear()
        becda_api._ACIK_DEVRE.clear()
        self.addCleanup(becda_mnt_api._ACIK_DEVRE.clear)

    def ayarla(self, url, tenant, key, **mnt):
        self.env["becda.api"].set_cfg(self.company, {"enabled": True, "base_url": url, "tenant": tenant,
                                                     "api_key": key, "timeout": 5})
        ayar = {"suggest_on_create": True, "auto_fill": True}
        ayar.update(mnt)
        self.api.set_cfg(self.company, ayar)

    def talep(self, equipment=None, **vals):
        v = {"name": "Leak on the pump", "maintenance_type": "corrective",
             "equipment_id": (equipment or self.pump).id}
        v.update(vals)
        return self.env["maintenance.request"].create(v)

    def oneri(self, req, karar):
        return req.becda_suggestion_ids.filtered(lambda s: s.decision == karar)

    def isler(self, tur=None):
        dom = [("job_type", "in", ("mnt_learn", "mnt_rollback", "mnt_warmup"))]
        if tur:
            dom.append(("job_type", "=", tur))
        return self.env["becda.job"].sudo().search(dom)

    def isleri_bitir(self, en_cok_sn=240):
        Job = self.env["becda.job"].sudo()
        bitis = time.monotonic() + en_cok_sn
        while time.monotonic() < bitis:
            acik = self.isler().filtered(lambda j: j.state in ("pending", "running"))
            if not acik:
                return
            acik.write({"next_try": fields.Datetime.now()})
            Job._process()
            time.sleep(0.2)
        self.fail("jobs did not finish: %s" % self.isler().mapped("message"))
