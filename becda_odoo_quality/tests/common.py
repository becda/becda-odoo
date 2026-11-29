import os
import time

from odoo import fields
from odoo.tests.common import TransactionCase, new_test_user

from odoo.addons.becda_odoo.models import becda_api
from odoo.addons.becda_odoo_quality.models import becda_qnc_api

NC = "mgmtsystem_nonconformity."


def gercek_api():
    """Ortam değişkenlerinden yerel (gerçek) Becda sunucusu; yoksa None."""
    u, t, k = (os.environ.get(x) for x in ("BECDA_TEST_URL", "BECDA_TEST_TENANT", "BECDA_TEST_KEY"))
    if not (u and t and k):
        return None
    return {"url": u, "tenant": t, "key": k}


class BecdaQncCommon(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.api = cls.env["becda.qnc.api"]
        cls.Nc = cls.env["mgmtsystem.nonconformity"]
        grup = "base.group_user,mgmtsystem.group_mgmtsystem_user"
        cls.qa_a = new_test_user(cls.env, login="becda_qa_a", groups=grup, name="Ayse Quality", email="ayse@example.com")
        cls.qa_b = new_test_user(cls.env, login="becda_qa_b", groups=grup, name="Mehmet Quality")
        cls.manager = new_test_user(cls.env, login="becda_qa_mgr", groups=grup, name="Quality Manager")
        Partner = cls.env["res.partner"]
        cls.supplier = Partner.create({"name": "Steel Parts Ltd", "is_company": True, "email": "sales@steelparts.example",
                                       "phone": "+90 212 555 44 33"})
        cls.customer = Partner.create({"name": "Retail Buyer Inc", "is_company": True})
        if "supplier_rank" in Partner._fields:
            cls.supplier.supplier_rank = 1
            cls.customer.customer_rank = 1
        cls.has_product = "product_id" in cls.Nc._fields
        if cls.has_product:
            cls.categ = cls.env["product.category"].create({"name": "Housings"})
            cls.product = cls.env["product.product"].create({"name": "Pump housing PH-2", "categ_id": cls.categ.id})
            cls.product_b = cls.env["product.product"].create({"name": "Valve V-9", "categ_id": cls.categ.id})
        r = cls.env.ref
        cls.origin_qc = r(NC + "nc_origin_qc")
        cls.origin_client = r(NC + "nc_origin_external_client")
        cls.cause_tech = r(NC + "technical_failure")
        cls.cause_proc = r(NC + "procedure_not_respected")
        cls.sev_major = r(NC + "nonconformity_severity_maj")
        cls.sev_minor = r(NC + "nonconformity_severity_min")
        cls.st_draft = r(NC + "stage_draft")
        cls.st_analysis = r(NC + "stage_analysis")
        cls.st_done = r(NC + "stage_done")
        cls.st_cancel = r(NC + "stage_cancel")

    def setUp(self):
        super().setUp()
        becda_qnc_api._ACIK_DEVRE.clear()
        becda_api._ACIK_DEVRE.clear()
        self.addCleanup(becda_qnc_api._ACIK_DEVRE.clear)

    def ayarla(self, url, tenant, key, **qnc):
        self.env["becda.api"].set_cfg(self.company, {"enabled": True, "base_url": url, "tenant": tenant,
                                                     "api_key": key, "timeout": 5})
        ayar = {"suggest_on_create": True, "auto_fill": True}
        ayar.update(qnc)
        self.api.set_cfg(self.company, ayar)

    def uyg(self, partner=None, product=None, **vals):
        """Taslakta yeni bir uygunsuzluk. Köken ve sorumlu verilmezse boş kalır."""
        v = {"name": "Scratches on the housing", "partner_id": (partner or self.supplier).id,
             "manager_user_id": self.manager.id, "description": "Deep scratches found at incoming inspection."}
        if self.has_product:
            v["product_id"] = (product or self.product).id
        v.update(vals)
        return self.Nc.create(v)

    def kapat(self, nc):
        nc.write({"evaluation_comments": "Checked.", "stage_id": self.st_done.id})

    def oneri(self, nc, karar):
        return nc.becda_suggestion_ids.filtered(lambda s: s.decision == karar)

    def isler(self, tur=None):
        dom = [("job_type", "in", ("qnc_learn", "qnc_rollback", "qnc_warmup"))]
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
