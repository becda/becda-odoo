def post_init_hook(env):
    """Sürümler arası fark: 17'de `numbercall` var (varsayılan 1), 18'de yok."""
    cron = env.ref("becda_odoo.cron_isle", raise_if_not_found=False)
    if cron and "numbercall" in cron._fields:
        cron.numbercall = -1
