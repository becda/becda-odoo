{
    "name": "Becda Maintenance Suggestions",
    "summary": "Suggests the team, responsible, priority and failure cause of maintenance requests, and learns from closed requests.",
    "description": """
Becda for Odoo Maintenance
==========================
Suggests four decisions on maintenance requests with the Becda decision service:
the maintenance team, the responsible technician, the priority and a failure cause.

* Fills a field only when it is empty and Becda is sure. Otherwise it shows a suggestion with its confidence and reason.
* Never overwrites a value a person chose.
* Learns the final values when a request is done, in the background. A value Becda filled and nobody changed is not taught back.
* Rolls back what was taught when a request is cancelled, reopened or deleted.
* Adds a small failure cause list (Community has no failure cause field).
* Only ids are sent (equipment, category, type; location as a salted hash). No names, e-mails or phone numbers.
* Odoo keeps working when Becda cannot be reached: saving is never blocked.

Uses the Becda connection of the "Becda Vendor Bill Account Suggestions" module (becda_odoo).
Requires a Becda account and API key (free 14-day Sandbox at https://becda.com).
Support: support@becda.com
""",
    "version": "18.0.1.0.0",
    "category": "Manufacturing/Maintenance",
    "author": "Becda",
    "website": "https://becda.com",
    "support": "support@becda.com",
    "images": ["static/description/banner.png", "static/description/request_auto.png"],
    "license": "LGPL-3",
    "depends": ["maintenance", "becda_odoo"],
    "data": [
        "security/ir.model.access.csv",
        "security/becda_maintenance_security.xml",
        "data/becda_failure_cause_data.xml",
        "views/becda_failure_cause_views.xml",
        "views/maintenance_request_views.xml",
        "views/res_config_settings_views.xml",
        "wizard/becda_mnt_warmup_views.xml",
        "views/becda_maintenance_menus.xml",
    ],
    "installable": True,
    "application": False,
    "auto_install": False,
}
