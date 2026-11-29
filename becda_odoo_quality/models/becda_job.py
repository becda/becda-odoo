"""becda_odoo'nun arka plan kuyruğuna kalite işleri eklenir: öğretme, geri alma, ısınma.

Kuyruk, cron ve yeniden deneme becda_odoo'dan gelir. Bu işler kendi istemcimizle (https, yönlendirme yok)
ve her işte sabit bir Idempotency-Key ile gönderilir: yeniden deneme ikinci kez öğretmez.
"""
import json
import time
import uuid
from datetime import datetime, time as dtime, timedelta

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models

BUTCE_SN = 40
PARCA = 100            # ısınmada bir çağrıda en çok bu kadar kayıt (kayıt başına birkaç öğretme satırı; üst sınır 1000)
QNC_TURLERI = ("qnc_learn", "qnc_rollback", "qnc_warmup")


class BecdaJob(models.Model):
    _inherit = "becda.job"

    job_type = fields.Selection(selection_add=[
        ("qnc_learn", "Quality: learn"),
        ("qnc_rollback", "Quality: rollback"),
        ("qnc_warmup", "Quality: warm-up"),
    ], ondelete={"qnc_learn": "cascade", "qnc_rollback": "cascade", "qnc_warmup": "cascade"})
    idempotency_key = fields.Char(copy=False, readonly=True)

    # ------------------------------------------------------------ kuyruğa yazma
    @api.model
    def qnc_enqueue_learn(self, company, records):
        """records: [{'item_id', 'payload'}]"""
        jobs = self.sudo()
        for r in records:
            jobs |= self.sudo().create({
                "job_type": "qnc_learn", "company_id": company.id, "item_id": r["item_id"],
                "payload": json.dumps(r["payload"]), "idempotency_key": "odoo-qnc-learn-" + uuid.uuid4().hex,
            })
        if records:
            self._kick()
        return jobs

    @api.model
    def qnc_enqueue_rollback(self, company, records):
        """Gönderilmemiş öğretme işi varsa iptal edilir; gönderilmişse geri alma işi açılır."""
        for r in records:
            bekleyen = self.sudo().search([("job_type", "=", "qnc_learn"), ("state", "=", "pending"),
                                           ("item_id", "=", r["item_id"]), ("company_id", "=", company.id)])
            if bekleyen:
                bekleyen.write({"state": "cancelled", "message": _("Cancelled before it was sent.")})
                if not any(bekleyen.mapped("attempts")):
                    continue          # hiç gönderilmedi; geri alınacak bir şey yok
            self.sudo().create({
                "job_type": "qnc_rollback", "company_id": company.id, "item_id": r["item_id"],
                "payload": json.dumps(r["payload"]), "idempotency_key": "odoo-qnc-rollback-" + uuid.uuid4().hex,
            })
            self._kick()

    @api.model
    def qnc_enqueue_warmup(self, company, months):
        job = self.sudo().create({"job_type": "qnc_warmup", "company_id": company.id, "months": months,
                                  "idempotency_key": "odoo-qnc-warmup-" + uuid.uuid4().hex})
        job.progress_total = self._qnc_warmup_records(job, count_only=True)
        self._kick()
        return job

    # ------------------------------------------------------------ çalıştırma
    def _qnc_api(self):
        return self.env["becda.qnc.api"]

    def _run_qnc_learn(self):
        self._qnc_api().call(self.company_id, "POST", "learn", json.loads(self.payload), timeout=15,
                             idempotency_key=self.idempotency_key)
        self.write({"state": "done", "message": False})

    def _run_qnc_rollback(self):
        company = self.company_id
        if not self.remote_job_id:
            r = self._qnc_api().call(company, "POST", "rollback", json.loads(self.payload), timeout=15,
                                     idempotency_key=self.idempotency_key)
            self.write({"remote_job_id": r.get("job_id"), "state": "running",
                        "next_try": fields.Datetime.now() + timedelta(seconds=2)})
            return
        r = self._qnc_api().call(company, "GET", "jobs/%s" % self.remote_job_id, timeout=15)
        durum = r.get("status")
        if durum == "done":
            self.write({"state": "done", "message": False})
        elif durum == "failed":
            self.write({"state": "failed", "message": ((r.get("error") or {}).get("message") or "failed")[:250]})
        else:
            self.write({"state": "running", "next_try": fields.Datetime.now() + timedelta(seconds=10)})

    def _qnc_warmup_records(self, job, count_only=False):
        gun = fields.Date.context_today(self) - relativedelta(months=job.months or 12)
        since = datetime.combine(gun, dtime.min)
        dom = [("company_id", "=", job.company_id.id), ("state", "=", "done"), ("becda_taught", "=", False),
               "|", ("closing_date", ">=", since), "&", ("closing_date", "=", False), ("create_date", ">=", since)]
        N = self.env["mgmtsystem.nonconformity"].sudo()
        if count_only:
            return N.search_count(dom)
        return N.search(dom + [("id", ">", job.cursor)], order="id", limit=PARCA)

    def _run_qnc_warmup(self):
        t0 = time.monotonic()
        self.state = "running"
        while time.monotonic() - t0 < BUTCE_SN:
            kayitlar_nc = self._qnc_warmup_records(self)
            if not kayitlar_nc:
                self.write({"state": "done", "message": False})
                return
            kayitlar, sahip, atlanan = [], [], 0
            for nc in kayitlar_nc:
                yukler = nc._becda_teach_payloads()
                if not yukler:
                    atlanan += 1
                for yuva, y in yukler.items():
                    kayitlar.append(y)
                    sahip.append((nc, yuva))
            basarili = 0
            if kayitlar:
                r = self._qnc_api().call(self.company_id, "POST", "learn-batch", {"records": kayitlar}, timeout=60,
                                         idempotency_key="%s-%s" % (self.idempotency_key, self.cursor))
                hatali = {x.get("index") for x in (r.get("results") or []) if isinstance(x, dict) and x.get("error")}
                ogretilen = {}
                for i, (nc, yuva) in enumerate(sahip):
                    if i not in hatali:
                        ogretilen.setdefault(nc, {})[yuva] = kayitlar[i]
                for nc, yuk in ogretilen.items():
                    nc.with_context(becda_skip=True).sudo().becda_taught = json.dumps(yuk)
                basarili = len(ogretilen)
                atlanan += len({nc for nc, _y in sahip}) - basarili
            self.write({"cursor": kayitlar_nc[-1].id, "attempts": 0,
                        "progress_done": self.progress_done + basarili,
                        "progress_failed": self.progress_failed + atlanan})
            if self.env.context.get("becda_commit"):
                self.env.cr.commit()      # noqa: B012 - ilerleme görünür kalsın
        self.write({"next_try": fields.Datetime.now()})
