from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .becda_api import BecdaError, VARSAYILAN_ADRES

_G = "base.group_system"
_AYARLAR = ["enabled", "base_url", "tenant", "api_key", "salt", "timeout", "hash_vat", "send_vat", "send_product",
            "send_category", "send_uom", "send_taxes", "send_analytic", "suggest_on_create"]


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    becda_enabled = fields.Boolean("Becda suggestions", groups=_G)
    becda_base_url = fields.Char("Becda address", groups=_G)
    becda_tenant = fields.Char("Tenant ID", groups=_G)
    becda_api_key = fields.Char("API key", groups=_G)
    becda_salt = fields.Char("Hash salt", groups=_G)
    becda_timeout = fields.Float("Timeout (seconds)", groups=_G)
    becda_hash_vat = fields.Boolean("Send the vendor tax number as a salted hash", groups=_G)
    becda_send_vat = fields.Boolean("Vendor (tax number)", groups=_G)
    becda_send_product = fields.Boolean("Product", groups=_G)
    becda_send_category = fields.Boolean("Product category", groups=_G)
    becda_send_uom = fields.Boolean("Unit of measure", groups=_G)
    becda_send_taxes = fields.Boolean("Taxes", groups=_G)
    becda_send_analytic = fields.Boolean("Analytic account", groups=_G)
    becda_suggest_on_create = fields.Boolean("Suggest when a bill line is created", groups=_G)

    @api.model
    def get_values(self):
        res = super().get_values()
        if self.env.user.has_group(_G):
            cfg = self.env["becda.api"].get_cfg(self.env.company)
            for a in _AYARLAR:
                res["becda_" + a] = cfg[a]
        return res

    def set_values(self):
        super().set_values()
        if not self.env.user.has_group(_G):
            return
        api_ = self.env["becda.api"]
        deger = {a: self["becda_" + a] for a in _AYARLAR}
        deger["base_url"] = (deger["base_url"] or VARSAYILAN_ADRES).strip()
        deger["tenant"] = (deger["tenant"] or "").strip()
        deger["api_key"] = (deger["api_key"] or "").strip()
        if deger["hash_vat"] and not (deger["salt"] or "").strip():
            deger["salt"] = api_.new_salt()
        deger["timeout"] = deger["timeout"] or 5.0
        api_.set_cfg(self.env.company, deger)

    def action_becda_test(self):
        """Bağlantıyı ve anahtarın yetkisini sınar (kota harcamaz)."""
        self.ensure_one()
        if not self.env.user.has_group(_G):
            raise UserError(_("Only administrators can change Becda settings."))
        self.set_values()
        try:
            r = self.env["becda.api"].call(self.env.company, "GET", "whoami")
        except BecdaError as e:
            msg = _("Connection failed: %s", str(e))
            kind = "danger"
        else:
            if r.get("read_only"):
                msg = _("Connected. This key is read-only: suggestions work, but learning is rejected.")
                kind = "warning"
            else:
                msg = _("Connected to tenant %s.", r.get("tenant_id"))
                kind = "success"
        return {"type": "ir.actions.client", "tag": "display_notification",
                "params": {"title": "Becda", "message": msg, "type": kind, "sticky": False}}

    def action_becda_warmup(self):
        return self.env["ir.actions.act_window"]._for_xml_id("becda_odoo.action_becda_warmup")
