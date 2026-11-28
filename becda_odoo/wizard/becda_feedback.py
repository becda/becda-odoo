from odoo import _, fields, models
from odoo.exceptions import UserError

from ..models.becda_api import BecdaError


class BecdaFeedback(models.TransientModel):
    _name = "becda.feedback"
    _description = "Becda feedback"

    kind = fields.Selection([("bug", "Bug report"), ("feature", "Feature request"), ("accuracy", "Suggestion accuracy")],
                            string="Type", required=True, default="accuracy")
    text = fields.Text("Your note", required=True)
    line_id = fields.Many2one("account.move.line", string="Bill line (optional)")

    def action_send(self):
        self.ensure_one()
        text = (self.text or "").strip()
        if not text:
            raise UserError(_("Write a short note first."))
        api = self.env["becda.api"]
        body = {"type": self.kind, "text": text[:2000]}
        if self.line_id:
            body["item_id"] = api.item_id(self.line_id)
        try:
            api.call(self.env.company, "POST", "feedback", body, timeout=10)
        except BecdaError as e:
            raise UserError(_("Your note could not be sent: %s", str(e))) from None
        return {"type": "ir.actions.client", "tag": "display_notification",
                "params": {"title": "Becda", "message": _("Thank you. Your note was sent."),
                           "type": "success", "sticky": False, "next": {"type": "ir.actions.act_window_close"}}}
