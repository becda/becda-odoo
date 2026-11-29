"""Bakım talebinde dört karar: ekip, sorumlu, öncelik, arıza nedeni.

Kurallar:
  * Becda bir alanı yalnız alan boşken ve Becda eminken (auto_approved) doldurur.
  * Emin değilse yalnız öneri gösterir (güven ve gerekçeyle). Kişinin seçtiği değer asla ezilmez.
  * Talep bitince (bitmiş aşama) son değerler öğretilir; Becda'nın doldurup kimsenin değiştirmediği değer öğretilmez.
  * İptal (arşiv), yeniden açma ve silmede öğretilen geri alınır.
  * Becda'ya ulaşılamazsa kayıt asla engellenmez.
Bir kiracıda dört karar ayrı kalsın diye alanlara "decision" eklenir ve kodlar "team:7" gibi önekli gönderilir;
öneki tutmayan yanıt yok sayılır.
"""
import json
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.becda_odoo.models.becda_api import BecdaError

from .becda_mnt_api import metni_temizle

_logger = logging.getLogger(__name__)
EN_COK_OLUSTURMA_ONERISI = 25
KARAR_SIRASI = ("team", "user", "priority", "cause")
ONCELIKLER = ("1", "2", "3")          # "0" (yıldız yok) boş sayılır
IZLENEN_ALANLAR = {"maintenance_team_id", "user_id", "priority", "becda_failure_cause_id", "equipment_id",
                   "maintenance_type"}


