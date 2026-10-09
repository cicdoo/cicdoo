# pos_elavon

Card-present payments in Odoo Point of Sale through the Elavon Cloud Payments
Interface (CPI, API V2) and Elavon PIN pads running Simplify.

## Setup
1. Email websales@elavon.com for integrator credentials (client ID / secret) and
   your chain, location and terminal identifiers.
2. Open the PIN-pad outbound firewall to `uat.sa.hpi.elavonaws.com:6000` (test) /
   `simplify.elavongateway.com:6000` (production). Odoo needs HTTPS access to
   `uat.pos.hpi.elavonaws.com` / `devices.elavongateway.com`.
3. Settings > Point of Sale > Payment Terminals > Elavon > **Payment method** (or POS >
   Configuration > Payment Methods): type *Terminal*, "Integrate with" Elavon,
   fill credentials and identifiers, save, then **Pair device** with the 6-character
   code shown on the PIN pad (valid 5 minutes). **Healthcheck** verifies the link.
4. One payment method = one PIN pad. Create one method per device.
5. Add the method to the POS configuration. Untick *Test Mode* for production.

## Supported
SALE, REFUND (original `returnComplianceData` is sent), CANCEL, INQUIRY recovery
after timeouts, HEALTHCHECK, pairing.

## Not supported (v1)
Gift cards, EBT, DCC, wallets, tips, AUTH/completion, batch close, CNP/token flows,
webhook (asynchronous) mode, `setUpMerchantSite`.

## Notes
* Synchronous mode: one Odoo worker is busy for the duration of a card tap (up to ~115 s).
* Tokens are cached for their 15 minutes lifetime; Elavon blocks IPs that request them too often.
* After a timeout the POS sends CANCEL then INQUIRY with the same reference. If the
  outcome stays unknown, it is never retried automatically.
* Reference numbers come from the `elavon.reference` sequence (8 digits).
* Not verified against the live API (needs Elavon credentials and a paired device).
