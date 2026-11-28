import logging

from odoo import _, api, fields, models

from .becda_api import BecdaError

_logger = logging.getLogger(__name__)
EN_COK_OLUSTURMA_ONERISI = 25      # bir create çağrısında en çok bu kadar satıra ağ çağrısı yapılır


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    becda_state = fields.Selection(
        [("auto", "Auto-approved"), ("hint", "Suggestion")], string="Becda", copy=False, readonly=True)
    becda_code = fields.Char("Becda code", copy=False, readonly=True)
    becda_reason = fields.Char("Becda reason", copy=False, readonly=True)
    becda_taught_code = fields.Char(copy=False, readonly=True, help="Account code last taught to Becda for this line.")

    # ------------------------------------------------------------ uygunluk
    def _becda_eligible(self):
        return self.filtered(lambda l: l.move_id.move_type == "in_invoice" and l.display_type == "product"
                             and l.move_id.state == "draft" and l.id)

    # ------------------------------------------------------------ öneri
    def _becda_suggest(self, interactive=True):
        """Her satır için /predict çağırır. Hata sessizce yutulur; Odoo normal çalışır. Dönüş: satır kimliği -> durum."""
        api = self.env["becda.api"]
        sonuc = {}
        for line in self._becda_eligible():
            company = line.company_id
            cfg = api.get_cfg(company)
            if not cfg["configured"]:
                continue
            f = api.line_fields(line, cfg)
            if not f:
                continue
            try:
                r = api.call(company, "POST", "predict", {"fields": f, "item_id": api.item_id(line)},
                             interactive=interactive)
            except BecdaError as e:
                _logger.info("Becda suggestion skipped: %s", e.code)
                sonuc[line.id] = "error:%s" % e.code
                if e.transient:
                    break          # Becda yanıt vermiyorsa kalan satırları da bekletme
                continue
            sonuc[line.id] = line._becda_apply(r)
        return sonuc

    def _becda_apply(self, r):
        self.ensure_one()
        kod = r.get("code")
        vals = {"becda_code": kod or False, "becda_reason": (r.get("reason") or "")[:250] or False}
        hesap = self._becda_find_account(kod) if kod else False
        if kod and r.get("auto_approved") and hesap:
            vals["becda_state"] = "auto"
            if hesap != self.account_id:
                vals["account_id"] = hesap.id
            durum = "auto"
        elif kod:
            vals["becda_state"] = "hint"
            if not hesap:
                vals["becda_reason"] = (_("Code %(code)s is not in this company's chart of accounts. %(why)s",
                                          code=kod, why=r.get("reason", "")))[:250]
            durum = "hint"
        else:
            vals["becda_state"] = False
            durum = "none"
        self.with_context(becda_skip=True).sudo().write(vals)
        return durum

    def _becda_find_account(self, kod):
        A = self.env["account.account"].with_company(self.company_id)
        dom = [("code", "=", kod)]
        dom.append(("company_ids", "in", self.company_id.id) if "company_ids" in A._fields
                   else ("company_id", "=", self.company_id.id))
        return A.search(dom, limit=1)

    # ------------------------------------------------------------ oluşturma
    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        if self.env.context.get("becda_skip") or self.env.context.get("install_mode"):
            return lines
        try:
            api = self.env["becda.api"]
            uygun = lines._becda_eligible().filtered(lambda l: api.get_cfg(l.company_id)["suggest_on_create"])
            if uygun and len(uygun) <= EN_COK_OLUSTURMA_ONERISI:
                uygun._becda_suggest(interactive=True)
        except Exception:      # noqa: BLE001 - öneri hatası satır oluşturmayı asla bozmaz
            _logger.warning("Becda suggestion on create failed", exc_info=True)
        return lines

    # ------------------------------------------------------------ öğretme yükü
    def _becda_payloads(self):
        """Onaylanmış satırlar için /learn yükleri: {satır: {item_id, payload}}."""
        api = self.env["becda.api"]
        cikti = {}
        for line in self.filtered(lambda l: l.move_id.move_type == "in_invoice" and l.display_type == "product"):
            cfg = api.get_cfg(line.company_id)
            if not cfg["configured"]:
                continue
            f, kod = api.line_fields(line, cfg), api.line_code(line)
            if not f or not kod:
                continue
            cikti[line] = {"item_id": api.item_id(line),
                           "payload": {"fields": f, "code": kod, "date": api.line_date(line),
                                       "item_id": api.item_id(line)}}
        return cikti
