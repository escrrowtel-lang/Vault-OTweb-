# Vault Store

Apna standalone OTT/digital subscription store: website + wallet + inventory + admin panel. Telegram ki zaroorat nahi.
Sirf Python 3 chahiye (koi pip package nahi). Database: SQLite (default) ya **Supabase/Postgres** (`DATABASE_URL` set karo).

## Kya kya hai
- **Customer:** signup/login, catalog, plan kharidna (wallet se), orders + delivery, wallet top-up, referral
- **Inventory:** auto delivery (admin account details upload karta hai, har item sirf ek baar bikta hai), manual delivery, pre-order (stock aate hi auto deliver)
- **Payments (wallet top-up):** UPI (UTR, admin approve), Binance ID (admin approve), USDT BEP20 (blockchain se auto-verify, unique amount + ek hash sirf ek baar)
- **Admin panel (`/admin.html`):** deposits approve/reject, orders deliver/refund, category/product/plan/inventory, users, coupons, settings
- **Password reset:** admin panel se user ko reset link do (Users > Reset link), ya SMTP set ho to "Password bhool gaye?" se email jaata hai
- **Activity log:** admin ke saare important actions (Activity tab), **roz auto backup** (`/var/backups/vault-store`, 14 din)
- **Supplier "Buyer API" (canboso: `/api/v2/telegram-buyer`):** Admin > Supplier API > Add supplier > type *Buyer API*, base URL `https://canboso.com`, buyer key (`tgb_...`) aur *currency units per 1 USD* (VND ke liye jaise 26000). Import products se catalog aata hai (slot / account-upgrade products skip hote hain), order par `purchase` call hoti hai aur accounts customer ko mil jaate hain. Supplier balance kam ho to customer ko auto refund.
- **Supplier auto-import:** supplier save karte hi (enabled + auto-sync on) uske SAARE products apne aap aa jaate hain (catalog path khud dhoondhta hai), naye products bhi, aur price/stock har 10 minute mein refresh. Manual *Import* ki zaroorat nahi; *Sync now* button aur status note Admin > Supplier API mein hai.
- **Nahi bana (baad mein):** Binance Pay checkout, UPI auto-mail verification, email verify, HTTPS (domain chahiye)

## Local par chalao
```
# (Postgres par chalane ke liye pehle: export DATABASE_URL="postgresql://...")
python3 server/manage.py create-admin you@example.com
python3 server/manage.py seed-demo          # sirf layout dekhne ke liye DEMO data
python3 server/app.py                       # http://127.0.0.1:8000
python3 -m unittest discover -s tests       # tests
```

## VPS par (Ubuntu/Debian)
Pehli baar:
```
git clone https://github.com/escrrowtel-lang/Vault-OTweb-.git
cd Vault-OTweb-
sudo bash deploy/install.sh
sudo bash deploy/admin.sh create-admin aapka@email.com
```
Update / restart:
```
cd ~/Vault-OTweb- && sudo bash deploy/update.sh
sudo systemctl restart vault-store      # sirf server restart
sudo journalctl -u vault-store -n 50 --no-pager   # log
```
Data `/var/lib/vault-store` mein hai (backup yahin se lo).

## Supabase (Postgres) ko database banana
1. Supabase mein project banao. **Project Settings > Database > Connection string > "Session pooler" (URI)** copy karo, `[YOUR-PASSWORD]` ki jagah apna password (special characters URL-encode).
2. VPS par: `cd ~/Vault-OTweb- && sudo bash deploy/set-database.sh` aur string paste karo (screen par nahi dikhegi). Script connection test karti hai, `/etc/vault-store.env` (sirf root) mein rakhti hai, aur purana SQLite data ho to migrate karne ka option deti hai.
3. Naye database par admin banao: `sudo bash deploy/admin.sh create-admin aapka@email.com`.

Kaise kaam karta hai: tables private schema `vaultstore` mein bante hain, sab par Row Level Security ON (koi policy nahi), isliye Supabase ke public REST API se koi data nahi chhu sakta. Sirf aapka server (direct Postgres login) padh/likh sakta hai. Har write transaction ek advisory lock leti hai, isliye SQLite jaisi hi safety hai (double-sell/overspend nahi). Driver system ki `libpq5` hai (install.sh laga deta hai), koi pip package nahi.

SQLite par wapas jaana: `/etc/vault-store.env` se `DATABASE_URL=` wali line hatao aur `sudo systemctl restart vault-store`.

## Email (optional, password reset ke liye)
`/etc/vault-store.env` banao (sirf root padh sake: `chmod 600`):
```
SMTP_HOST=smtp.example.com
SMTP_PORT=587
SMTP_USER=user
SMTP_PASS=password
SMTP_FROM=Vault Store <noreply@example.com>
```
Phir `sudo systemctl restart vault-store` aur admin Settings mein **Site URL** bharo (jaise `https://yourdomain.com`). Email setup na ho to bhi chalta hai: admin se reset link lo.

