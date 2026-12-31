# ttyx Pro billing

The relay at ttyd.ink uses Stripe-hosted subscription Checkout and the customer portal. The monthly price is US$2.99 for **TTYX Subscription**. Billing stays off until the relay has its own configuration. No Stripe key belongs in the macOS installer or a Git commit.

## Provisioning

Use one merchant and one mode for both keys. Check that the merchant supports recurring USD card payments. The setup key needs price read access, portal configuration write and webhook endpoint write. Test mode also needs price and product creation. Use a separate restricted runtime key for reading prices, subscriptions and invoices, creating customers, reading and creating Checkout Sessions, and creating portal sessions. Restrict it to the relay's egress IP if available.

On the deployed relay the systemd drop-in loads `/etc/ttyx/stripe.env`. From a trusted terminal run the following command. Input is hidden. The setup key is used only during provisioning.

```bash
ssh -t root@relay.example.com 'python3 /opt/cc-term/deploy/setup-stripe.py test'
```

Test mode creates a test product and price. For a price change, expire old open checkout links and check existing subscriptions before switching price IDs. Live mode reuses an existing product and price. Enter the product and price IDs when prompted or set `TTYX_STRIPE_PRODUCT` and `TTYX_STRIPE_PRICE` on the relay. The script verifies the pair before creating a portal configuration with cancellation at period end and a webhook endpoint. It stores the runtime key and endpoint secret in a root-only file and restarts the proxy. Existing control tunnels reconnect. If Stripe resources already exist, configure the environment file directly instead of creating duplicates. Use the same variable names as the provisioning script. Reuse the same Stripe customer database and price across key rotations.

The webhook URL is `https://ttyd.ink/api/billing/webhook`. Subscribe to checkout.session.completed, customer.subscription.created, customer.subscription.updated, customer.subscription.deleted, invoice.paid and invoice.payment_failed. The relay verifies the raw signed request, looks up the customer it created and fetches current subscriptions. A return URL or client-reported status never grants access.

For an existing live webhook created in the Stripe dashboard, use the following command instead. Enter the restricted runtime key and the endpoint signing secret at the two hidden prompts. This route needs no general setup key or webhook write permission. It validates the existing product and price, then provisions only the billing portal.

```bash
ssh -t root@relay.example.com 'python3 /opt/cc-term/deploy/setup-stripe.py live --existing-webhook'
```

## Validation

Run `ttyx upgrade` from a test Mac. Verify the hosted page shows TTYX Subscription and US$2.99 monthly in test mode. Use Stripe test details only. After payment, verify that `ttyx plan` shows a remote access limit of 99, reconnecting the same session does not consume a second slot, and `ttyx billing` opens the portal. Test a failed renewal, cancellation and expiration. Check event deliveries in Stripe. Use a separate staging host for extended testing. Public test mode grants sandbox entitlements without real payments.

Once the merchant approves launch, use the same command with `live` and live keys. Test and live databases are separate. Back up `agg_keys.json`, `billing-live.sqlite` and the protected environment file together. Preserve the client's `~/.ttyx/run/agg_credentials.json`. Sign in first on the installation with the original Stripe Customer to move its billing row to an account. Both plans allow 99 local sessions per Mac. Signed-in Macs share a remote access limit of 5 sessions on Free or 99 on Pro. Keep the same passkey or provider identity across devices. See [account setup](ACCOUNTS.md). Local checks apply to the ttyx CLI. Raw tmux, modified clients and separate installations are outside that boundary.

[Stripe Checkout](https://docs.stripe.com/payments/checkout/build-subscriptions) · [Subscription webhooks](https://docs.stripe.com/billing/subscriptions/webhooks) · [Webhook signatures](https://docs.stripe.com/webhooks/signature) · [Customer portal](https://docs.stripe.com/api/customer_portal/sessions/create)
