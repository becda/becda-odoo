"""becda_odoo'nun arka plan kuyruğuna bakım işleri eklenir: öğretme, geri alma, ısınma.

Kuyruk, cron ve yeniden deneme becda_odoo'dan gelir. Bu işler kendi istemcimizle (https, yönlendirme yok)
ve her işte sabit bir Idempotency-Key ile gönderilir: yeniden deneme ikinci kez öğretmez.
"""
import json
import time
import uuid

from dateutil.relativedelta import relativedelta
from datetime import timedelta

from odoo import _, api, fields, models

BUTCE_SN = 40
PARCA = 200            # ısınmada bir çağrıda en çok bu kadar talep (talep başına en çok 4 kayıt; üst sınır 1000)
MNT_TURLERI = ("mnt_learn", "mnt_rollback", "mnt_warmup")


class BecdaJob(models.Model):
    _inherit = "becda.job"

    job_type = fields.Selection(selection_add=[
        ("mnt_learn", "Maintenance: learn"),
        ("mnt_rollback", "Maintenance: rollback"),
        ("mnt_warmup", "Maintenance: warm-up"),
    ], ondelete={"mnt_learn": "cascade", "mnt_rollback": "cascade", "mnt_warmup": "cascade"})
    idempotency_key = fields.Char(copy=False, readonly=True)

    # ------------------------------------------------------------ kuyruğa yazma
    @api.model
    def mnt_enqueue_learn(self, company, records):
        """records: [{'item_id', 'payload'}]"""
        jobs = self.sudo()
        for r in records:
            jobs |= self.sudo().create({
                "job_type": "mnt_learn", "company_id": company.id, "item_id": r["item_id"],
                "payload": json.dumps(r["payload"]), "idempotency_key": "odoo-mnt-learn-" + uuid.uuid4().hex,
            })
        if records:
            self._kick()
        return jobs

    @api.model
    def mnt_enqueue_rollback(self, company, records):
        """Gönderilmemiş öğretme işi varsa iptal edilir; gönderilmişse geri alma işi açılır."""
        for r in records:
            bekleyen = self.sudo().search([("job_type", "=", "mnt_learn"), ("state", "=", "pending"),
                                           ("item_id", "=", r["item_id"]), ("company_id", "=", company.id)])
            if bekleyen:
                bekleyen.write({"state": "cancelled", "message": _("Cancelled before it was sent.")})
                if not any(bekleyen.mapped("attempts")):
                    continue          # hiç gönderilmedi; geri alınacak bir şey yok
            self.sudo().create({
                "job_type": "mnt_rollback", "company_id": company.id, "item_id": r["item_id"],
                "payload": json.dumps(r["payload"]), "idempotency_key": "odoo-mnt-rollback-" + uuid.uuid4().hex,
            })
            self._kick()

    @api.model
    def mnt_enqueue_warmup(self, company, months):
        job = self.sudo().create({"job_type": "mnt_warmup", "company_id": company.id, "months": months,
                                  "idempotency_key": "odoo-mnt-warmup-" + uuid.uuid4().hex})
        job.progress_total = self._mnt_warmup_requests(job, count_only=True)
        self._kick()
        return job

    # ------------------------------------------------------------ çalıştırma
    def _mnt_api(self):
        return self.env["becda.mnt.api"]

    def _run_mnt_learn(self):
        self._mnt_api().call(self.company_id, "POST", "learn", json.loads(self.payload), timeout=15,
                             idempotency_key=self.idempotency_key)
        self.write({"state": "done", "message": False})

    def _run_mnt_rollback(self):
        company = self.company_id
        if not self.remote_job_id:
            r = self._mnt_api().call(company, "POST", "rollback", json.loads(self.payload), timeout=15,
                                     idempotency_key=self.idempotency_key)
            self.write({"remote_job_id": r.get("job_id"), "state": "running",
                        "next_try": fields.Datetime.now() + timedelta(seconds=2)})
            return
        r = self._mnt_api().call(company, "GET", "jobs/%s" % self.remote_job_id, timeout=15)
        durum = r.get("status")
        if durum == "done":
            self.write({"state": "done", "message": False})
        elif durum == "failed":
            self.write({"state": "failed", "message": ((r.get("error") or {}).get("message") or "failed")[:250]})
        else:
            self.write({"state": "running", "next_try": fields.Datetime.now() + timedelta(seconds=10)})

    def _mnt_warmup_requests(self, job, count_only=False):
        since = fields.Date.context_today(self) - relativedelta(months=job.months or 12)
        dom = [("company_id", "=", job.company_id.id), ("stage_id.done", "=", True), ("archive", "=", False),
               ("becda_taught", "=", False), ("request_date", ">=", since)]
        R = self.env["maintenance.request"].sudo()
        if count_only:
            return R.search_count(dom)
        return R.search(dom + [("id", ">", job.cursor)], order="id", limit=PARCA)

    def _run_mnt_warmup(self):
        t0 = time.monotonic()
        self.state = "running"
        while time.monotonic() - t0 < BUTCE_SN:
            talepler = self._mnt_warmup_requests(self)
            if not talepler:
                self.write({"state": "done", "message": False})
                return
            kayitlar, sahip, atlanan = [], [], 0
            for req in talepler:
                yukler = req._becda_teach_payloads()
                if not yukler:
                    atlanan += 1
                for karar, y in yukler.items():
                    kayitlar.append(y)
                    sahip.append((req, karar))
            basarili = 0
            if kayitlar:
                r = self._mnt_api().call(self.company_id, "POST", "learn-batch", {"records": kayitlar}, timeout=60,
                                         idempotency_key="%s-%s" % (self.idempotency_key, self.cursor))
                hatali = {x.get("index") for x in (r.get("results") or []) if isinstance(x, dict) and x.get("error")}
                ogretilen = {}
                for i, (req, karar) in enumerate(sahip):
                    if i not in hatali:
                        ogretilen.setdefault(req, {})[karar] = kayitlar[i]
                for req, yuk in ogretilen.items():
                    req.with_context(becda_skip=True).sudo().becda_taught = json.dumps(yuk)
                basarili = len(ogretilen)
                atlanan += len({req for req, _k in sahip}) - basarili
            self.write({"cursor": talepler[-1].id, "attempts": 0,
                        "progress_done": self.progress_done + basarili,
                        "progress_failed": self.progress_failed + atlanan})
            if self.env.context.get("becda_commit"):
                self.env.cr.commit()      # noqa: B012 - ilerleme görünür kalsın
        self.write({"next_try": fields.Datetime.now()})
