import { PosPayment } from "@point_of_sale/app/models/pos_payment";
import { patch } from "@web/core/utils/patch";

patch(PosPayment.prototype, {
    setup() {
        super.setup(...arguments);
        this.uiState = {
            ...(this.uiState ?? {}),
            elavonRefundComplianceData: null,
        };
    },

    updateRefundPaymentLine(refundedPaymentLine) {
        super.updateRefundPaymentLine(refundedPaymentLine);
        this.uiState.elavonRefundComplianceData =
            refundedPaymentLine?.elavon_return_compliance_data || null;
    },
});
