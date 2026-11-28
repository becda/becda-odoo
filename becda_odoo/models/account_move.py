import logging

from odoo import _, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class AccountMove(models.Model):
    _inherit = "account.move"

    def _becda_lines(self):
        return self.filtered(lambda m: m.move_type == "in_invoice").invoice_line_ids.filtered(
            lambda l: l.display_type == "product")

    # ------------------------------------------------------------ düğme
    def action_becda_suggest(self):
        moves = self.filtered(lambda m: m.move_type == "in_invoice" and m.state == "draft")
        if not moves:
            raise UserError(_("Becda suggests account codes for draft vendor bills only."))
        sonuc = moves._becda_lines()._becda_suggest(interactive=False)
        hata = [v for v in sonuc.values() if v.startswith("error:")]
        if not sonuc:
            msg, kind = _("Nothing to suggest. Check that Becda is configured and the lines have a vendor or product."), "warning"
        elif len(hata) == len(sonuc):
            msg, kind = _("Becda could not be reached. You can keep working; no suggestion was made."), "warning"
        else:
            oto = sum(1 for v in sonuc.values() if v == "auto")
            ipucu = sum(1 for v in sonuc.values() if v == "hint")
            msg, kind = _("Becda: %(auto)s filled, %(hint)s suggested.", auto=oto, hint=ipucu), "success"
        return {"type": "ir.actions.client", "tag": "display_notification",
                "params": {"title": "Becda", "message": msg, "type": kind, "sticky": False,
                           "next": {"type": "ir.actions.client", "tag": "reload"}}}

    # ------------------------------------------------------------ onay (post): öğret (action_post -> _post)
    def _post(self, soft=True):
        res = super()._post(soft=soft)       # action_post ve zamanlanmış onay da buradan geçer
        try:
            for company in res.mapped("company_id"):
                moves = res.filtered(lambda m, c=company: m.company_id == c and m.state == "posted")
                yukler = moves._becda_lines()._becda_payloads()
                if yukler:
                    self.env["becda.job"].enqueue_learn(company, list(yukler.values()))
                    for line, y in yukler.items():
                        line.with_context(becda_skip=True).sudo().becda_taught_code = y["payload"]["code"]
        except Exception:      # noqa: BLE001 - öğretme hatası faturanın onaylanmasını asla engellemez
            _logger.warning("Becda learn queueing failed", exc_info=True)
        return res

    # ------------------------------------------------------------ taslağa çekme / iptal: geri al
    def button_draft(self):
        yukler = self._becda_collect_rollback()
        res = super().button_draft()
        self._becda_queue_rollback(yukler)
        return res

    def button_cancel(self):
        yukler = self._becda_collect_rollback()
        res = super().button_cancel()
        self._becda_queue_rollback(yukler)
        return res

    def _becda_collect_rollback(self):
        """Durum değişmeden önce, öğretilmiş satırların yükünü toplar."""
        try:
            api = self.env["becda.api"]
            cikti = []
            for line in self._becda_lines().filtered("becda_taught_code"):
                cfg = api.get_cfg(line.company_id)
                f = api.line_fields(line, cfg)
                if not cfg["configured"] or not f:
                    continue
                cikti.append((line, line.company_id, {
                    "item_id": api.item_id(line),
                    "payload": {"fields": f, "code": line.becda_taught_code, "date": api.line_date(line),
                                "item_id": api.item_id(line)}}))
            return cikti
        except Exception:      # noqa: BLE001
            _logger.warning("Becda rollback collection failed", exc_info=True)
            return []

    def _becda_queue_rollback(self, yukler):
        try:
            for company in {c for _l, c, _y in yukler}:
                self.env["becda.job"].enqueue_rollback(company, [y for _l, c, y in yukler if c == company])
            for line, _c, _y in yukler:
                line.with_context(becda_skip=True).sudo().becda_taught_code = False
        except Exception:      # noqa: BLE001 - taslağa çekmeyi asla engellemez
            _logger.warning("Becda rollback queueing failed", exc_info=True)
