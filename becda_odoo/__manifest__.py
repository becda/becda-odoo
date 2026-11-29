{
    "name": "Becda Vendor Bill Account Suggestions",
    "summary": "Suggests account codes for vendor bill lines and learns from confirmed bills.",
    "description": """
Becda for Odoo
==============
Suggests the account of vendor bill lines using the Becda decision service.

* Fills in the account and shows an "Auto-approved" badge when Becda is sure; otherwise shows a hint and you decide.
* Learns from the vendor bills you post, in the background.
* Rolls back what was taught when you reset a bill to draft or cancel it.
* Warm-up wizard to teach Becda from your past approved bills.
* Only ids and numbers are sent (vendor tax number optionally as a salted hash), never names or descriptions.
* Odoo keeps working if Becda cannot be reached: posting is never blocked.

Requires a Becda account and API key (free 14-day Sandbox at https://becda.com).
Support: support@becda.com
""",
    "version": "18.0.1.0.1",
    "category": "Accounting/Accounting",
    "author": "Becda",
    "website": "https://becda.com",
    "support": "support@becda.com",
    "images": ["static/description/banner.png", "static/description/bill_auto.png"],
    "license": "LGPL-3",
    "depends": ["account"],
    "data": [
        "security/ir.model.access.csv",
        "data/ir_cron.xml",
        "views/becda_job_views.xml",
        "views/res_config_settings_views.xml",
        "views/account_move_views.xml",
        "wizard/becda_warmup_views.xml",
        "wizard/becda_feedback_views.xml",
        "views/becda_menus.xml",
    ],
    "post_init_hook": "post_init_hook",
    "installable": True,
    "application": False,
    "auto_install": False,
}
