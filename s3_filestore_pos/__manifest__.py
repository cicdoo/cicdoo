{
    'name': 'S3 Filestore - POS',
    'summary': "Keep POS session loading off the filestore: resolve the product image "
               "flag from attachment sizes instead of downloading the image bytes",
    'description': """
The POS session payload asks for `product.product.image_128` on every product it
loads, then immediately reduces it to a boolean ("does this product have an
image?"). That field is a non-stored compute falling back on the template image,
and `Binary.compute_value` deliberately re-runs such computes with
`bin_size=False`, so the real bytes are always fetched -- the `bin_size=True`
that point_of_sale already passes cannot help.

On a local filestore that is a cheap disk read. On an S3 filestore it is one
blocking HTTP round-trip per product image, thousands of them per session open,
which is why this module lives next to `s3_filestore` by name. The fix itself is
backend agnostic, so there is deliberately no dependency on `s3_filestore`: this
module neither reads nor changes anything that module owns.

During `pos.session.load_data` the flag is resolved from `ir_attachment.file_size`
instead, so the filestore is never read for the initial session payload. The same
flag is also injected client-side (`PosData.execute`) on every `product.product`
`read`/`search_read` issued after the session is open -- live product search
(`loadProductFromDB`) and missing-variant lookups
(`processProductAttributesByProducts`) chief among them -- since those calls hit
the same `image_128` compute through a different door and were otherwise
unguarded. Everything else is untouched -- `/web/image` still serves the real
images, and no other screen, model or field changes behaviour.

Adds no models, no fields, no data and no migrations, so uninstalling it removes
nothing from the database.
    """,
    'author': 'Electroon',
    'category': 'Point of Sale',
    'version': '18.0.1.0.0',
    'license': 'LGPL-3',
    'depends': ['point_of_sale'],
    'installable': True,
    'application': False,
    'assets': {
        'point_of_sale._assets_pos': [
            's3_filestore_pos/static/src/js/pos_data_patch.js',
        ],
    },
}
