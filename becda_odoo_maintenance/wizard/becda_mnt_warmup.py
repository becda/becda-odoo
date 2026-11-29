from odoo import _, api, fields, models
from odoo.exceptions import UserError


class BecdaMaintenanceWarmup(models.TransientModel):
    _name = "becda.mnt.warmup"
    _description = "Becda maintenance warm-up wizard"

    months = fields.Integer("Months of history", default=12, required=True)
    request_count = fields.Integer("Done requests in range", compute="_compute_count")

    @api.depends("months")
    def _compute_count(self):
        Job = self.env["becda.job"]
        for w in self:
            probe = Job.new({"months": max(w.months, 1), "company_id": self.env.company.id})
            w.request_count = Job._mnt_warmup_requests(probe, count_only=True)

    def action_start(self):
        self.ensure_one()
        if not self.env.user.has_group("maintenance.group_equipment_manager"):
            raise UserError(_("Only maintenance managers can start a warm-up."))
        if not 1 <= self.months <= 120:
            raise UserError(_("Choose between 1 and 120 months."))
        cfg = self.env["becda.mnt.api"].get_cfg(self.env.company)
        if not cfg["configured"]:
            raise UserError(_("Set the Becda key and tenant in Settings > Becda first."))
        job = self.env["becda.job"].mnt_enqueue_warmup(self.env.company, self.months)
        return {"type": "ir.actions.act_window", "res_model": "becda.job", "res_id": job.id,
                "view_mode": "form", "target": "current", "name": _("Warm-up progress")}