## Backup
Roz 03:30 par apne aap (SQLite ho ya Supabase, dono ke liye), 14 din tak. Abhi lena ho: `sudo /usr/local/sbin/vault-backup.sh`. Supabase par ye ek JSON file banata hai: `python3 server/manage.py backup-json file.json`, wapas daalne ke liye khaali database mein `restore-json file.json`. Backup mein inventory (account details) aur password hashes hain, isliye use private rakho.

## Payment settings
Admin panel > Settings mein UPI ID, Binance ID, USDT wallet address, confirmations aur min/max deposit bharo. Koi secret/API key code mein nahi hai.

## Security notes
- Passwords scrypt se hash, session cookie HttpOnly, har POST par custom header (CSRF), login/signup rate-limit.
- **Domain na ho to site sirf HTTP par hai: password aur cookie encrypted nahi.** Jaldi domain lekar `certbot --nginx` se HTTPS lagao. Tab tak koi aisa password mat rakho jo kahin aur use hota ho.
- Koi asli company ka logo nahi. Icons original "app tile" style mein hain; chaaho to admin se har product ki apni image upload karo.

## Automatic payment verification

| Method | Kaise verify hota hai | Kya chahiye |
|---|---|---|
| USDT BEP20 | Blockchain (BSC RPC) se, unique amount | Admin settings mein wallet address |
| UPI | Bank/FamPay "credited" alert **email** (IMAP) se: amount + 12-digit UTR | Mailbox + app password, bank sender email |
| Binance ID | Binance Pay trade history API (read-only key) se incoming USDT/USDC/BUSD/FDUSD | API key (sirf Enable Reading) |

Setup: `sudo bash deploy/set-autopay.sh` (secrets `/etc/vault-store.env` mein), phir admin > Settings: `upi_auto=1`,
`upi_alert_senders=alerts@yourbank.com` (ya `@yourbank.com`), `binance_auto=1`.

- User ka bataya amount kabhi nahi maana jata. UPI mein INR amount >= deposit x USD-INR rate hona chahiye, warna pending rehta hai (admin manual decide karta hai).
- Email sirf allowlisted sender se aur DKIM pass hone par maani jaati hai (`upi_require_dkim`).
- Har UTR / Binance transaction ek hi baar credit hota hai. Email submit se pehle aaye ya baad mein, dono chalta hai (poll har 30 sec).
- Alert parser generic hai (Rs/INR/₹ amount + "credited" + UTR/Ref/RRN). Admin API `POST /api/admin/autopay/test-parse` {"text": "..."} se apne bank ki email ka sample check karo.
- Binance sirf stablecoin (USDT/USDC/BUSD/FDUSD) auto-credit karta hai; baaki coin admin manual approve karta hai.

## Supplier order forwarding (ProdSeller)
Admin → Supplier API → add supplier: type `prodseller`, base URL `https://prodseller.com/v1`, header `X-API-Key`, your key.
Test path is `/balance` (the `/v1` prefix is already in the base URL). Import products from `/products`.
Orders for imported products are queued in the same transaction as the payment and sent with `POST /orders`
(idempotency key `vaultstore-order-<id>`). Email-activation products ask the customer for an email at checkout.
Supplier rejects (balance/stock/key) refund the customer automatically; network or 5xx errors retry, then show
"Needs attention" with a Retry button. Everything is visible under Admin → Supplier API and Orders.

## Google sign-in
1. Google Cloud Console → APIs & Services → Credentials → Create OAuth client ID → *Web application*.
2. Authorized JavaScript origins: your https site URL (Google does not accept a bare IP address; you need a domain with https).
3. Copy the Client ID into Admin → Settings → "Google sign-in: OAuth Client ID". The "Continue with Google" button appears on the login page.
The server validates every token with Google, checks it was issued for your Client ID and that the email is verified. No secret is stored.

### Shared Firebase project (optional)
Put the project's **Web API key** (Firebase console → Project settings → General) in Admin → Settings → "Firebase Web API key".
Every Google sign-in is then also registered in that Firebase project (Authentication → Users), so the same project can serve
several sites. Enable Google as a provider under Authentication → Sign-in method, and use that project's Web OAuth Client ID
(Google Cloud Console → Credentials → "Web client (auto created by Google Service)") as the Google Client ID above.
Firebase also needs your https domain under Authentication → Settings → Authorized domains.

## Free https address with Cloudflare (no domain)
`sudo bash deploy/cloudflare-tunnel.sh` installs cloudflared and prints a `https://….trycloudflare.com` address for the whole store.
The address changes if the tunnel restarts. The Python server needs a real server (this VPS), so Cloudflare Pages/Workers cannot host it;
the tunnel puts Cloudflare's https in front of it instead. A permanent address needs your own domain (named tunnel).

## Your own domain with free https
1. At your domain provider add an **A record** `@` → your server IP (and `www` → same IP). On Cloudflare DNS set them to *DNS only* (grey cloud).
2. On the server: `sudo bash deploy/set-domain.sh yourdomain.com` — gets a Let's Encrypt certificate, turns on https and redirects http to https. Renewal is automatic.
3. Updates later (`deploy/update.sh`) keep the domain and https settings.
