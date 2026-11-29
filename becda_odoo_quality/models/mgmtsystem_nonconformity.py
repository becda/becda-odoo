"""Uygunsuzluk kaydında (OCA mgmtsystem_nonconformity) dört karar: köken, neden, önem derecesi, sorumlu.

Kurallar (bakım eklentisiyle aynı):
  * Becda bir alanı yalnız alan boşken ve Becda eminken (auto_approved) doldurur.
  * Emin değilse yalnız öneri gösterir (güven ve gerekçeyle). Kişinin seçtiği değer asla ezilmez.
  * Kayıt kapanınca (aşama durumu "done") son değerler öğretilir; Becda'nın doldurup kimsenin değiştirmediği değer
    öğretilmez.
  * İptal, yeniden açma ve silmede öğretilen geri alınır.
  * Becda'ya ulaşılamazsa kayıt asla engellenmez.
Bir kiracıda dört karar ayrı kalsın diye alanlara "decision" eklenir ve kodlar "cause:7" gibi önekli gönderilir;
öneki tutmayan yanıt yok sayılır.

Neden ve köken çoklu alandır (Many2many): Becda tek değer önerir; doldururken alan boşsa o değer yazılır, Apply ise
değeri ekler. Kapanışta her neden ve her köken ayrı bir kayıt olarak öğretilir.

OCA modülünde sorumlu ve köken zorunludur. Becda'nın bunları doldurabilmesi için Taslak aşamasında boş kalabilirler;
Taslaktan çıkarken (iptal hariç) zorunludurlar.
"""
import json
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from odoo.addons.becda_odoo.models.becda_api import BecdaError

from .becda_qnc_api import metni_temizle

_logger = logging.getLogger(__name__)
EN_COK_OLUSTURMA_ONERISI = 25
KARAR_SIRASI = ("origin", "cause", "severity", "user")   # köken önce: öbür kararların girdisidir
COKLU = {"cause": "cause_ids", "origin": "origin_ids"}
TEKLI = {"severity": "severity_id", "user": "responsible_user_id"}
MODELLER = {"cause": "mgmtsystem.nonconformity.cause", "origin": "mgmtsystem.nonconformity.origin",
            "severity": "mgmtsystem.nonconformity.severity", "user": "res.users"}
# Varsa kullanılan girdi alanları (OCA ek modülleri: _product, _maintenance_equipment, _mrp).
GIRDI_ALANLARI = ("product_id", "equipment_id", "workcenter_id", "partner_id", "origin_ids", "system_id")
KAPALI_DURUMLAR = ("done", "cancel")


