{
    'name': 'CICDoo Profiler',
    'summary': 'Profile arbitrary model methods with cProfile and store the results as attachments',
    'description': """
Adds a `cicdoo.profiler.run` model. Pick any model + method name (and
optionally a list of record IDs) and the run wraps the call in cProfile.
The resulting `.prof` and a `.svg` callgraph (rendered via gprof2dot|dot)
are stored as ir.attachment records linked to the run.

The SVG step requires gprof2dot (pip) and Graphviz `dot` (system pkg).
If either is missing, the run still completes and the .prof attachment
is saved — only the SVG step is skipped.
    """,
    'author': 'Electroon',
    'category': 'Tools',
    'version': '18.0.1.0.0',
    'license': 'LGPL-3',
    'depends': ['base'],
    'external_dependencies': {
        'python': ['gprof2dot'],
    },
    'data': [
        'security/ir.model.access.csv',
        'views/profiler_run_views.xml',
    ],
    'installable': True,
    'application': False,
}
