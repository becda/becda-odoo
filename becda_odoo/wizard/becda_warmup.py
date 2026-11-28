from odoo import _, api, fields, models
from odoo.exceptions import UserError


class BecdaWarmup(models.TransientModel):
    _name = "becda.warmup"
    _description = "Becda warm-up wizard"

    months = fields.Integer("Months of history", default=12, required=True)
    line_count = fields.Integer("Approved bill lines in range", compute="_compute_count")

    @api.depends("months")
    def _compute_count(self):
        Job = self.env["becda.job"]
        for w in self:
            probe = Job.new({"months": max(w.months, 1), "company_id": self.env.company.id})
            w.line_count = Job._warmup_lines(probe, count_only=True)

    def action_start(self):
        self.ensure_one()
        if not 1 <= self.months <= 120:
            raise UserError(_("Choose between 1 and 120 months."))
        cfg = self.env["becda.api"].get_cfg(self.env.company)
        if not cfg["configured"]:
            raise UserError(_("Set the Becda key and tenant in the accounting settings first."))
        job = self.env["becda.job"].enqueue_warmup(self.env.company, self.months)
        return {"type": "ir.actions.act_window", "res_model": "becda.job", "res_id": job.id,
                "view_mode": "form", "target": "current", "name": _("Warm-up progress")}
