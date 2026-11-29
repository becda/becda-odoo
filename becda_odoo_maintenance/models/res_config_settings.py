from odoo import _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.becda_odoo.models.becda_api import BecdaError

from .becda_mnt_api import EVET_HAYIR, adres_izinli

_G = "base.group_system"


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    becda_mnt_suggest_on_create = fields.Boolean("Suggest when a maintenance request is created", groups=_G)
    becda_mnt_auto_fill = fields.Boolean("Fill empty fields when Becda is sure", groups=_G)
    becda_mnt_decide_team = fields.Boolean("Maintenance team", groups=_G)
    becda_mnt_decide_user = fields.Boolean("Responsible", groups=_G)
    becda_mnt_decide_priority = fields.Boolean("Priority", groups=_G)
    becda_mnt_decide_cause = fields.Boolean("Failure cause", groups=_G)
    becda_mnt_send_location = fields.Boolean("Equipment location (as a salted hash)", groups=_G)
    becda_mnt_send_text = fields.Boolean("Description text", groups=_G)

    @api.model
    def get_values(self):
        res = super().get_values()
        if self.env.user.has_group(_G):
            m = self.env["becda.mnt.api"].get_cfg(self.env.company)["mnt"]
            for a in EVET_HAYIR:
                res["becda_mnt_" + a] = m[a]
        return res

    def set_values(self):
        super().set_values()
        if not self.env.user.has_group(_G):
            return
        self.env["becda.mnt.api"].set_cfg(self.env.company, {a: bool(self["becda_mnt_" + a]) for a in EVET_HAYIR})

    def action_becda_mnt_test(self):
        """Bakım istemcisiyle bağlantıyı sınar (https kuralı ve yönlendirme yasağı dahil; kota harcamaz)."""
        self.ensure_one()
        if not self.env.user.has_group(_G):
            raise UserError(_("Only administrators can change Becda settings."))
        self.set_values()
        cfg = self.env["becda.mnt.api"].get_cfg(self.env.company)
        if not adres_izinli(cfg["base_url"]):
            msg, kind = _("The Becda address must start with https:// (plain http:// only for localhost)."), "danger"
        else:
            try:
                r = self.env["becda.mnt.api"].call(self.env.company, "GET", "whoami")
            except BecdaError as e:
                msg, kind = _("Connection failed: %s", str(e)), "danger"
            else:
                if r.get("read_only"):
                    msg = _("Connected. This key is read-only: suggestions work, but learning is rejected.")
                    kind = "warning"
                else:
                    msg, kind = _("Maintenance suggestions are connected to tenant %s.", r.get("tenant_id")), "success"
        return {"type": "ir.actions.client", "tag": "display_notification",
                "params": {"title": "Becda", "message": msg, "type": kind, "sticky": False}}

    def action_becda_mnt_warmup(self):
        return self.env["ir.actions.act_window"]._for_xml_id("becda_odoo_maintenance.action_becda_mnt_warmup")
