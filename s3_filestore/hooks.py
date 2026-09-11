def post_init_hook(env):
    env['ir.attachment']._refresh_s3_stats()
