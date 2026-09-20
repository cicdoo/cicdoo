import { patch } from "@web/core/utils/patch";
import { PosData } from "@point_of_sale/app/models/data_service";

// pos.session.load_data (Python, pos_session.py) already sets this context flag for
// the initial session payload. Every product.product read/search_read fired after
// the session is open -- live product search, missing-variant lookups, any
// auto-loaded related record -- goes through this single method instead, and none
// of those call sites set the flag themselves. Injecting it here covers them all
// without touching core's read/search_read implementation.
patch(PosData.prototype, {
    async execute(params) {
        if (
            (params.type === "read" || params.type === "search_read") &&
            params.model === "product.product"
        ) {
            params = {
                ...params,
                options: {
                    ...(params.options || {}),
                    context: {
                        ...((params.options && params.options.context) || {}),
                        pos_image_existence_only: true,
                    },
                },
            };
        }
        return super.execute(params);
    },
});
