def migrate(cr, version):
    # The cron used to ship inactive and the upgrade keeps the stored 'active' flag.
    cr.execute("""
        UPDATE ir_cron SET active = TRUE
         WHERE id IN (SELECT res_id FROM ir_model_data
                       WHERE module = 'automechanika_scraper'
                         AND name = 'ir_cron_automechanika_scraper_run'
                         AND model = 'ir.cron')
    """)
