"""Arka plan işleri: öğretme, geri alma ve ısınma. Fatura işlemleri ağı beklemez; iş kuyruğa yazılır."""
import json
import logging
import time
from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models

from .becda_api import BecdaError

_logger = logging.getLogger(__name__)

PARCA = 1000                 # öğretme-toplu çağrısı başına kayıt (API üst sınırı)
EN_COK_DENEME = 8
BUTCE_SN = 40                # cron çalışması başına süre bütçesi


class BecdaJob(models.Model):
    _name = "becda.job"
    _description = "Becda background job"
    _order = "id desc"

    name = fields.Char(compute="_compute_name")
    job_type = fields.Selection([("learn", "Learn"), ("rollback", "Rollback"), ("warmup", "Warm-up")],
                                required=True, index=True)
    state = fields.Selection([("pending", "Waiting"), ("running", "Running"), ("done", "Done"),
                              ("failed", "Failed"), ("cancelled", "Cancelled")],
                             default="pending", required=True, index=True)
    company_id = fields.Many2one("res.company", required=True, default=lambda s: s.env.company)
    item_id = fields.Char(index=True)
    payload = fields.Text()
    attempts = fields.Integer()
    next_try = fields.Datetime(default=fields.Datetime.now, index=True)
    message = fields.Char()
    remote_job_id = fields.Char()
    months = fields.Integer()
    cursor = fields.Integer()
    progress_total = fields.Integer("Total")
    progress_done = fields.Integer("Taught")
    progress_failed = fields.Integer("Skipped or rejected")
    progress = fields.Float(compute="_compute_progress")

    @api.depends("job_type", "state")
    def _compute_name(self):
        etiket = dict(self._fields["job_type"].selection)
        for j in self:
            j.name = "%s #%s" % (etiket.get(j.job_type, ""), j.id or "")

    @api.depends("progress_total", "progress_done", "progress_failed", "state")
    def _compute_progress(self):
        for j in self:
            if j.state == "done":
                j.progress = 100.0
            elif j.progress_total:
                j.progress = min(100.0, 100.0 * (j.progress_done + j.progress_failed) / j.progress_total)
            else:
                j.progress = 0.0

    # ------------------------------------------------------------ kuyruğa yazma
    @api.model
    def _kick(self):
        """Cron'u hemen tetikler (en iyi çaba)."""
        try:
            cron = self.env.ref("becda_odoo.cron_isle", raise_if_not_found=False)
            if cron and hasattr(cron, "_trigger"):
                cron.sudo()._trigger()
        except Exception:      # noqa: BLE001 - tetikleme başarısızsa zamanlı çalışma yine alır
            _logger.debug("cron trigger failed", exc_info=True)

    @api.model
    def enqueue_learn(self, company, records):
        """records: [{'item_id', 'payload': {fields, code, date, item_id}}]"""
        jobs = self.sudo()
        for r in records:
            jobs |= self.sudo().create({
                "job_type": "learn", "company_id": company.id, "item_id": r["item_id"],
                "payload": json.dumps(r["payload"]),
            })
        if records:
            self._kick()
        return jobs

    @api.model
    def enqueue_rollback(self, company, records):
        """Henüz gönderilmemiş öğretme işi varsa onu iptal eder; gönderilmişse geri alma işi açar."""
        for r in records:
            bekleyen = self.sudo().search([("job_type", "=", "learn"), ("state", "=", "pending"),
                                           ("item_id", "=", r["item_id"]), ("company_id", "=", company.id)])
            if bekleyen:
                bekleyen.write({"state": "cancelled", "message": _("Cancelled before it was sent.")})
                continue
            self.sudo().create({
                "job_type": "rollback", "company_id": company.id, "item_id": r["item_id"],
                "payload": json.dumps(r["payload"]),
            })
            self._kick()

    @api.model
    def enqueue_warmup(self, company, months):
        job = self.sudo().create({"job_type": "warmup", "company_id": company.id, "months": months})
        job.progress_total = self._warmup_lines(job, count_only=True)
        self._kick()
        return job

    # ------------------------------------------------------------ çalıştırma
    @api.model
    def cron_process(self):
        self.with_context(becda_commit=True)._process(budget=BUTCE_SN)
        self.sudo().search([("state", "in", ("done", "cancelled")),
                            ("write_date", "<", fields.Datetime.now() - timedelta(days=30))]).unlink()
        if self.sudo().search_count([("state", "in", ("pending", "running")), ("next_try", "<=", fields.Datetime.now())]):
            self._kick()

    @api.model
    def _process(self, budget=BUTCE_SN, limit=200):
        """Vadesi gelen işleri sırayla çalıştırır. Test ve cron aynı yolu kullanır."""
        t0 = time.monotonic()
        isler = self.sudo().search([("state", "in", ("pending", "running")),
                                    ("next_try", "<=", fields.Datetime.now())], order="id", limit=limit)
        for j in isler:
            if time.monotonic() - t0 > budget:
                break
            j._run()
            if self.env.context.get("becda_commit"):
                self.env.cr.commit()      # noqa: B012 - her iş adımı kalıcı olsun
        return isler

    def _run(self):
        self.ensure_one()
        try:
            getattr(self, "_run_%s" % self.job_type)()
        except BecdaError as e:
            self._on_error(e)
        except Exception as e:      # noqa: BLE001 - kuyruk hiçbir hatada durmasın
            _logger.exception("Becda job %s failed", self.id)
            self.write({"state": "failed", "message": str(e)[:250]})

    def _on_error(self, e):
        self.ensure_one()
        n = self.attempts + 1
        if e.transient and n < EN_COK_DENEME:
            bekle = min(60, 2 ** n)         # dakika
            self.write({"attempts": n, "state": "pending", "message": str(e)[:250],
                        "next_try": fields.Datetime.now() + timedelta(minutes=bekle)})
        else:
            self.write({"attempts": n, "state": "failed", "message": ("%s: %s" % (e.code, e)).strip()[:250]})

    def _api(self):
        return self.env["becda.api"]

    def _run_learn(self):
        self._api().call(self.company_id, "POST", "learn", json.loads(self.payload), timeout=15)
        self.write({"state": "done", "message": False})

    def _run_rollback(self):
        company = self.company_id
        if not self.remote_job_id:
            r = self._api().call(company, "POST", "rollback", json.loads(self.payload), timeout=15)
            self.write({"remote_job_id": r.get("job_id"), "state": "running",
                        "next_try": fields.Datetime.now() + timedelta(seconds=2)})
            return
        r = self._api().call(company, "GET", "jobs/%s" % self.remote_job_id, timeout=15)
        durum = r.get("status")
        if durum == "done":
            self.write({"state": "done", "message": False})
        elif durum == "failed":
            self.write({"state": "failed", "message": (r.get("error") or {}).get("message", "failed")[:250]})
        else:
            self.write({"state": "running", "next_try": fields.Datetime.now() + timedelta(seconds=10)})

    # -- ısınma
    def _warmup_lines(self, job, count_only=False):
        since = fields.Date.context_today(self) - relativedelta(months=job.months)
        dom = [("move_id.move_type", "=", "in_invoice"), ("move_id.state", "=", "posted"),
               ("display_type", "=", "product"), ("company_id", "=", job.company_id.id),
               ("move_id.date", ">=", since), ("account_id", "!=", False)]
        L = self.env["account.move.line"].sudo()
        if count_only:
            return L.search_count(dom)
        return L.search(dom + [("id", ">", job.cursor)], order="id", limit=PARCA)

    def _run_warmup(self):
        t0 = time.monotonic()
        api = self._api()
        cfg = api.get_cfg(self.company_id)
        self.state = "running"
        while time.monotonic() - t0 < BUTCE_SN:
            satirlar = self._warmup_lines(self)
            if not satirlar:
                self.write({"state": "done", "message": False})
                return
            kayitlar, atlanan = [], 0
            for l in satirlar:
                f, kod = api.line_fields(l, cfg), api.line_code(l)
                if f and kod:
                    kayitlar.append({"fields": f, "code": kod, "date": api.line_date(l)})
                else:
                    atlanan += 1
            basarili = 0
            if kayitlar:
                r = api.call(self.company_id, "POST", "learn-batch", {"records": kayitlar}, timeout=60)
                basarili = int(r.get("succeeded", 0))
                atlanan += len(kayitlar) - basarili
            self.write({"cursor": satirlar[-1].id, "attempts": 0,
                        "progress_done": self.progress_done + basarili,
                        "progress_failed": self.progress_failed + atlanan})
            if self.env.context.get("becda_commit"):
                self.env.cr.commit()      # noqa: B012 - ilerleme görünür kalsın
        self.write({"next_try": fields.Datetime.now()})      # bütçe doldu; sıradaki çalışmada devam
