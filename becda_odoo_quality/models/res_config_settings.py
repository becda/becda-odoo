from odoo import _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.becda_odoo.models.becda_api import BecdaError

from .becda_qnc_api import EVET_HAYIR, adres_izinli

_G = "base.group_system"


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    becda_qnc_suggest_on_create = fields.Boolean("Suggest when a nonconformity is created", groups=_G)
    becda_qnc_auto_fill = fields.Boolean("Fill empty fields when Becda is sure", groups=_G)
    becda_qnc_decide_origin = fields.Boolean("Origin", groups=_G)
    becda_qnc_decide_cause = fields.Boolean("Cause", groups=_G)
    becda_qnc_decide_severity = fields.Boolean("Severity", groups=_G)
    becda_qnc_decide_user = fields.Boolean("Responsible", groups=_G)
    becda_qnc_send_text = fields.Boolean("Description text", groups=_G)

    @api.model
    def get_values(self):
        res = super().get_values()
        if self.env.user.has_group(_G):
            m = self.env["becda.qnc.api"].get_cfg(self.env.company)["qnc"]
            for a in EVET_HAYIR:
                res["becda_qnc_" + a] = m[a]
        return res

    def set_values(self):
        super().set_values()
        if not self.env.user.has_group(_G):
            return
        self.env["becda.qnc.api"].set_cfg(self.env.company, {a: bool(self["becda_qnc_" + a]) for a in EVET_HAYIR})

    def action_becda_qnc_test(self):
        """Kalite istemcisiyle bağlantıyı sınar (https kuralı ve yönlendirme yasağı dahil; kota harcamaz)."""
        self.ensure_one()
        if not self.env.user.has_group(_G):
            raise UserError(_("Only administrators can change Becda settings."))
        self.set_values()
        cfg = self.env["becda.qnc.api"].get_cfg(self.env.company)
        if not adres_izinli(cfg["base_url"]):
            msg, kind = _("The Becda address must start with https:// (plain http:// only for localhost)."), "danger"
        else:
            try:
                r = self.env["becda.qnc.api"].call(self.env.company, "GET", "whoami")
            except BecdaError as e:
                msg, kind = _("Connection failed: %s", str(e)), "danger"
            else:
                if r.get("read_only"):
                    msg = _("Connected. This key is read-only: suggestions work, but learning is rejected.")
                    kind = "warning"
                else:
                    msg, kind = _("Quality suggestions are connected to tenant %s.", r.get("tenant_id")), "success"
        return {"type": "ir.actions.client", "tag": "display_notification",
                "params": {"title": "Becda", "message": msg, "type": kind, "sticky": False}}

    def action_becda_qnc_warmup(self):
        return self.env["ir.actions.act_window"]._for_xml_id("becda_odoo_quality.action_becda_qnc_warmup")
