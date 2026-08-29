def migrate(cr, version):
    # Slice-type widgets must carry exactly one measure now.
    cr.execute("""
        UPDATE sql_dashboard_widget
        SET config = jsonb_set(config, '{measures}', to_jsonb(ARRAY[config->'measures'->>0]))
        WHERE widget_type IN ('pie', 'doughnut', 'polarArea')
          AND jsonb_array_length(config->'measures') > 1
    """)
    # config.colors changes shape from a positional array to a {name: color} map.
    # Series-chart (bar/line/radar) arrays are remapped onto config.measures by
    # position -- the only ordering that was ever meaningful for them.
    cr.execute("""
        UPDATE sql_dashboard_widget
        SET config = config || jsonb_build_object('colors',
            (SELECT jsonb_object_agg(m, c) FROM (
                SELECT config->'measures'->>i AS m, config->'colors'->i AS c
                FROM generate_series(0, jsonb_array_length(config->'colors') - 1) i
            ) sub))
        WHERE widget_type IN ('bar', 'line', 'radar')
          AND jsonb_typeof(config->'colors') = 'array'
          AND jsonb_array_length(config->'colors') > 0
    """)
    # Slice/point-chart colour arrays were keyed to positions that no longer mean
    # anything (rings/series that shouldn't have existed) -- drop them and let the
    # new per-slice/per-series auto colouring apply instead of migrating garbage.
    cr.execute("""
        UPDATE sql_dashboard_widget
        SET config = config || '{"colors": {}}'::jsonb
        WHERE widget_type IN ('pie', 'doughnut', 'polarArea', 'scatter', 'bubble')
          AND jsonb_typeof(config->'colors') = 'array'
    """)
