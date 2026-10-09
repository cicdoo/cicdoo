import { _t } from "@web/core/l10n/translation";
import { PaymentInterface } from "@point_of_sale/app/utils/payment/payment_interface";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { register_payment_method } from "@point_of_sale/app/services/pos_store";
import { ConnectionLostError } from "@web/core/network/rpc";

export class PaymentElavon extends PaymentInterface {
    sendPaymentRequest(uuid) {
        super.sendPaymentRequest(uuid);
        return this._elavonSale();
    }

    sendPaymentCancel(order, uuid) {
        super.sendPaymentCancel(order, uuid);
        return this._elavonCancel();
    }

    get pendingLine() {
        return this.pos.getPendingPaymentLine("elavon");
    }

    _call(action, data = {}) {
        return this.pos.data.call("pos.payment.method", action, [[this.payment_method_id.id], data]);
    }

    _baseData(line) {
        return {
            amount: line.amount,
            reference: line.elavon_reference,
            cashier: this.pos.getCashier()?.name,
        };
    }

    async _elavonSale() {
        const line = this.pendingLine;
        if (!line) {
            return false;
        }
        const data = this._baseData(line);
        if (!line.elavon_reference) {
            try {
                data.reference = await this._call("elavon_get_reference");
            } catch (error) {
                this._showError(error?.data?.message || _t("Could not get an Elavon reference."));
                return false;
            }
            line.update({ elavon_reference: data.reference });
        }
        if (line.amount < 0) {
            data.returnComplianceData = line.uiState.elavonRefundComplianceData;
        }
        line.setPaymentStatus("waitingCard");
        let response;
        try {
            // Blocks until the cardholder finishes on the PIN pad (up to ~115 s).
            response = await this._call("elavon_send_payment", data);
        } catch (error) {
            if (error instanceof ConnectionLostError) {
                response = { timeout: true };
            } else {
                this._showError(error?.data?.message || _t("Elavon payment request failed."));
                return false;
            }
        }
        if (response.timeout) {
            return await this._recover(line, data);
        }
        return this._handleResult(line, response);
    }

    /**
     * Outcome unknown: CANCEL the device, then INQUIRY with the same reference.
     * Never retried automatically, to avoid charging twice.
     */
    async _recover(line, data) {
        let result;
        try {
            result = await this._call("elavon_recover", data);
        } catch {
            result = { error: _t("Connection lost") };
        }
        if (result?.error) {
            this._showError(
                _t(
                    "The result of the Elavon transaction (reference %s) is unknown. Check the terminal and the Elavon portal before retrying, to avoid charging the customer twice.",
                    data.reference
                )
            );
            line.setPaymentStatus("retry");
            return false;
        }
        if (result.found) {
            return this._handleResult(line, result);
        }
        line.setPaymentStatus("retry");
        this._showError(
            _t("Elavon has no record of this transaction (NO RECORD FOUND). It is safe to retry.")
        );
        return false;
    }

    _handleResult(line, response) {
        if (response.error) {
            line.setPaymentStatus("retry");
            this._showError(response.error);
            return false;
        }
        if (!response.approved) {
            line.setPaymentStatus("retry");
            // A new attempt needs a new reference.
            line.update({ elavon_reference: "" });
            this._showError(
                _t("Payment declined: %s", response.responseText || response.responseCode)
            );
            return false;
        }
        line.update({
            card_brand: response.cardBrand || "",
            card_type: response.cardType || "",
            card_no: (response.maskedPan || "").slice(-4),
            cardholder_name: response.cardholderName || "",
            payment_method_authcode: response.authorizationCode || "",
            transaction_id: response.transId || "",
            payment_ref_no: response.transId || line.elavon_reference,
            elavon_trans_id: response.transId || "",
            elavon_message_id: response.messageId || "",
            elavon_return_compliance_data: response.returnComplianceData || "",
        });
        return true;
    }

    async _elavonCancel() {
        const line = this.pendingLine;
        if (!line || !line.elavon_reference) {
            return true;
        }
        try {
            const response = await this._call("elavon_cancel", this._baseData(line));
            if (response.error) {
                this._showError(response.error);
                return false;
            }
        } catch (error) {
            this._showError(error?.data?.message || _t("Elavon cancel request failed."));
            return false;
        }
        line.update({ elavon_reference: "" });
        return true;
    }

    _showError(body) {
        this.env.services.dialog.add(AlertDialog, { title: _t("Elavon Error"), body });
    }
}

register_payment_method("elavon", PaymentElavon);
