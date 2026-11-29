from odoo import _, api, fields, models
from odoo.exceptions import UserError


class BecdaQualityWarmup(models.TransientModel):
    _name = "becda.qnc.warmup"
    _description = "Becda quality warm-up wizard"

    months = fields.Integer("Months of history", default=12, required=True)
    record_count = fields.Integer("Closed nonconformities in range", compute="_compute_count")

    @api.depends("months")
    def _compute_count(self):
        Job = self.env["becda.job"]
        for w in self:
            probe = Job.new({"months": max(w.months, 1), "company_id": self.env.company.id})
            w.record_count = Job._qnc_warmup_records(probe, count_only=True)

    def action_start(self):
        self.ensure_one()
        u = self.env.user
        if not (u.has_group("mgmtsystem.group_mgmtsystem_manager") or u.has_group("base.group_system")):
            raise UserError(_("Only management system managers and administrators can start a warm-up."))
        if not 1 <= self.months <= 120:
            raise UserError(_("Choose between 1 and 120 months."))
        cfg = self.env["becda.qnc.api"].get_cfg(self.env.company)
        if not cfg["configured"]:
            raise UserError(_("Set the Becda key and tenant in Settings > Becda first."))
        job = self.env["becda.job"].qnc_enqueue_warmup(self.env.company, self.months)
        return {"type": "ir.actions.act_window", "res_model": "becda.job", "res_id": job.id,
                "view_mode": "form", "target": "current", "name": _("Warm-up progress")}
