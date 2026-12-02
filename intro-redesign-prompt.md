# Prompt: redesign the Vault Store home-page introduction (hero)

Copy everything below the line into the AI tool you use for design.

---

Redesign ONLY the introduction (hero) section at the top of the home page of "Vault Store", a digital subscriptions store (OTT, music, AI tools, VPN). Keep the rest of the site as it is. Deliver plain HTML + CSS + a little vanilla JS (no framework, no build step) that I can paste into `web/index.html` and `web/assets/styles.css`.

## What the section must contain (same content as today)
- Small status pill: signed out → "Live stock & prices · Instant wallet checkout"; signed in → "Welcome back, NAME · Wallet $X".
- Headline: "Your digital subscriptions, all in one place." (second line highlighted with a gradient).
- Sub-text: "Pick a plan, pay from your wallet and track every order from placed to delivered. Clear USD prices, live stock and no hidden charges."
- Buttons: signed out → primary "Login to your account" (account.html) + secondary "Explore how it works" (how-it-works.html); signed in → primary "Browse plans" (plans.html) + secondary "My orders" (account.html#orders).
- Three trust points: "Automatic delivery on instant plans", "One wallet, USD prices", "Order tracking & refunds".
- Floating chips around the hero: Streaming, Music, VPN, AI Tools.

## Must keep working (do not rename)
- Elements show/hide by the attribute `data-auth="out"` / `data-auth="in"` (a script toggles them). Keep `hidden` on the signed-in ones.
- Placeholders `data-user-name` and `data-user-bal` are filled by a script.
- Keep `<div class="dots" id="dots"></div>` (used by the page script).
- The hero is followed by a "live catalog preview" card (`.pv-sec`); the design must flow into it without a gap.

## Look and feel
- Dark premium theme, deep navy background, sky-blue / electric-blue accent (existing CSS variables: `--accent:#1d6fe8`, `--sky:#38bdf8`, `--navy:#0a1f44`). Light theme must also look good (the site has a light/dark toggle: use CSS variables, no hard-coded colours).
- Soft glow orbs, subtle grid or noise, glassy cards, smooth entrance animation (fade + slide, ≤ 600 ms), gentle floating motion on the chips. Respect `prefers-reduced-motion`.
- Mobile first: most visitors use a phone (~360–420 px wide). The headline must fit without awkward breaks, buttons full width on mobile, nothing overflowing horizontally.
- Fast: no external images, no web-font downloads, no large JS. Total added CSS under ~6 KB.
- Accessible: real headings, sufficient contrast, focus styles on buttons.

## Do not
- Do not use any real brand logos or trademarks (Netflix, Spotify, etc.) inside the hero. Generic icons / emoji only.
- Do not add fake reviews, fake user counts or fake "sold" numbers.

## Output format
1. The new hero HTML block.
2. The CSS to add (scoped under `.hero`).
3. Any JS (only if really needed).
4. Two short sentences on what to change if I want a different accent colour.
