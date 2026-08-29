def migrate(cr, version):
    cr.execute("""
        UPDATE sql_dashboard_widget
        SET widget_type = 'bar',
            config = config || '{"horizontal": true}'::jsonb
        WHERE widget_type = 'd3_hbar'
    """)
    cr.execute("UPDATE sql_dashboard_widget SET widget_type = 'bar' WHERE widget_type = 'd3_bar'")
    cr.execute("UPDATE sql_dashboard_widget SET widget_type = 'line' WHERE widget_type = 'd3_line'")
    cr.execute("UPDATE sql_dashboard_widget SET widget_type = 'doughnut' WHERE widget_type = 'd3_donut'")
    cr.execute("UPDATE sql_dashboard_widget SET widget_type = 'polarArea' WHERE widget_type = 'd3_treemap'")