class MaintenanceRequest(models.Model):
    _inherit = "maintenance.request"

    _BECDA_ALAN = {"team": "maintenance_team_id", "user": "user_id", "priority": "priority",
                   "cause": "becda_failure_cause_id"}

    becda_failure_cause_id = fields.Many2one(
        "becda.failure.cause", string="Failure cause", tracking=True, index=True, copy=False,
        domain="['|', ('company_id', '=', False), ('company_id', '=', company_id)]")
    becda_suggestion_ids = fields.One2many("becda.mnt.suggestion", "request_id", string="Becda suggestions",
                                           readonly=True)
    becda_hint_count = fields.Integer("Becda suggestions to check", compute="_compute_becda_counts")
    becda_auto_count = fields.Integer("Filled by Becda", compute="_compute_becda_counts")
    becda_taught = fields.Text(copy=False, readonly=True, groups="base.group_system",
                               help="What was taught to Becda for this request (used to roll it back).")

    @api.depends("becda_suggestion_ids.state")
    def _compute_becda_counts(self):
        for r in self:
            r.becda_hint_count = len(r.becda_suggestion_ids.filtered(lambda s: s.state == "hint"))
            r.becda_auto_count = len(r.becda_suggestion_ids.filtered(lambda s: s.state == "auto"))

    # ------------------------------------------------------------ alanlar ve kodlar
    def _becda_fields(self, cfg):
        """Gönderilecek alanlar. Yalnız kimlikler; yer adı tuzlu özet olarak. Ad, e-posta, telefon asla."""
        self.ensure_one()
        f = {}
        eq = self.equipment_id
        if eq:
            f["equipment"] = str(eq.id)
        if self.category_id:
            f["equipment_category"] = str(self.category_id.id)
        if not f:
            return {}
        if self.maintenance_type:
            f["maintenance_type"] = self.maintenance_type
        if eq and cfg["mnt"]["send_location"] and (eq.location or "").strip():
            f["location"] = self.env["becda.mnt.api"].hash_value(cfg, eq.location)
        if eq and "workcenter_id" in eq._fields and eq.workcenter_id:
            f["work_center"] = str(eq.workcenter_id.id)
        return f

    def _becda_text(self, cfg):
        if not cfg["mnt"]["send_text"]:
            return ""
        return metni_temizle(self.description)

    def _becda_item_id(self, karar):
        return "odoo-mnt-%s-%s" % (self.id, karar)

    def _becda_date(self):
        d = self.close_date or self.request_date or fields.Date.context_today(self)
        return int(d.strftime("%Y%m%d"))

    def _becda_current_code(self, karar):
        self.ensure_one()
        if karar == "team":
            return "team:%s" % self.maintenance_team_id.id if self.maintenance_team_id else False
        if karar == "user":
            return "user:%s" % self.user_id.id if self.user_id else False
        if karar == "priority":
            return "priority:%s" % self.priority if self.priority in ONCELIKLER else False
        if karar == "cause":
            return "cause:%s" % self.becda_failure_cause_id.id if self.becda_failure_cause_id else False
        return False

    def _becda_resolve(self, karar, kod):
        """Becda kodunu bu şirkette geçerli bir değere çevirir; geçersizse None."""
        self.ensure_one()
        onek, _ayir, deger = (kod or "").partition(":")
        if onek != karar or not deger:
            return None
        if karar == "priority":
            return deger if deger in ONCELIKLER else None
        try:
            kimlik = int(deger)
        except ValueError:
            return None
        sirket = self.company_id
        if karar == "team":
            t = self.env["maintenance.team"].browse(kimlik).exists()
            return t if t and (not t.company_id or t.company_id == sirket) else None
        if karar == "user":
            u = self.env["res.users"].sudo().browse(kimlik).exists()
            return u.with_env(self.env) if u and u.active and not u.share and sirket in u.company_ids else None
        if karar == "cause":
            c = self.env["becda.failure.cause"].browse(kimlik).exists()
            return c if c and c.active and (not c.company_id or c.company_id == sirket) else None
        return None

    def _becda_is_empty(self, karar):
        """Alan boş mu? Ekip zorunlu olduğundan, ekipmandan gelmeyen genel varsayılan ekip boş sayılır."""
        self.ensure_one()
        if karar == "team":
            if not self.maintenance_team_id:
                return True
            if self.equipment_id.maintenance_team_id:
                return False
            varsayilan = self.with_company(self.company_id)._get_default_team_id()
            return self.maintenance_team_id.id == varsayilan
        if karar == "user":
            return not self.user_id
        if karar == "priority":
            return self.priority not in ONCELIKLER
        if karar == "cause":
            return not self.becda_failure_cause_id
        return False

    def _becda_decisions(self, cfg):
        return [k for k in KARAR_SIRASI if cfg["mnt"]["decide_" + k]]

    # ------------------------------------------------------------ öneri
    def _becda_eligible(self):
        return self.filtered(lambda r: r.id and not r.stage_id.done and not r.archive)

    def _becda_suggest(self, interactive=True):
        """Her talep ve karar için /predict. Hata sessizce yutulur. Dönüş: {(talep id, karar): durum}."""
        api_ = self.env["becda.mnt.api"]
        sonuc = {}
        for req in self._becda_eligible():
            cfg = api_.get_cfg(req.company_id)
            if not cfg["configured"]:
                continue
            temel = req._becda_fields(cfg)
            if not temel:
                continue
            metin = req._becda_text(cfg)
            dur = False
            for karar in req._becda_decisions(cfg):
                govde = {"fields": dict(temel, decision=karar), "item_id": req._becda_item_id(karar)}
                if metin:
                    govde["text"] = metin
                try:
                    r = api_.call(req.company_id, "POST", "predict", govde, interactive=interactive)
                except BecdaError as e:
                    _logger.info("Becda suggestion skipped: %s", e.code)
                    sonuc[(req.id, karar)] = "error:%s" % e.code
                    if e.transient or e.code in ("bad_url", "redirect", "unauthorized", "invalid_tenant"):
                        dur = True
                        break           # Becda yanıt vermiyorsa ya da ayar yanlışsa kalan kararları bekletme
                    continue
                sonuc[(req.id, karar)] = req._becda_apply(karar, r, cfg)
            if dur:
                break
        return sonuc

    def _becda_apply(self, karar, r, cfg):
        self.ensure_one()
        kod = r.get("code") or False
        Oneri = self.env["becda.mnt.suggestion"].sudo()
        satir = Oneri.search([("request_id", "=", self.id), ("decision", "=", karar)], limit=1)
        deger = self._becda_resolve(karar, kod) if kod else None
        if not kod or (kod.partition(":")[0] != karar):
            if satir and not satir.auto_code:
                satir.unlink()          # öneri yok (ya da başka karara ait kod): eski ipucu kalmasın
            return "none"
        vals = {"code": kod, "confidence": float(r.get("confidence") or 0.0), "route": r.get("route") or False,
                "reason": (r.get("reason") or "")[:250] or False}
        simdiki = self._becda_current_code(karar)
        # Becda'nın daha önce doldurduğu ve kimsenin değiştirmediği değer Becda'nındır: boş sayılır.
        becda_degeri = bool(satir and satir.auto_code and satir.auto_code == simdiki)
        bos = becda_degeri or self._becda_is_empty(karar)
        if r.get("auto_approved") and deger is not None and cfg["mnt"]["auto_fill"] and bos:
            if simdiki != kod:
                self.with_context(becda_skip=True).write(
                    {self._BECDA_ALAN[karar]: deger if karar == "priority" else deger.id})
            vals.update(state="auto", auto_code=kod)
            durum = "auto"
        elif simdiki == kod:
            vals.update(state="auto" if becda_degeri else "agree", auto_code=simdiki if becda_degeri else False)
            durum = "auto" if becda_degeri else "agree"
        else:
            if deger is None:
                vals["reason"] = (_("This value is not available in this company. %s") % (r.get("reason") or ""))[:250]
            elif r.get("auto_approved") and not bos:
                vals["reason"] = (_("A person already chose a value, so Becda did not change it. %s")
                                  % (r.get("reason") or ""))[:250]
            vals.update(state="hint", auto_code=simdiki if becda_degeri else False)
            durum = "hint"
        if satir:
            satir.write(vals)
        else:
            Oneri.create(dict(vals, request_id=self.id, decision=karar))
        return durum

    def action_becda_suggest(self):
        reqs = self._becda_eligible()
        if not reqs:
            raise UserError(_("Becda suggests values for open maintenance requests only."))
        sonuc = reqs._becda_suggest(interactive=False)
        hata = [v for v in sonuc.values() if v.startswith("error:")]
        if not sonuc:
            msg, kind = _("Nothing to suggest. Check that Becda is configured and the request has an equipment."), "warning"
        elif len(hata) == len(sonuc):
            kod = hata[0].split(":", 1)[1]
            if kod == "bad_url":
                msg = _("The Becda address must start with https:// (plain http:// only for localhost).")
            else:
                msg = _("Becda could not be reached (%s). You can keep working; no suggestion was made.", kod)
            kind = "warning"
        else:
            oto = sum(1 for v in sonuc.values() if v == "auto")
            ipucu = sum(1 for v in sonuc.values() if v == "hint")
            msg, kind = _("Becda: %(auto)s filled, %(hint)s to check.", auto=oto, hint=ipucu), "success"
        return {"type": "ir.actions.client", "tag": "display_notification",
                "params": {"title": "Becda", "message": msg, "type": kind, "sticky": False,
                           "next": {"type": "ir.actions.client", "tag": "reload"}}}

    # ------------------------------------------------------------ öğretme yükleri
    def _becda_teach_payloads(self):
        """Bu talebin son değerleri için /learn yükleri: {karar: yük}. Becda'nın doldurup kimsenin değiştirmediği atlanır."""
        self.ensure_one()
        cfg = self.env["becda.mnt.api"].get_cfg(self.company_id)
        if not cfg["configured"]:
            return {}
        temel = self._becda_fields(cfg)
        if not temel:
            return {}
        metin = self._becda_text(cfg)
        oto = {s.decision: s.auto_code for s in self.sudo().becda_suggestion_ids if s.auto_code}
        cikti = {}
        for karar in self._becda_decisions(cfg):
            kod = self._becda_current_code(karar)
            if not kod or oto.get(karar) == kod:
                continue
            y = {"fields": dict(temel, decision=karar), "code": kod, "date": self._becda_date(),
                 "item_id": self._becda_item_id(karar)}
            if metin:
                y["text"] = metin
            cikti[karar] = y
        return cikti

    def _becda_taught_map(self):
        self.ensure_one()
        try:
            return json.loads(self.sudo().becda_taught or "{}")
        except ValueError:
            return {}

    def _becda_sync_teaching(self):
        """Öğretilmiş olanı hedefle eşitler. Hedef: bitmiş (iptal edilmemiş) talepte son değerler, değilse hiçbir şey.
        Değişen karar için eski kayıt geri alınır, yenisi öğretilir. Ağ beklenmez; işler kuyruğa yazılır."""
        Job = self.env["becda.job"]
        for req in self:
            eski = req._becda_taught_map()
            hedef = req._becda_teach_payloads() if (req.stage_id.done and not req.archive) else {}
            geri = [{"item_id": y["item_id"], "payload": y} for k, y in eski.items() if hedef.get(k) != y]
            yeni = [{"item_id": y["item_id"], "payload": y} for k, y in hedef.items() if eski.get(k) != y]
            if geri:
                Job.mnt_enqueue_rollback(req.company_id, geri)
            if yeni:
                Job.mnt_enqueue_learn(req.company_id, yeni)
            if geri or yeni:
                req.with_context(becda_skip=True).sudo().becda_taught = json.dumps(hedef) if hedef else False

    def _becda_collect_rollback(self):
        """Silmeden önce: öğretilmiş kayıtların yükleri (silindikten sonra okunamaz)."""
        cikti = []
        for req in self:
            ogretilen = req._becda_taught_map()
            if ogretilen:
                cikti.append((req.company_id, [{"item_id": y["item_id"], "payload": y} for y in ogretilen.values()]))
        return cikti

    def _becda_safe(self, ad, fn, *a):
        """Becda işi hiçbir hatada kaydı bozmaz: savepoint içinde çalışır, hata günlüğe yazılır."""
        try:
            with self.env.cr.savepoint():
                return fn(*a)
        except Exception:      # noqa: BLE001
            _logger.warning("Becda %s failed", ad, exc_info=True)
            return None

    # ------------------------------------------------------------ yaşam döngüsü
    @api.model_create_multi
    def create(self, vals_list):
        reqs = super().create(vals_list)
        if self.env.context.get("becda_skip") or self.env.context.get("install_mode"):
            return reqs
        reqs._becda_suggest_auto()
        biten = reqs.filtered(lambda r: r.stage_id.done and not r.archive)
        if biten:
            self._becda_safe("learn queueing", biten._becda_sync_teaching)
        return reqs

    def _becda_suggest_auto(self):
        api_ = self.env["becda.mnt.api"]

        def oner():
            acik = self._becda_eligible().filtered(lambda r: api_.get_cfg(r.company_id)["mnt"]["suggest_on_create"])
            if acik and len(acik) <= EN_COK_OLUSTURMA_ONERISI:
                acik._becda_suggest(interactive=True)
        self._becda_safe("suggestion", oner)

    def write(self, vals):
        res = super().write(vals)
        if self.env.context.get("becda_skip"):
            return res
        if set(self._BECDA_ALAN.values()) & set(vals):
            self._becda_safe("override check", self._becda_mark_overridden)
        if "stage_id" in vals or "archive" in vals or (IZLENEN_ALANLAR & set(vals)):
            self._becda_safe("learn or rollback queueing", self._becda_sync_teaching)
        if "equipment_id" in vals or "maintenance_type" in vals:
            self._becda_suggest_auto()
        return res

    def _becda_mark_overridden(self):
        """Kişi Becda'nın doldurduğu değeri değiştirdiyse satır işaretlenir; artık kişinin değeri öğretilir."""
        for req in self:
            for s in req.sudo().becda_suggestion_ids.filtered("auto_code"):
                if req._becda_current_code(s.decision) != s.auto_code:
                    s.write({"state": "overridden", "auto_code": False})

    def unlink(self):
        toplanan = self._becda_safe("rollback collection", self._becda_collect_rollback) or []
        res = super().unlink()
        if toplanan:
            Job = self.env["becda.job"]
            for company, kayitlar in toplanan:
                self._becda_safe("rollback queueing", Job.mnt_enqueue_rollback, company, kayitlar)
        return res
