def migrate(cr, version):
    cr.execute("SELECT value FROM ir_config_parameter WHERE key = 's3_filestore.sync_thread_count'")
    row = cr.fetchone()
    if row and row[0]:
        concurrency = max(1, min(int(row[0]), 8))
        cr.execute("""
            INSERT INTO ir_config_parameter (key, value)
            VALUES ('s3_filestore.sync_concurrency', %s)
            ON CONFLICT (key) DO NOTHING
        """, [str(concurrency)])
    cr.execute(r"""
        DELETE FROM ir_config_parameter
        WHERE key ~ '^s3_filestore\.sync(_back)?\.slot_(8|9|1[0-5])\.'
    """)
