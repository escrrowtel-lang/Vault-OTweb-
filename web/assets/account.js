/* Account: login/register, orders, wallet top-up, referral */
(function () {
  var C = window.Core, $ = C.$, esc = C.esc, money = C.money;
  var root = $("#acc");
  var params = new URLSearchParams(location.search);
  if (params.get("ref")) { try { localStorage.setItem("ref", params.get("ref")); } catch (e) {} }

  function nextUrl() {
    var n = params.get("next") || "";
    return /^[a-z0-9\-]+\.html(\?[a-z0-9=&%_\-]*)?$/i.test(n) ? n : "";
  }

  /* ---------- auth ---------- */
  function authView() {
    var ref = ""; try { ref = localStorage.getItem("ref") || ""; } catch (e) {}
    root.innerHTML = '<div class="authbox card"><div class="tabs" id="at"><button class="tab on" data-m="login">Login</button><button class="tab" data-m="register">Sign up</button></div>' +
      '<form class="form" id="af"><label class="fld" id="nm" hidden><span>Name (optional)</span><input name="name" autocomplete="name"></label>' +
      '<label class="fld"><span>Email</span><input name="email" type="email" required autocomplete="email"></label>' +
      '<label class="fld"><span>Password</span><input name="password" type="password" required minlength="8" autocomplete="current-password"><small class="muted" id="pwh" hidden>At least 8 characters</small></label>' +
      (ref ? '<small class="muted">Referral code applied: <b>' + esc(ref) + "</b></small>" : "") +
      '<button class="btn btn-primary" id="asub" type="submit">Login</button>' +
      '<button class="btn btn-ghost btn-sm" id="fp" type="button">Forgot your password?</button></form><div id="gwrap" hidden><div class="or"><span>or</span></div><div id="gbtn"></div></div></div>';
    C.api("GET", "/api/settings").then(function (S) {
    if (!S.google_client_id) return;
    {
      var gs = document.createElement("script"); gs.src = "https://accounts.google.com/gsi/client"; gs.async = true;
      gs.onload = function () {
        if (!window.google || !google.accounts) return;
        google.accounts.id.initialize({ client_id: S.google_client_id, callback: function (resp) {
          C.api("POST", "/api/auth/google", { credential: resp.credential, ref: ref }).then(function () { location.href = nextUrl() || "account.html"; })
            .catch(function (e) { C.toast(e.message || "Google sign-in failed", true); });
        } });
        $("#gwrap").hidden = false;
        google.accounts.id.renderButton($("#gbtn"), { theme: "outline", size: "large", shape: "pill", text: "continue_with", width: 300 });
      };
      document.head.appendChild(gs);
    }
    }).catch(function () {});
    var mode = "login";
    if (location.hash === "#register") setMode("register");
    function setMode(m) {
      mode = m;
      document.querySelectorAll("#at .tab").forEach(function (t) { t.classList.toggle("on", t.dataset.m === m); });
      $("#nm").hidden = m !== "register"; $("#pwh").hidden = m !== "register";
      $("#asub").textContent = m === "register" ? "Create account" : "Login";
      $("#af").elements.password.autocomplete = m === "register" ? "new-password" : "current-password";
    }
    $("#fp").onclick = function () {
      C.formModal("Password reset", [{ k: "email", label: "Your email", type: "email" }], { email: $("#af").elements.email.value }, function (v) {
        return C.api("POST", "/api/auth/forgot", { email: v.email }).then(function () {
          C.toast("If email is configured, a reset link has been sent. Otherwise, ask support for a reset link.");
        });
      });
    };
    $("#at").onclick = function (e) { var t = e.target.closest("[data-m]"); if (t) setMode(t.dataset.m); };
    $("#af").onsubmit = function (e) {
      e.preventDefault();
      var f = e.target.elements;
      C.busy($("#asub"), function () {
        var body = { email: f.email.value, password: f.password.value };
        if (mode === "register") { body.name = f.name.value; body.ref = ref; }
        return C.api("POST", "/api/auth/" + mode, body).then(function () { location.href = nextUrl() || "account.html"; });
      });
    };
  }

  /* ---------- dashboard ---------- */
  function initials(u) {
    var t = (u.name || u.email || "?").trim();
    var parts = t.split(/[\s@._-]+/).filter(Boolean);
    return ((parts[0] || "?").charAt(0) + (parts.length > 1 ? parts[1].charAt(0) : "")).toUpperCase();
  }
  function dash(u) {
    root.innerHTML = '<div class="card profile"><div class="avatar">' + C.avatarInner(u, initials(u)) + '</div><div class="pmain"><h1>' + esc(u.name || "My account") + '</h1><p class="muted">' + esc(u.email) +
      (u.created_at ? " · Member since " + new Date(u.created_at * 1000).toLocaleDateString(undefined, { month: "short", year: "numeric" }) : "") + '</p></div>' +
      '<div class="balbox"><small>Wallet balance</small><b>' + money(u.balance) + '</b><a class="btn btn-primary btn-sm" href="#wallet">Add funds</a></div></div>' +
      '<div class="stats4" id="stats"></div>' +
      '<div class="tabs" id="dt"><button class="tab" data-t="orders">My orders</button><button class="tab" data-t="wallet">Wallet &amp; top-up</button><button class="tab" data-t="profile">Profile</button><button class="tab" data-t="referral">Referral</button>' +
      '<button class="tab" id="lo" style="margin-left:auto">Sign out</button></div><div id="pane"></div>';
    $("#lo").onclick = function () { C.api("POST", "/api/auth/logout", {}).then(function () { location.href = "index.html"; }); };
    $("#dt").onclick = function (e) { var t = e.target.closest("[data-t]"); if (t) { location.hash = t.dataset.t; } };
    C.api("GET", "/api/orders").then(function (d) {
      var o = d.orders, n = function (f) { return o.filter(f).length; };
      var box = function (l, v, c) { return '<div class="card sbox ' + c + '"><b>' + v + "</b><small>" + l + "</small></div>"; };
      $("#stats").innerHTML = box("Total orders", o.length, "") + box("In progress", n(function (x) { return x.status === "pending" || x.status === "processing"; }), "warn") +
        box("Delivered", n(function (x) { return x.status === "completed"; }), "ok") + box("Total spent", money(o.filter(function (x) { return x.status === "completed" || x.status === "processing" || x.status === "pending"; }).reduce(function (a, x) { return a + x.total; }, 0)), "");
    }).catch(function () {});
    function show() {
      var t = (location.hash || "#orders").slice(1);
      if (["orders", "wallet", "profile", "referral"].indexOf(t) < 0) t = "orders";
      document.querySelectorAll("#dt [data-t]").forEach(function (b) { b.classList.toggle("on", b.dataset.t === t); });
      ({ orders: orders, wallet: wallet, profile: function () { profile(u); }, referral: referral })[t]();
    }
    window.addEventListener("hashchange", show);
    show();
  }

  var ST = { pending: "b-pre", processing: "b-low", completed: "b-in", cancelled: "b-out", refunded: "b-out" };
  var LABEL = { pending: "Waiting for stock", processing: "Processing", completed: "Delivered", cancelled: "Cancelled", refunded: "Refunded" };
  function dt(ts) { return new Date(ts * 1000).toLocaleString(); }

  /* order progress tracker: Placed -> Processing/Waiting -> Delivered */
  function tracker(o) {
    var steps = [["Order placed", o.created_at]];
    var cls = ["done"];
    if (o.status === "cancelled" || o.status === "refunded") {
      steps.push([o.status === "refunded" ? "Refunded to wallet" : "Cancelled", o.updated_at]); cls.push("bad");
    } else {
      steps.push([o.status === "pending" ? "Waiting for stock" : "Being prepared", o.status === "completed" ? o.created_at : 0]);
      cls.push(o.status === "completed" ? "done" : "now");
      steps.push(["Delivered", o.status === "completed" ? o.updated_at : 0]);
      cls.push(o.status === "completed" ? "done" : "");
    }
    return '<ol class="track">' + steps.map(function (x, i) {
      return '<li class="' + cls[i] + '"><i></i><b>' + x[0] + "</b><small>" + (x[1] ? dt(x[1]) : "") + "</small></li>";
    }).join("") + "</ol>";
  }

  var ordersTimer = null;
  function orders(quiet) {
    var pane = $("#pane"); if (!quiet) pane.innerHTML = '<div class="skeleton"></div>';
    clearTimeout(ordersTimer);
    C.api("GET", "/api/orders").then(function (d) {
      if (d.orders.some(function (o) { return o.status === "pending" || o.status === "processing"; })) {
        ordersTimer = setTimeout(function () { if ((location.hash || "#orders") === "#orders" && document.visibilityState === "visible" && !document.querySelector(".overlay")) orders(true); }, 15000);
      }
      if (!d.orders.length) { pane.innerHTML = '<div class="empty">You have no orders yet. <a href="plans.html"><u>Browse plans</u></a></div>'; return; }
      var f = "all";
      var draw = function () {
        var list = d.orders.filter(function (o) { return f === "all" || (f === "active" ? (o.status === "pending" || o.status === "processing") : f === "done" ? o.status === "completed" : (o.status === "cancelled" || o.status === "refunded")); });
        var chips = [["all", "All"], ["active", "In progress"], ["done", "Delivered"], ["closed", "Cancelled / refunded"]];
        pane.innerHTML = '<div class="tabs" id="of" style="margin-bottom:16px">' + chips.map(function (c) { return '<button class="tab' + (c[0] === f ? " on" : "") + '" data-f="' + c[0] + '">' + c[1] + "</button>"; }).join("") + "</div>" +
          (list.length ? '<div class="olist">' + list.map(function (o) {
            var msg = o.status === "pending" ? "This is a pre-order. It will be delivered automatically when stock arrives." : (o.status === "processing" ? "Our team is preparing your order. The details will appear here once it is delivered." : "");
            return '<div class="card order"><div class="orow"><div><b>' + esc(o.product_name) + "</b> · " + esc(o.plan_name) + " × " + o.qty +
              '<div class="muted small">Order #' + o.id + " · " + dt(o.created_at) + (o.coupon_code ? " · Coupon " + esc(o.coupon_code) : "") + '</div></div><div class="oright"><span class="badge ' + (ST[o.status] || "b-out") + '">' + (LABEL[o.status] || esc(o.status)) + "</span><b>" + money(o.total) + "</b></div></div>" +
              tracker(o) +
              (o.delivery_text ? '<pre class="deliv">' + esc(o.delivery_text) + '</pre><button class="btn btn-ghost btn-sm" data-cp="' + o.id + '">Copy details</button>' : (msg ? '<div class="note">' + msg + "</div>" : "")) + "</div>";
          }).join("") + "</div>" : '<div class="empty">No orders in this view.</div>');
        $("#of").onclick = function (e) { var b = e.target.closest("[data-f]"); if (b) { f = b.dataset.f; draw(); } };
      };
      draw();
      pane.onclick = function (e) {
        var b = e.target.closest("[data-cp]"); if (!b) return;
        var o = d.orders.filter(function (x) { return String(x.id) === b.dataset.cp; })[0]; C.copy(o.delivery_text);
      };
    }).catch(function (e) { pane.innerHTML = '<div class="empty">' + esc(e.message) + "</div>"; });
  }

  function profile(u) {
    var pane = $("#pane");
    pane.innerHTML = (u.is_admin || u.is_support ? '<a class="btn btn-primary panelbtn" href="admin.html">⚙ Open ' + (u.is_admin ? "admin" : "support") + ' panel</a>' : "") + '<div class="grid g-2"><div class="card"><h3>Profile</h3><form class="form" id="pf" style="margin-top:14px">' +
      '<label class="fld"><span>Name</span><input name="name" maxlength="60" value="' + esc(u.name || "") + '" autocomplete="name"></label>' +
      '<label class="fld"><span>Email</span><input value="' + esc(u.email) + '" disabled></label><button class="btn btn-primary" type="submit">Save changes</button></form></div>' +
      '<div class="card"><h3>Change password</h3><form class="form" id="cf" style="margin-top:14px">' +
      '<label class="fld"><span>Current password</span><input name="current" type="password" required autocomplete="current-password"></label>' +
      '<label class="fld"><span>New password</span><input name="password" type="password" required minlength="8" autocomplete="new-password"><small class="muted">At least 8 characters. Other devices will be signed out.</small></label>' +
      '<button class="btn btn-primary" type="submit">Update password</button></form></div></div>';
    $("#pf").onsubmit = function (e) {
      e.preventDefault();
      C.busy($("button", e.target), function () {
        return C.api("POST", "/api/profile", { name: e.target.elements.name.value }).then(function () { C.toast("Profile updated"); C.me(true).then(function () { location.reload(); }); });
      });
    };
    $("#cf").onsubmit = function (e) {
      e.preventDefault();
      var f = e.target.elements;
      C.busy($("button", e.target), function () {
        return C.api("POST", "/api/auth/change-password", { current: f.current.value, password: f.password.value }).then(function () { C.toast("Password updated"); e.target.reset(); });
      });
    };
  }

  function wallet() {
    var pane = $("#pane"); pane.innerHTML = '<div class="skeleton"></div>';
    Promise.all([C.api("GET", "/api/wallet"), C.api("GET", "/api/settings")]).then(function (r) {
      var w = r[0], s = r[1], rate = parseFloat(s.usd_inr_rate) || 100;
      var names = { upi: "UPI", binance_id: "Binance ID", usdt_bep20: "USDT (BEP20)" };
      var pmeta = { upi: ["₹", "Verified by admin"], binance_id: ["◈", "Verified by admin"], usdt_bep20: ["₮", "⚡ Auto on-chain"] };
      var html = '<div class="card paycard"><div class="pay-head"><div><h3>Add funds</h3><p class="muted small">Limit ' + (s.methods.indexOf("upi") >= 0 ? "UPI ₹" + inrMin(s, rate) + " – ₹" + inrMax(s, rate) + (s.methods.length > 1 ? " · others " : "") : "") + (s.methods.some(function (m) { return m !== "upi"; }) || s.methods.indexOf("upi") < 0 ? "$" + esc(s.min_deposit) + " – $" + esc(s.max_deposit) : "") + ". Purchases are paid from your wallet balance.</p></div><div class=\"pay-lock\">🔒 Secure top-up</div></div>";
      if (!s.methods.length) html += '<div class="note">Top-ups are currently unavailable.</div>';
      else {
        html += '<div class="paym-grid" id="mt">' + s.methods.map(function (m, i) { var meta = pmeta[m]; return '<button type="button" class="paym' + (i ? "" : " on") + '" data-m="' + m + '"><span class="paym-ic">' + meta[0] + "</span><b>" + names[m] + "</b><small>" + ((m === "upi" ? s.upi_auto : m === "binance_id" ? s.binance_auto : true) ? "⚡ Instant" : meta[1]) + "</small></button>"; }).join("") + '</div><div id="mpane"></div>' + supportStrip(s);
      }
      html += "</div>";
      html += '<div class="card" style="margin-top:18px"><h3>Deposits</h3>' + (w.deposits.length ? '<div class="tbl"><table><tr><th>Date</th><th>Method</th><th>Amount</th><th>Reference</th><th>Status</th></tr>' + w.deposits.map(function (d) {
        return "<tr><td>" + dt(d.created_at) + "</td><td>" + esc(names[d.method] || d.method) + "</td><td>" + money(d.amount) + '</td><td class="mono">' + esc(d.reference.slice(0, 18)) + (d.reference.length > 18 ? "…" : "") + '</td><td><span class="badge ' + (d.status === "approved" ? "b-in" : d.status === "pending" ? "b-low" : "b-out") + '">' + d.status + "</span>" + (d.note ? "<br><small>" + esc(d.note) + "</small>" : "") + "</td></tr>";
      }).join("") + "</table></div>" : '<p class="muted">No deposits yet.</p>') + "</div>";
      html += '<div class="card" style="margin-top:18px"><h3>Wallet history</h3>' + (w.ledger.length ? '<div class="tbl"><table><tr><th>Date</th><th>Type</th><th>Amount</th><th>Balance</th></tr>' + w.ledger.map(function (l) {
        return "<tr><td>" + dt(l.created_at) + "</td><td>" + esc(l.reason) + '</td><td class="' + (l.delta < 0 ? "neg" : "pos") + '">' + (l.delta < 0 ? "−" : "+") + money(Math.abs(l.delta)) + "</td><td>" + money(l.balance_after) + "</td></tr>";
      }).join("") + "</table></div>" : '<p class="muted">Nothing here yet.</p>') + "</div>";
      pane.innerHTML = html;
      if (s.methods.length) {
        var mp = $("#mpane");
        var go = function (m) { topup(mp, m, s, rate); };
        go(s.methods[0]);
        $("#mt").onclick = function (e) {
          var t = e.target.closest("[data-m]"); if (!t) return;
          document.querySelectorAll("#mt .paym").forEach(function (x) { x.classList.toggle("on", x === t); });
          go(t.dataset.m);
        };
      }
    }).catch(function (e) { pane.innerHTML = '<div class="empty">' + esc(e.message) + "</div>"; });
  }

  function supportStrip(s) {
    var c = s.contacts || [];
    if (!c.length) return "";
    var ic = { telegram: "✈", whatsapp: "✆", instagram: "◎", email: "✉" };
    return '<div class="supbox"><div><b>Support admin</b><small>Any problem with a payment? Message us with your UTR / transaction ID.</small></div><div class="supchips">' + c.map(function (x) {
      return '<a class="supchip sc-' + x.kind + '" href="' + esc(x.url) + '" target="_blank" rel="noopener"><span>' + ic[x.kind] + "</span>" + esc(x.label) + "</a>";
    }).join("") + "</div></div>";
  }

  /* UPI is paid in rupees, so the user types rupees (INR) and sees what lands in the wallet */
  var inrMin = function (s, rate) { return Math.max(1, Math.ceil((parseFloat(s.min_deposit) || 0) * rate)); };
  var inrMax = function (s, rate) { return Math.floor((parseFloat(s.max_deposit) || 0) * rate); };
  var inrChips = function (s, rate) { return [100, 250, 500, 1000].filter(function (a) { return a >= inrMin(s, rate) && a <= inrMax(s, rate); }); };
  var inrChipHtml = function (s, rate) { return inrChips(s, rate).map(function (a) { return '<button type="button" class="chip" data-a="' + a + '">₹' + a + "</button>"; }).join(""); };
  var inrField = function (s, rate) { return '<label class="fld"><span>Amount (₹ INR)</span><input name="amount_inr" type="number" inputmode="decimal" step="1" min="' + inrMin(s, rate) + '" max="' + inrMax(s, rate) + '" placeholder="₹ ' + inrMin(s, rate) + ' – ' + inrMax(s, rate) + '" required></label>'; };
  var inrGet = function (v, rate) { var n = parseFloat(v) || 0; return "Wallet credit: <b>" + C.money(n / rate) + "</b>"; };

  /* automatic UPI: pay one exact amount (its paise are unique to this request), the alert mail credits the wallet by itself */
  function upiAuto(el, s, rate, done) {
    var timer = null;
    el.innerHTML = '<div class="pstep"><i>1</i><div><b>Choose amount</b><div class="chips" id="qc">' + inrChipHtml(s, rate) + "</div></div></div>" +
      '<form class="form payform" id="tf">' + inrField(s, rate) + '<div class="inrbox" id="inr">Wallet credit: <b>' + C.money(0) + '</b></div><button class="btn btn-primary" type="submit">Get exact amount to pay</button></form>' +
      '<div id="payrun" hidden></div>' +
      '<details class="payfb"><summary>Paid already but not credited? Enter your payment ID</summary><div class="note" style="margin:10px 0"><b>UPI apps:</b> enter the 12-digit UTR. <b>FamApp users:</b> enter the 10-digit UTR, or the <b>Transaction ID</b> (starts with FM…).</div>' +
      '<form class="form" id="ff">' + inrField(s, rate) + '<label class="fld"><span>UTR or FamApp Transaction ID</span><input name="reference" required autocomplete="off"></label><button class="btn btn-ghost" type="submit">Submit for verification</button></form></details>';
    var f = $("#tf", el), calc = function () { $("#inr", el).innerHTML = inrGet(f.elements.amount_inr.value, rate); };
    f.elements.amount_inr.oninput = calc;
    $("#qc", el).onclick = function (e) { var c = e.target.closest("[data-a]"); if (!c) return; f.elements.amount_inr.value = c.dataset.a; calc(); };
    f.onsubmit = function (e) {
      e.preventDefault();
      C.busy($("button", f), function () {
        return C.api("POST", "/api/deposits/upi-intent", { amount_inr: f.elements.amount_inr.value }).then(function (d) {
          var box = $("#payrun", el); box.hidden = false; f.hidden = true;
          box.innerHTML = '<div class="pstep"><i>2</i><div><b>Pay exactly this amount</b><div class="paybig">₹' + Number(d.pay_inr).toFixed(2) + '</div><small class="muted">Pay the <b>exact amount including the paise</b>. That is how we know the payment is yours. Valid for 2 hours.</small>' +
            '<div class="destbox">' + (s.upi_qr ? '<img class="upiqr" src="' + esc(s.upi_qr) + '" alt="UPI QR code"><small>Scan with any UPI app</small>' : "") + '<span class="mono">' + esc(s.upi_id) + "</span>" + (s.upi_name ? "<small>" + esc(s.upi_name) + "</small>" : "") + '<button type="button" class="btn btn-ghost btn-sm" id="cpd">Copy UPI ID</button></div></div></div>' +
            '<div class="pstep"><i>3</i><div><b>Done. Nothing else to enter.</b><small class="muted" id="pst">⏳ Waiting for your payment… your wallet is credited automatically within 1–2 minutes. You can leave this page open.</small></div></div>';
          $("#cpd", box).onclick = function () { C.copy(s.upi_id); };
          var tries = 0;
          timer = setInterval(function () {
            if (++tries > 240 || !document.body.contains(box)) { clearInterval(timer); return; }
            C.api("GET", "/api/wallet").then(function (w) {
              var x = (w.deposits || []).filter(function (y) { return y.id === d.id; })[0];
              if (x && x.status === "approved") { clearInterval(timer); C.toast("₹" + Number(d.pay_inr).toFixed(2) + " received. Wallet credited"); setTimeout(function () { location.reload(); }, 900); }
            }).catch(function () {});
          }, 6000);
        });
      });
    };
    $("#ff", el).onsubmit = function (e) {
      e.preventDefault();
      var g = e.target.elements;
      C.busy($("button", e.target), function () { return C.api("POST", "/api/deposits", { method: "upi", amount_inr: g.amount_inr.value, reference: g.reference.value.trim() }).then(done); });
    };
  }

  function topup(el, m, s, rate) {
    var done = function () { C.toast("Submitted"); C.me(true).then(function () { location.reload(); }); };
    if (m === "upi" && s.upi_auto && s.upi_id) { upiAuto(el, s, rate, done); return; }
    if (m === "upi" || m === "binance_id") {
      var upi = m === "upi";
      var dest = upi ? s.upi_id : s.binance_id;
      if (!dest) { el.innerHTML = '<div class="note">This method is not available right now.</div>'; return; }
      var auto = upi ? s.upi_auto : s.binance_auto;
      el.innerHTML = '<div class="pstep"><i>1</i><div><b>Choose amount</b><div class="chips" id="qc">' + (upi ? inrChipHtml(s, rate) : [5, 10, 25, 50].map(function (a) { return '<button type="button" class="chip" data-a="' + a + '">$' + a + "</button>"; }).join("")) + "</div></div></div>" +
        '<div class="pstep"><i>2</i><div><b>' + (upi ? "Pay to this UPI ID" : "Transfer to this Binance ID") + '</b><div class="destbox">' + (upi && s.upi_qr ? '<img class="upiqr" src="' + esc(s.upi_qr) + '" alt="UPI QR code"><small>Scan with any UPI app</small>' : "") + '<span class="mono">' + esc(dest) + "</span>" + (upi && s.upi_name ? "<small>" + esc(s.upi_name) + "</small>" : "") + '<button type="button" class="btn btn-ghost btn-sm" id="cpd">Copy</button></div></div></div>' +
        '<div class="pstep"><i>3</i><div><b>Submit your ' + (upi ? "UTR (12 digits; FamApp: 10-digit UTR or the ID starting with FM)" : "Binance Transaction ID (starts with P_ — not the long numeric Order ID)") + '</b><small class="muted">' + (auto ? "⚡ Your wallet is credited <b>instantly</b> once the payment is verified (usually 1–2 minutes)." : "An admin will verify it and credit your wallet.") + "</small></div></div>" +
        '<form class="form payform" id="tf">' + (upi ? inrField(s, rate) : '<label class="fld"><span>Amount (USD)</span><input name="amount" type="number" step="0.01" min="' + esc(s.min_deposit) + '" max="' + esc(s.max_deposit) + '" required></label>') +
        (upi ? '<div class="inrbox" id="inr">Wallet credit: <b>' + C.money(0) + '</b></div>' : "") +
        '<label class="fld"><span>' + (upi ? "UTR (12 digits; FamApp 10 digits) or FamApp Transaction ID" : "Binance Transaction ID (starts with P_)") + '</span><input name="reference" required autocomplete="off"></label><button class="btn btn-primary" type="submit">Submit for verification</button></form>';
      $("#cpd", el).onclick = function () { C.copy(dest); };
      var f = $("#tf", el);
      var af = upi ? "amount_inr" : "amount";
      var calc = function () { if (upi) $("#inr", el).innerHTML = inrGet(f.elements.amount_inr.value, rate); };
      f.elements[af].oninput = calc;
      $("#qc", el).onclick = function (e) { var c = e.target.closest("[data-a]"); if (!c) return; f.elements[af].value = c.dataset.a; calc(); };
      f.onsubmit = function (e) {
        e.preventDefault();
        C.busy($("button", f), function () { return C.api("POST", "/api/deposits", (upi ? { method: m, amount_inr: f.elements.amount_inr.value, reference: f.elements.reference.value.trim() } : { method: m, amount: f.elements.amount.value, reference: f.elements.reference.value.trim() })).then(done); });
      };
      return;
    }
    /* USDT BEP20 (automatic) */
    if (!s.usdt_address) { el.innerHTML = '<div class="note">This method is not available right now.</div>'; return; }
    el.innerHTML = '<ol class="steps"><li>Enter the amount (USD) to get your <b>exact USDT amount</b>.</li><li>Send <b>exactly that amount</b> of USDT to the address below, on the <b>BEP20 (BNB Smart Chain)</b> network only.</li><li>Paste the transaction hash here. Your balance is credited <b>instantly</b> once the transaction is confirmed on the blockchain.</li></ol>' +
      '<form class="form" id="i1"><label class="fld"><span>Amount (USD)</span><input name="amount" type="number" step="0.01" min="' + esc(s.min_deposit) + '" max="' + esc(s.max_deposit) + '" required></label><button class="btn btn-ghost" type="submit">Exact amount lo</button></form>' +
      '<div id="i2" hidden class="card inner"><p>Send this <b>exact</b> amount (valid for 2 hours):</p><div class="big mono" id="ex"></div><p>Address (BEP20):</p><div class="mono addr" id="ad">' + esc(s.usdt_address) + '</div><button class="btn btn-ghost btn-sm" id="cpa">Copy address</button>' +
      '<form class="form" id="i3" style="margin-top:14px"><label class="fld"><span>Transaction hash</span><input name="reference" placeholder="0x…" required autocomplete="off"></label><button class="btn btn-primary" type="submit">Verify &amp; add balance</button></form>' +
      '<small class="muted">If you send a different amount or use the wrong network, the payment will not be credited automatically. Please contact support.</small></div>';
    $("#i1", el).onsubmit = function (e) {
      e.preventDefault();
      C.busy($("#i1 button", el), function () {
        return C.api("POST", "/api/deposits/crypto-intent", { amount: e.target.elements.amount.value }).then(function (d) {
          $("#ex", el).textContent = d.expected + " USDT"; $("#i2", el).hidden = false;
        });
      });
    };
    $("#cpa", el).onclick = function () { C.copy(s.usdt_address); };
    $("#i3", el).onsubmit = function (e) {
      e.preventDefault();
      C.busy($("#i3 button", el), function () { return C.api("POST", "/api/deposits", { method: "usdt_bep20", reference: e.target.elements.reference.value.trim() }).then(done); });
    };
  }

  function referral() {
    var pane = $("#pane"); pane.innerHTML = '<div class="skeleton"></div>';
    C.api("GET", "/api/referral").then(function (d) {
      var link = location.origin + "/account.html?ref=" + d.code + "#register";
      pane.innerHTML = '<div class="card"><h3>Invite friends, earn rewards</h3><p class="muted">When someone who signed up with your link makes their <b>first deposit</b>, you receive <b>$' + esc(d.reward) + "</b> in your wallet.</p>" +
        '<div class="addr mono" id="rl">' + esc(link) + '</div><button class="btn btn-primary btn-sm" id="cr" style="margin-top:10px">Copy link</button>' +
        '<div class="stats3"><div><b>' + d.invited + "</b><small>Invited</small></div><div><b>" + d.rewarded + "</b><small>Rewarded</small></div><div><b>" + money(d.earned) + "</b><small>Earned</small></div></div></div>";
      $("#cr").onclick = function () { C.copy(link); };
    }).catch(function (e) { pane.innerHTML = '<div class="empty">' + esc(e.message) + "</div>"; });
  }

  C.me().then(function (u) { if (u) dash(u); else authView(); });
})();