class MgmtsystemNonconformity(models.Model):
    _inherit = "mgmtsystem.nonconformity"

    _BECDA_ALAN = dict(COKLU, **TEKLI)

    # Taslakta boş kalabilsin (Becda doldurabilsin); Taslaktan çıkarken _check_becda_required denetler.
    responsible_user_id = fields.Many2one(required=False)
    origin_ids = fields.Many2many(required=False)

    becda_suggestion_ids = fields.One2many("becda.qnc.suggestion", "nonconformity_id", string="Becda suggestions",
                                           readonly=True)
    becda_hint_count = fields.Integer("Becda suggestions to check", compute="_compute_becda_counts")
    becda_auto_count = fields.Integer("Filled by Becda", compute="_compute_becda_counts")
    becda_taught = fields.Text(copy=False, readonly=True, groups="base.group_system",
                               help="What was taught to Becda for this nonconformity (used to roll it back).")

    @api.depends("becda_suggestion_ids.state")
    def _compute_becda_counts(self):
        for r in self:
            r.becda_hint_count = len(r.becda_suggestion_ids.filtered(lambda s: s.state == "hint"))
            r.becda_auto_count = len(r.becda_suggestion_ids.filtered(lambda s: s.state == "auto"))

    @api.constrains("stage_id", "responsible_user_id", "origin_ids")
    def _check_becda_required(self):
        for nc in self:
            if nc.state and nc.state not in ("draft", "cancel") and not (nc.responsible_user_id and nc.origin_ids):
                raise ValidationError(_("Set the responsible and the origin before the nonconformity leaves Draft."))

    # ------------------------------------------------------------ alanlar ve kodlar
    def _becda_partner_type(self):
        """Yalnız tür gönderilir, ad asla: internal, supplier, customer, customer_and_supplier, other."""
        p = self.partner_id.commercial_partner_id
        if not p:
            return False
        if self.env["res.company"].sudo().search_count([("partner_id", "=", p.id)]):
            return "internal"
        tedarikci = "supplier_rank" in p._fields and p.supplier_rank > 0
        musteri = "customer_rank" in p._fields and p.customer_rank > 0
        if tedarikci and musteri:
            return "customer_and_supplier"
        if tedarikci:
            return "supplier"
        if musteri:
            return "customer"
        return "other"

    def _becda_fields(self, cfg):
        """Gönderilecek alanlar. Yalnız kimlikler ve iş ortağı türü. Ad, e-posta, telefon asla."""
        self.ensure_one()
        f = {}
        if "product_id" in self._fields and self.product_id:
            f["product"] = str(self.product_id.id)
            if self.product_id.categ_id:
                f["product_category"] = str(self.product_id.categ_id.id)
        if "equipment_id" in self._fields and self.equipment_id:
            f["equipment"] = str(self.equipment_id.id)
            if self.equipment_id.category_id:
                f["equipment_category"] = str(self.equipment_id.category_id.id)
        if "workcenter_id" in self._fields and self.workcenter_id:
            f["work_center"] = str(self.workcenter_id.id)
        tur = self._becda_partner_type()
        if tur:
            f["partner_type"] = tur
        if self.origin_ids:
            f["origin"] = "+".join(str(i) for i in sorted(self.origin_ids.ids))
        if self.system_id:
            f["system"] = str(self.system_id.id)
        return f

    def _becda_fields_for(self, temel, karar):
        """Bir karar için alanlar. Köken kararında kökenin kendisi girdi olarak gönderilmez."""
        f = dict(temel)
        if karar == "origin":
            f.pop("origin", None)
        if not f:
            return None
        f["decision"] = karar
        return f

    def _becda_text(self, cfg):
        if not cfg["qnc"]["send_text"]:
            return ""
        return metni_temizle(self.description)

    def _becda_item_id(self, yuva):
        return "odoo-qnc-%s-%s" % (self.id, yuva)

    def _becda_date(self):
        d = self.closing_date or self.create_date or fields.Datetime.now()
        return int(d.strftime("%Y%m%d"))

    def _becda_current_codes(self, karar):
        """Alandaki değerlerin Becda kodları (çoklu alanda birden çok)."""
        self.ensure_one()
        kayitlar = self[self._BECDA_ALAN[karar]]
        return ["%s:%s" % (karar, i) for i in sorted(kayitlar.ids)]

    def _becda_resolve(self, karar, kod):
        """Becda kodunu bu şirkette geçerli bir değere çevirir; geçersizse None."""
        self.ensure_one()
        onek, _ayir, deger = (kod or "").partition(":")
        if onek != karar or not deger or karar not in MODELLER:
            return None
        try:
            kimlik = int(deger)
        except ValueError:
            return None
        if karar == "user":
            u = self.env["res.users"].sudo().browse(kimlik).exists()
            sirket = self.company_id or self.env.company
            return u.with_env(self.env) if u and u.active and not u.share and sirket in u.company_ids else None
        k = self.env[MODELLER[karar]].browse(kimlik).exists()
        if not k or ("active" in k._fields and not k.active):
            return None
        return k

    def _becda_write_vals(self, karar, deger, replace=False):
        alan = self._BECDA_ALAN[karar]
        if karar in COKLU:
            return {alan: [(6, 0, [deger.id])] if replace else [(4, deger.id)]}
        return {alan: deger.id}

    def _becda_is_empty(self, karar):
        self.ensure_one()
        return not self[self._BECDA_ALAN[karar]]

    def _becda_decisions(self, cfg):
        return [k for k in KARAR_SIRASI if cfg["qnc"]["decide_" + k]]

    # ------------------------------------------------------------ öneri
    def _becda_eligible(self):
        return self.filtered(lambda r: r.id and r.state not in KAPALI_DURUMLAR)

    def _becda_suggest(self, interactive=True):
        """Her kayıt ve karar için /predict. Hata sessizce yutulur. Dönüş: {(kayıt id, karar): durum}."""
        api_ = self.env["becda.qnc.api"]
        sonuc = {}
        for nc in self._becda_eligible():
            cfg = api_.get_cfg(nc.company_id or self.env.company)
            if not cfg["configured"]:
                continue
            temel = nc._becda_fields(cfg)
            if not temel:
                continue
            metin = nc._becda_text(cfg)
            dur = False
            for karar in nc._becda_decisions(cfg):
                alanlar = nc._becda_fields_for(temel, karar)
                if not alanlar:
                    continue
                govde = {"fields": alanlar, "item_id": nc._becda_item_id(karar)}
                if metin:
                    govde["text"] = metin
                try:
                    r = api_.call(nc.company_id or self.env.company, "POST", "predict", govde, interactive=interactive)
                except BecdaError as e:
                    _logger.info("Becda suggestion skipped: %s", e.code)
                    sonuc[(nc.id, karar)] = "error:%s" % e.code
                    if e.transient or e.code in ("bad_url", "redirect", "unauthorized", "invalid_tenant"):
                        dur = True
                        break           # Becda yanıt vermiyorsa ya da ayar yanlışsa kalan kararları bekletme
                    continue
                sonuc[(nc.id, karar)] = nc._becda_apply(karar, r, cfg)
                if karar == "origin" and sonuc[(nc.id, karar)] == "auto":
                    temel = nc._becda_fields(cfg)       # Becda kökeni doldurdu: öbür kararlar onu görsün
            if dur:
                break
        return sonuc

    def _becda_apply(self, karar, r, cfg):
        self.ensure_one()
        kod = r.get("code") or False
        Oneri = self.env["becda.qnc.suggestion"].sudo()
        satir = Oneri.search([("nonconformity_id", "=", self.id), ("decision", "=", karar)], limit=1)
        deger = self._becda_resolve(karar, kod) if kod else None
        if not kod or (kod.partition(":")[0] != karar):
            if satir and not satir.auto_code:
                satir.unlink()          # öneri yok (ya da başka karara ait kod): eski ipucu kalmasın
            return "none"
        vals = {"code": kod, "confidence": float(r.get("confidence") or 0.0), "route": r.get("route") or False,
                "reason": (r.get("reason") or "")[:250] or False}
        simdiki = self._becda_current_codes(karar)
        # Becda'nın daha önce doldurduğu ve kimsenin değiştirmediği değer Becda'nındır: boş sayılır.
        becda_degeri = bool(satir and satir.auto_code and simdiki == [satir.auto_code])
        # Çoklu alanda kişi bir değer eklemiş olabilir: Becda'nın değeri duruyorsa yine öğretilmez.
        becda_kalan = satir.auto_code if satir and satir.auto_code in simdiki else False
        bos = becda_degeri or self._becda_is_empty(karar)
        if r.get("auto_approved") and deger is not None and cfg["qnc"]["auto_fill"] and bos:
            if simdiki != [kod]:
                self.with_context(becda_skip=True).write(self._becda_write_vals(karar, deger, replace=True))
            vals.update(state="auto", auto_code=kod)
            durum = "auto"
        elif kod in simdiki:
            durum = "auto" if becda_kalan == kod else "agree"
            vals.update(state=durum, auto_code=becda_kalan)
        else:
            if deger is None:
                vals["reason"] = (_("This value is not available in this company. %s") % (r.get("reason") or ""))[:250]
            elif r.get("auto_approved") and not bos:
                vals["reason"] = (_("A person already chose a value, so Becda did not change it. %s")
                                  % (r.get("reason") or ""))[:250]
            vals.update(state="hint", auto_code=becda_kalan)
            durum = "hint"
        if satir:
            satir.write(vals)
        else:
            Oneri.create(dict(vals, nonconformity_id=self.id, decision=karar))
        return durum

    def action_becda_suggest(self):
        ncs = self._becda_eligible()
        if not ncs:
            raise UserError(_("Becda suggests values for open nonconformities only."))
        sonuc = ncs._becda_suggest(interactive=False)
        hata = [v for v in sonuc.values() if v.startswith("error:")]
        if not sonuc:
            msg, kind = _("Nothing to suggest. Check that Becda is configured in Settings > Becda."), "warning"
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
        """Son değerler için /learn yükleri: {yuva: yük}. Yuva tekli kararda karar adı, çoklu kararda "cause-7".
        Becda'nın doldurup kimsenin değiştirmediği değer atlanır."""
        self.ensure_one()
        cfg = self.env["becda.qnc.api"].get_cfg(self.company_id or self.env.company)
        if not cfg["configured"]:
            return {}
        temel = self._becda_fields(cfg)
        if not temel:
            return {}
        metin = self._becda_text(cfg)
        oto = {s.decision: s.auto_code for s in self.sudo().becda_suggestion_ids if s.auto_code}
        cikti = {}
        for karar in self._becda_decisions(cfg):
            alanlar = self._becda_fields_for(temel, karar)
            if not alanlar:
                continue
            for kod in self._becda_current_codes(karar):
                if oto.get(karar) == kod:
                    continue
                yuva = "%s-%s" % (karar, kod.split(":", 1)[1]) if karar in COKLU else karar
                y = {"fields": alanlar, "code": kod, "date": self._becda_date(), "item_id": self._becda_item_id(yuva)}
                if metin:
                    y["text"] = metin
                cikti[yuva] = y
        return cikti

    def _becda_taught_map(self):
        self.ensure_one()
        try:
            return json.loads(self.sudo().becda_taught or "{}")
        except ValueError:
            return {}

    def _becda_sync_teaching(self):
        """Öğretilmiş olanı hedefle eşitler. Hedef: kapalı (iptal edilmemiş) kayıtta son değerler, değilse hiçbir şey.
        Değişen yuva için eski kayıt geri alınır, yenisi öğretilir. Ağ beklenmez; işler kuyruğa yazılır."""
        Job = self.env["becda.job"]
        for nc in self:
            sirket = nc.company_id or self.env.company
            eski = nc._becda_taught_map()
            hedef = nc._becda_teach_payloads() if nc.state == "done" else {}
            geri = [{"item_id": y["item_id"], "payload": y} for k, y in eski.items() if hedef.get(k) != y]
            yeni = [{"item_id": y["item_id"], "payload": y} for k, y in hedef.items() if eski.get(k) != y]
            if geri:
                Job.qnc_enqueue_rollback(sirket, geri)
            if yeni:
                Job.qnc_enqueue_learn(sirket, yeni)
            if geri or yeni:
                nc.with_context(becda_skip=True).sudo().becda_taught = json.dumps(hedef) if hedef else False

    def _becda_collect_rollback(self):
        """Silmeden önce: öğretilmiş kayıtların yükleri (silindikten sonra okunamaz)."""
        cikti = []
        for nc in self:
            ogretilen = nc._becda_taught_map()
            if ogretilen:
                cikti.append((nc.company_id or self.env.company,
                              [{"item_id": y["item_id"], "payload": y} for y in ogretilen.values()]))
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
        ncs = super().create(vals_list)
        if self.env.context.get("becda_skip") or self.env.context.get("install_mode"):
            return ncs
        ncs._becda_suggest_auto()
        biten = ncs.filtered(lambda r: r.state == "done")
        if biten:
            self._becda_safe("learn queueing", biten._becda_sync_teaching)
        return ncs

    def _becda_suggest_auto(self):
        api_ = self.env["becda.qnc.api"]

        def oner():
            acik = self._becda_eligible().filtered(
                lambda r: api_.get_cfg(r.company_id or self.env.company)["qnc"]["suggest_on_create"])
            if acik and len(acik) <= EN_COK_OLUSTURMA_ONERISI:
                acik._becda_suggest(interactive=True)
        self._becda_safe("suggestion", oner)

    def write(self, vals):
        onceki = {nc.id: nc.state for nc in self} if "stage_id" in vals else {}
        res = super().write(vals)
        if self.env.context.get("becda_skip"):
            return res
        if set(self._BECDA_ALAN.values()) & set(vals):
            self._becda_safe("override check", self._becda_mark_overridden)
        izlenen = set(self._BECDA_ALAN.values()) | set(GIRDI_ALANLARI) | {"description"}
        if "stage_id" in vals or (izlenen & set(vals)):
            self._becda_safe("learn or rollback queueing", self._becda_sync_teaching)
        girdi_degisti = bool(set(GIRDI_ALANLARI) & set(vals))
        analize_gecen = self.filtered(lambda r: r.state == "analysis" and onceki.get(r.id) != "analysis")
        if girdi_degisti:
            self._becda_suggest_auto()
        elif analize_gecen:
            analize_gecen._becda_suggest_auto()      # neden ve önem bu aşamada konuşulur: yeniden sor
        return res

    def _becda_mark_overridden(self):
        """Kişi Becda'nın doldurduğu değeri çıkardıysa satır işaretlenir; artık kişinin değeri öğretilir."""
        for nc in self:
            for s in nc.sudo().becda_suggestion_ids.filtered("auto_code"):
                if s.auto_code not in nc._becda_current_codes(s.decision):
                    s.write({"state": "overridden", "auto_code": False})

    def unlink(self):
        toplanan = self._becda_safe("rollback collection", self._becda_collect_rollback) or []
        res = super().unlink()
        if toplanan:
            Job = self.env["becda.job"]
            for company, kayitlar in toplanan:
                self._becda_safe("rollback queueing", Job.qnc_enqueue_rollback, company, kayitlar)
        return res
