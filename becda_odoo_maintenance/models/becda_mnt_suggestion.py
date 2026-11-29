from odoo import _, api, fields, models
from odoo.exceptions import UserError

KARARLAR = [("team", "Team"), ("user", "Responsible"), ("priority", "Priority"), ("cause", "Failure cause")]


class BecdaMaintenanceSuggestion(models.Model):
    """Bir bakım talebi için Becda'nın bir karar önerisi (karar başına bir satır)."""
    _name = "becda.mnt.suggestion"
    _description = "Becda maintenance suggestion"
    _order = "request_id, sequence"

    request_id = fields.Many2one("maintenance.request", required=True, ondelete="cascade", index=True)
    company_id = fields.Many2one(related="request_id.company_id", store=True)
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
        ("request_decision_uniq", "unique(request_id, decision)", "One suggestion per decision."),
    ]

    @api.depends("decision")
    def _compute_sequence(self):
        sira = {k: i for i, (k, _l) in enumerate(KARARLAR)}
        for s in self:
            s.sequence = sira.get(s.decision, 99)

    @api.depends("code", "decision")
    def _compute_value_label(self):
        for s in self:
            deger = s.request_id._becda_resolve(s.decision, s.code) if s.code else None
            if deger is None:
                s.value_label = (s.code or "").split(":", 1)[-1] or False
            elif s.decision == "priority":
                s.value_label = dict(s.request_id._fields["priority"].selection).get(deger, deger)
            else:
                s.value_label = deger.display_name

    def action_apply(self):
        """Kişi öneriyi uygular: alan yazılır; bu bir insan seçimi sayılır ve kapanışta öğretilir."""
        for s in self:
            req = s.request_id
            if req.stage_id.done or req.archive:
                raise UserError(_("This request is closed. Reopen it to change its values."))
            deger = req._becda_resolve(s.decision, s.code)
            if deger is None:
                raise UserError(_("The suggested value is not available in this company."))
            req.write({req._BECDA_ALAN[s.decision]: deger if s.decision == "priority" else deger.id})
            s.sudo().write({"state": "applied", "auto_code": False})
        return True
