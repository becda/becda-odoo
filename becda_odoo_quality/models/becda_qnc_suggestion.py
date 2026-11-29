from odoo import _, api, fields, models
from odoo.exceptions import UserError

KARARLAR = [("origin", "Origin"), ("cause", "Cause"), ("severity", "Severity"), ("user", "Responsible")]


class BecdaQualitySuggestion(models.Model):
    """Bir uygunsuzluk kaydı için Becda'nın bir karar önerisi (karar başına bir satır)."""
    _name = "becda.qnc.suggestion"
    _description = "Becda nonconformity suggestion"
    _order = "nonconformity_id, sequence"

    nonconformity_id = fields.Many2one("mgmtsystem.nonconformity", required=True, ondelete="cascade", index=True)
    company_id = fields.Many2one(related="nonconformity_id.company_id", store=True)
    decision = fields.Selection(KARARLAR, required=True)
    sequence = fields.Integer(compute="_compute_sequence", store=True)
    code = fields.Char("Becda code", readonly=True)
    value_label = fields.Char("Suggestion", compute="_compute_value_label")
    confidence = fields.Float(readonly=True)
    route = fields.Char(readonly=True)
    reason = fields.Char(readonly=True)
    state = fields.Selection([
        ("auto", "Filled by Becda"),
        ("hint", "Please check"),
        ("agree", "Matches"),
        ("applied", "Applied by a person"),
        ("overridden", "Changed by a person"),
    ], readonly=True)
    auto_code = fields.Char(readonly=True, help="The code Becda filled in. A value nobody changed is not taught back.")

    _sql_constraints = [
        ("nonconformity_decision_uniq", "unique(nonconformity_id, decision)", "One suggestion per decision."),
    ]

    @api.depends("decision")
    def _compute_sequence(self):
        sira = {k: i for i, (k, _l) in enumerate(KARARLAR)}
        for s in self:
            s.sequence = sira.get(s.decision, 99)

    @api.depends("code", "decision")
    def _compute_value_label(self):
        for s in self:
            deger = s.nonconformity_id._becda_resolve(s.decision, s.code) if s.code else None
            if deger is None:
                s.value_label = (s.code or "").split(":", 1)[-1] or False
            else:
                s.value_label = deger.display_name

    def action_apply(self):
        """Kişi öneriyi uygular: değer yazılır (çoklu alanda eklenir). Bu bir insan seçimidir; kapanışta öğretilir."""
        for s in self:
            nc = s.nonconformity_id
            if nc.state in ("done", "cancel"):
                raise UserError(_("This nonconformity is closed or cancelled. Reopen it to change its values."))
            deger = nc._becda_resolve(s.decision, s.code)
            if deger is None:
                raise UserError(_("The suggested value is not available in this company."))
            nc.write(nc._becda_write_vals(s.decision, deger))
            s.sudo().write({"state": "applied", "auto_code": False})
        return True
