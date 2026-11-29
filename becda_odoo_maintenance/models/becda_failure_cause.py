from odoo import fields, models


class BecdaFailureCause(models.Model):
    """Arıza nedeni listesi. Community bakım modülünde böyle bir alan yok."""
    _name = "becda.failure.cause"
    _description = "Failure cause"
    _order = "sequence, name"

    name = fields.Char(required=True, translate=True)
    code = fields.Char(help="Optional short code, for example from ISO 14224.")
    description = fields.Text()
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one("res.company", help="Leave empty to use this cause in all companies.")

    _sql_constraints = [
        ("code_company_uniq", "unique(code, company_id)", "The failure cause code must be unique per company."),
    ]
