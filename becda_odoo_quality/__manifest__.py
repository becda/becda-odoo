{
    "name": "Becda Quality Suggestions",
    "summary": "Suggests the origin, root causes, severity and responsible of nonconformities, and learns from closed ones. "
               "Works with Odoo Community (no Enterprise license).",
    "description": """
Becda for quality nonconformities
=================================
Suggests four decisions on nonconformities of the OCA Management System module
(mgmtsystem_nonconformity) with the Becda decision service: the origin, the root cause(s),
the severity and the responsible user. No Odoo Enterprise license is needed.

* Fills a field only when it is empty and Becda is sure. Otherwise it shows a suggestion with its confidence and reason.
* Never overwrites a value a person chose.
* Learns the final values when a nonconformity is closed, in the background. A value Becda filled and nobody changed is not taught back.
* Rolls back what was taught when a nonconformity is cancelled, reopened or deleted.
* Only ids are sent (product, product category, equipment, work center, origin, system) and the partner type
  (supplier, customer or internal). No names, e-mails or phone numbers.
* Odoo keeps working when Becda cannot be reached: saving is never blocked.

In Draft, the origin and the responsible can stay empty so that Becda can fill them. They are required when the
nonconformity leaves Draft.

Uses the Becda connection of the "Becda Vendor Bill Account Suggestions" module (becda_odoo).
Requires a Becda account and API key (free 14-day Sandbox at https://becda.com).
Support: support@becda.com
""",
    "version": "18.0.1.0.0",
    "category": "Management System",
    "author": "Becda",
    "website": "https://becda.com",
    "support": "support@becda.com",
    "images": ["static/description/banner.png", "static/description/nonconformity_auto_tab.png"],
    "license": "AGPL-3",
    "depends": ["mgmtsystem_nonconformity", "becda_odoo"],
    "data": [
        "security/ir.model.access.csv",
        "security/becda_quality_security.xml",
        "views/mgmtsystem_nonconformity_views.xml",
        "views/res_config_settings_views.xml",
        "wizard/becda_qnc_warmup_views.xml",
        "views/becda_quality_menus.xml",
    ],
    "installable": True,
    "application": False,
    "auto_install": False,
}
