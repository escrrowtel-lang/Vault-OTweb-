/* Admin panel */
(function () {
  var C = window.Core, $ = C.$, esc = C.esc, money = C.usd;  // admin always works in USD
  var root = $("#adm");
  var TABS = [["dash", "Dashboard"], ["deposits", "Deposits"], ["orders", "Orders"], ["catalog", "Catalog & inventory"], ["users", "Users"], ["coupons", "Coupons"], ["resellers", "Resellers"], ["suppliers", "Supplier API"], ["notices", "🔔 Broadcast"], ["aivideo", "🎬 AI Video"], ["audit", "Activity"], ["settings", "Settings"]];
  var dt = function (ts) { return ts ? new Date(ts * 1000).toLocaleString() : ""; };
  var ok = function (m) { C.toast(m || "Saved"); };
  var P = function (path, body) { return C.api("POST", path, body); };

  var STAFF = false;  // support staff / reseller: own profile, own products, app pictures + inventory
  function shell() {
    if (STAFF) TABS = [["profile", "My profile"], ["mine", "My products"], ["catalog", "Apps & inventory"]];
    root.innerHTML = '<div class="tabs" id="at" style="margin-bottom:22px">' + TABS.map(function (t) { return '<button class="tab" data-t="' + t[0] + '">' + t[1] + "</button>"; }).join("") + '</div><div id="pane"></div>';
    $("#at").onclick = function (e) { var t = e.target.closest("[data-t]"); if (t) location.hash = t.dataset.t; };
    var show = function () {
      var t = (location.hash || (STAFF ? "#profile" : "#dash")).slice(1);
      if (!views[t] || (STAFF && ["profile", "mine", "catalog"].indexOf(t) < 0)) t = STAFF ? "profile" : "dash";
      document.querySelectorAll("#at .tab").forEach(function (b) { b.classList.toggle("on", b.dataset.t === t); });
      /* every render gets its own container, so a slow view that finishes late
         can only write into a detached node and never over the current tab */
      var pane = $("#pane"), box = document.createElement("div");
      box.innerHTML = '<div class="skeleton"></div>';
      pane.innerHTML = "";
      pane.appendChild(box);
      views[t](box).catch(function (e) { box.innerHTML = '<div class="empty">' + esc(e.message) + "</div>"; });
    };
    window.addEventListener("hashchange", show);
    window.reloadView = show;
    show();
  }
  var reload = function () { window.reloadView(); };

  var views = {};

  /* ---------- dashboard ---------- */
  views.dash = function (el) {
    return C.api("GET", "/api/admin/stats").then(function (s) {
      var box = function (l, v, hint) { return '<div class="card stat"><small>' + l + "</small><b>" + v + "</b>" + (hint ? "<span class=\"muted small\">" + hint + "</span>" : "") + "</div>"; };
      el.innerHTML = '<div class="grid g-3">' + box("Pending deposits", s.pending_deposits, "Approve them in the Deposits tab") + box("Processing orders", s.processing_orders, "Awaiting manual delivery") +
        box("Pre-orders waiting", s.preorders_waiting, "Delivered as soon as inventory is added") + box("Users", s.users) + box("Orders", s.orders) + box("Revenue", money(s.revenue)) + box("Wallet balances (liability)", money(s.wallet_liability)) + "</div>";
    });
  };

  /* ---------- deposits ---------- */
  var NAMES = { upi: "UPI", binance_id: "Binance ID", usdt_bep20: "USDT BEP20" };
  views.deposits = function (el) {
    var f = sessionStorage.getItem("depf") || "pending";
    return C.api("GET", "/api/admin/deposits?status=" + f).then(function (d) {
      el.innerHTML = '<div class="bar"><select id="fs" class="search" style="max-width:200px">' + ["pending", "approved", "rejected", ""].map(function (s) { return '<option value="' + s + '"' + (s === f ? " selected" : "") + ">" + (s || "all") + "</option>"; }).join("") + "</select></div>" +
        (d.deposits.length ? '<div class="tbl card"><table><tr><th>#</th><th>Date</th><th>User</th><th>Method</th><th>Amount</th><th>Reference</th><th>Status</th><th></th></tr>' + d.deposits.map(function (x) {
          return "<tr><td>" + x.id + "</td><td>" + dt(x.created_at) + "</td><td>" + esc(x.email) + "</td><td>" + NAMES[x.method] + "</td><td>" + money(x.amount) + (x.method === "upi" ? "<br><small>₹" + x.inr_expected + " expected</small>" : "") +
            '</td><td class="mono">' + esc(x.reference) + '</td><td><span class="badge ' + (x.status === "approved" ? "b-in" : x.status === "pending" ? "b-low" : "b-out") + '">' + x.status + "</span></td><td>" +
            (x.status === "pending" ? '<button class="btn btn-primary btn-sm" data-a="approve" data-id="' + x.id + '">Approve</button> <button class="btn btn-ghost btn-sm" data-a="reject" data-id="' + x.id + '">Reject</button>' : "") + "</td></tr>";
        }).join("") + "</table></div>" : '<div class="empty">Nothing to show.</div>') +
        '<p class="muted small" style="margin-top:12px">Before approving manually, confirm in your UPI or Binance app that the correct amount arrived for that UTR/ID. USDT deposits are verified on the blockchain automatically, and UPI/Binance can be verified automatically when enabled in Settings.</p>';
      $("#fs", el).onchange = function () { sessionStorage.setItem("depf", this.value); reload(); };
      el.onclick = function (e) {
        var b = e.target.closest("[data-a]"); if (!b) return;
        var id = parseInt(b.dataset.id, 10), act = b.dataset.a;
        if (act === "approve") { if (!confirm("Approve this deposit? The amount will be added to the user's wallet.")) return; P("/api/admin/deposit/decide", { id: id, action: act }).then(function () { ok("Approved"); reload(); }).catch(function (x) { C.toast(x.message, true); }); }
        else C.formModal("Reject deposit #" + id, [{ k: "note", label: "Reason (shown to the user)" }], {}, function (v) { return P("/api/admin/deposit/decide", { id: id, action: "reject", note: v.note }).then(function () { ok("Rejected"); reload(); }); });
      };
    });
  };

  /* ---------- orders ---------- */
  views.orders = function (el) {
    var f = sessionStorage.getItem("ordf") || "";
    return C.api("GET", "/api/admin/orders?status=" + f).then(function (d) {
      el.innerHTML = '<div class="bar"><select id="fs" class="search" style="max-width:200px">' + ["", "processing", "pending", "completed", "refunded", "cancelled"].map(function (s) { return '<option value="' + s + '"' + (s === f ? " selected" : "") + ">" + (s || "all") + "</option>"; }).join("") + "</select></div>" +
        (d.orders.length ? '<div class="tbl card"><table><tr><th>#</th><th>Date</th><th>User</th><th>Item</th><th>Total</th><th>Status</th><th></th></tr>' + d.orders.map(function (o) {
          return "<tr><td>" + o.id + "</td><td>" + dt(o.created_at) + "</td><td>" + esc(o.email) + "</td><td>" + esc(o.product_name) + " · " + esc(o.plan_name) + " × " + o.qty + (o.preorder ? " <small>(pre-order)</small>" : "") +
            (o.buyer_info ? '<div class="small mono" style="white-space:pre-wrap;margin-top:4px">' + esc(o.buyer_info) + "</div>" : "") + "</td><td>" + money(o.total) +
            '</td><td><span class="badge b-low">' + o.status + "</span>" + (o.supplier ? '<div class="small" style="margin-top:4px">→ ' + esc(o.supplier.name) + ": " + supChip(o.supplier).replace(/<div.*$/, "") + "</div>" : "") + "</td><td>" +
            (o.status === "processing" ? '<button class="btn btn-primary btn-sm" data-a="deliver" data-id="' + o.id + '">Deliver</button> ' : "") +
            (o.status === "completed" && o.delivery_text ? '<button class="btn btn-ghost btn-sm" data-a="view" data-id="' + o.id + '">View</button> ' : "") +
            (["refunded", "cancelled"].indexOf(o.status) < 0 ? '<button class="btn btn-ghost btn-sm" data-a="refund" data-id="' + o.id + '">Refund</button>' : "") + "</td></tr>";
        }).join("") + "</table></div>" : '<div class="empty">No orders.</div>');
      $("#fs", el).onchange = function () { sessionStorage.setItem("ordf", this.value); reload(); };
      el.onclick = function (e) {
        var b = e.target.closest("[data-a]"); if (!b) return;
        var id = parseInt(b.dataset.id, 10), o = d.orders.filter(function (x) { return x.id === id; })[0];
        if (b.dataset.a === "deliver") C.formModal("Deliver order #" + id, [{ k: "text", label: "Delivery details (shown to the user)", type: "textarea", rows: 6 }], {}, function (v) { return P("/api/admin/order/deliver", { id: id, text: v.text }).then(function () { ok("Delivered"); reload(); }); });
        else if (b.dataset.a === "view") C.modal("<h3>Order #" + id + '</h3><pre class="deliv">' + esc(o.delivery_text) + "</pre>");
        else if (confirm("Order #" + id + ": refund it? " + money(o.total) + " will be returned to the user's wallet.")) P("/api/admin/order/refund", { id: id }).then(function () { ok("Refunded"); reload(); }).catch(function (x) { C.toast(x.message, true); });
      };
    });
  };

  /* ---------- catalog ---------- */
  views.catalog = function (el) {
    return C.api("GET", "/api/admin/catalog").then(function (d) {
      var cats = d.categories, apps = d.apps || [];
      var h = '<div class="bar"><button class="btn btn-primary btn-sm" data-a="newcat">+ Category</button> <button class="btn btn-primary btn-sm" data-a="newapp">+ App</button> <button class="btn btn-primary btn-sm" data-a="quickadd">⚡ Quick add product</button> <button class="btn btn-ghost btn-sm" data-a="seedapps">Add popular apps (logos included)</button> <button class="btn btn-ghost btn-sm" data-a="autoapps">Put products into their apps</button> <button class="btn btn-ghost btn-sm" data-a="cleanapps">Remove empty apps</button></div>';
      h += '<div class="card" style="margin-bottom:18px"><div class="orow"><h3>Apps</h3></div><p class="muted small">An app (Netflix, Spotify…) has ONE logo. Pick the app inside a product and that logo + name shows on the product everywhere, in categories too.</p>' +
        (apps.length ? '<div class="grid g-cats" style="margin-top:12px">' + apps.map(function (a) {
          return '<div class="card" style="padding:14px"><div class="mhead" style="margin:0">' + C.icon({ image: a.image, name: a.name, glyph: "mono" }, 44) + "<div><b>" + esc(a.name) + "</b>" + (a.pinned ? ' <span class="badge b-in">pinned</span>' : "") + (a.active ? "" : ' <span class="badge b-out">hidden</span>') +
            '<br><small class="muted">' + a.products + " product" + (a.products === 1 ? "" : "s") + '</small></div></div><div style="margin-top:10px"><button class="btn btn-ghost btn-sm" data-a="editapp" data-id="' + a.id + '">Edit</button> <button class="btn btn-ghost btn-sm" data-a="delapp" data-id="' + a.id + '">Delete</button></div></div>';
        }).join("") + "</div>" : '<div class="empty">No apps yet. Press “Add popular apps” or “+ App”.</div>') + "</div>";
      cats.forEach(function (c) {
        h += '<div class="card" style="margin-bottom:18px"><div class="orow"><h3>' + esc(c.name) + (c.active ? "" : ' <span class="badge b-out">hidden</span>') + '</h3><div><button class="btn btn-ghost btn-sm" data-a="editcat" data-id="' + c.id + '">Edit</button> <button class="btn btn-ghost btn-sm" data-a="newprod" data-id="' + c.id + '">+ Product</button></div></div>';
        c.products.forEach(function (p) {
          h += '<div class="aprod"><div class="orow">' + '<div class="mhead" style="margin:0">' + C.icon(p, 44) + "<div><b>" + esc(p.name) + '</b>' + (p.pinned ? ' <span class="badge b-in">pinned</span>' : "") + ' <span class="badge ' + (p.mode === "auto" ? "b-in" : "b-pre") + '">' + p.mode + "</span>" + (p.quick_drop ? ' <span class="badge b-low">quick drop</span>' : "") + (p.active ? "" : ' <span class="badge b-out">hidden</span>') + "</div></div>" +
            '<div><button class="btn btn-ghost btn-sm" data-a="editprod" data-id="' + p.id + '">Edit</button> <button class="btn btn-ghost btn-sm" data-a="newvar" data-id="' + p.id + '">+ Plan</button></div></div>';
          if (p.variations.length) h += '<div class="tbl"><table><tr><th>Plan</th><th>Price</th><th>Qty</th><th>' + (p.mode === "auto" ? "Inventory" : "Stock") + "</th><th></th></tr>" + p.variations.map(function (v) {
            var COLLECT_LABEL = { email: "✉ Email", password: "🔑 Password", phone: "☎ Phone", note: "📝 Details" };
            return "<tr><td>" + esc(v.name) + (v.active ? "" : " <small>(hidden)</small>") + ((v.fields || []).length ? ' <span class="badge b-low">' + v.fields.map(function (x) { return COLLECT_LABEL[x]; }).join(" + ") + "</span>" : "") + "</td><td>" + money(v.price) + "</td><td>" + v.min_qty + "–" + v.max_qty + "</td><td>" + v.available + '</td><td><button class="btn btn-ghost btn-sm" data-a="editvar" data-id="' + v.id + '">Edit</button> ' +
              (p.mode === "auto" ? '<button class="btn btn-primary btn-sm" data-a="inv" data-id="' + v.id + '">Inventory</button>' : "") + "</td></tr>";
          }).join("") + "</table></div>";
          h += "</div>";
        });
        h += "</div>";
      });
      if (!cats.length) h += '<div class="empty">Create a category first, then add products and plans.</div>';
      el.innerHTML = h;
      if (STAFF) el.querySelectorAll("[data-a]").forEach(function (x) { if (["editapp", "inv"].indexOf(x.dataset.a) < 0) x.remove(); });
      var findProd = function (id) { for (var i = 0; i < cats.length; i++) for (var j = 0; j < cats[i].products.length; j++) if (cats[i].products[j].id === id) return cats[i].products[j]; };
      var findVar = function (id) { for (var i = 0; i < cats.length; i++) for (var j = 0; j < cats[i].products.length; j++) for (var k = 0; k < cats[i].products[j].variations.length; k++) if (cats[i].products[j].variations[k].id === id) return [cats[i].products[j].variations[k], cats[i].products[j]]; };
      var catF = [{ k: "name", label: "Name" }, { k: "image", label: "Category image (used for every product in it that has no own image)", type: "image" }, { k: "position", label: "Sort order (lowest first)", type: "number", def: 0 }, { k: "active", label: "Visible", type: "checkbox", def: 1 }];
      var appF = [{ k: "name", label: "App name (e.g. Netflix)" }, { k: "image", label: "App logo (one image, shown on all its products)", type: "image" }, { k: "pinned", label: "Pin to top (shown first to customers)", type: "checkbox" }, { k: "position", label: "Sort order (lowest first)", type: "number", def: 0 }, { k: "active", label: "Visible", type: "checkbox", def: 1 }];
      var prodF = [
        { k: "category_id", label: "Category", type: "select", options: cats.map(function (c) { return [c.id, c.name]; }) },
        { k: "app_id", label: "App (optional: its logo and name will show on this product)", type: "select", options: [[0, "— no app —"]].concat(apps.map(function (a) { return [a.id, a.name]; })), def: 0 },
        { k: "name", label: "Product name" }, { k: "description", label: "Description (activation steps etc.)", type: "textarea", rows: 5 },
        { k: "mode", label: "Delivery mode", type: "select", options: [["auto", "AUTO (instant, from inventory)"], ["manual", "MANUAL (delivered by an admin)"]] },
        { k: "glyph", label: "Icon glyph", type: "select", options: C.glyphs.map(function (g) { return [g, g]; }) },
        { k: "color", label: "Icon colour", type: "color", def: "#0ea5e9" },
        { k: "image", label: "Custom icon image (optional, PNG/JPG/WEBP)", type: "image", help: "Only upload images you have the right to use." },
        { k: "quick_drop", label: "Quick drop (hide automatically when sold out)", type: "checkbox" },
        { k: "pinned", label: "Pin to top (shown first to customers)", type: "checkbox" }, { k: "position", label: "Sort order", type: "number", def: 0 }, { k: "active", label: "Visible", type: "checkbox", def: 1 }];
      var varF = function (mode) {
        return [{ k: "name", label: "Plan name (1 Month, 1 Year…)" }, { k: "price", label: "Price (USD)", type: "number", step: "0.01" },
          { k: "min_qty", label: "Min qty", type: "number", def: 1 }, { k: "max_qty", label: "Max qty", type: "number", def: 1 }]
          .concat(mode === "manual" ? [{ k: "stock", label: "Stock (number)", type: "number", def: 0 }] : [])
          .concat([{ k: "collect", label: "Ask the buyer for, at checkout (tick any; leave empty for nothing)", type: "checks", options: C.COLLECT_OPTS, help: "Delivery is made on what the buyer enters. Details = a free message box (about 200 words)." }])
          .concat([{ k: "position", label: "Sort order", type: "number", def: 0 }, { k: "active", label: "Visible", type: "checkbox", def: 1 }]);
      };
      el.onclick = function (e) {
        var b = e.target.closest("[data-a]"); if (!b) return;
        var id = parseInt(b.dataset.id, 10), a = b.dataset.a;
        var save = function (path, extra) { return function (v) { for (var k in extra) v[k] = extra[k]; return P(path, v).then(function () { ok(); reload(); }); }; };
        if (a === "newapp") C.formModal("New app", appF, {}, save("/api/admin/app", {}));
        else if (a === "editapp") C.formModal("Edit app", appF, apps.filter(function (x) { return x.id === id; })[0], save("/api/admin/app", { id: id }));
        else if (a === "delapp") { var ap = apps.filter(function (x) { return x.id === id; })[0]; if (confirm("Delete app " + ap.name + "? Its products stay, they just lose the app label.")) P("/api/admin/app/delete", { id: id }).then(function () { ok("Deleted"); reload(); }).catch(function (x) { C.toast(x.message, true); }); }
        else if (a === "seedapps") { if (confirm("Add 60+ popular apps with logos? Apps you already have are kept.")) C.busy(b, function () { return P("/api/admin/apps/seed", {}).then(function (r) { ok(r.added + " apps added, " + r.assigned + " products placed in apps"); reload(); }); }).catch(function (x) { C.toast(x.message, true); }); }
        else if (a === "cleanapps") { if (!confirm("Delete all apps that have no products? (Customers never see them. You can add the popular apps again later.)")) return; C.busy(b, function () { return P("/api/admin/apps/clean", {}).then(function (r) { ok(r.removed + " empty apps removed"); reload(); }); }); }
        else if (a === "autoapps") C.busy(b, function () { return P("/api/admin/apps/auto-assign", {}).then(function (r) {
          ok(r.assigned + " newly placed · " + r.in_apps + " products are in apps");
          if (r.without_app) C.modal("<h3>" + r.without_app + " products have no app yet</h3><p class=\"muted small\">" + r.assigned + " were just placed and " + r.in_apps + " are already inside an app. These names do not mention any app you have. Add an app with that name (+ App) and press this button again, or pick the app inside the product.</p><ul style=\"max-height:46vh;overflow:auto;padding-left:18px\">" + r.examples.map(function (n) { return "<li>" + esc(n) + "</li>"; }).join("") + (r.without_app > r.examples.length ? "<li>…</li>" : "") + "</ul>");
          else reload();
        }); });
        else if (a === "quickadd") quickAdd();
        else if (a === "newcat") C.formModal("New category", catF, {}, save("/api/admin/category", {}));
        else if (a === "editcat") C.formModal("Edit category", catF, cats.filter(function (c) { return c.id === id; })[0], save("/api/admin/category", { id: id }));
        else if (a === "newprod") C.formModal("New product", prodF, { category_id: id }, save("/api/admin/product", {}));
        else if (a === "editprod") { var fp = findProd(id); C.busy(b, function () { return C.api("GET", "/api/admin/product-desc?id=" + id).then(function (d) { var full = {}; for (var k in fp) full[k] = fp[k]; full.description = d.description; C.formModal("Edit product", prodF, full, save("/api/admin/product", { id: id })); }); }); }
        else if (a === "newvar") C.formModal("New plan", varF(findProd(id).mode), {}, save("/api/admin/variation", { product_id: id }));
        else if (a === "editvar") { var fv = findVar(id); C.formModal("Edit plan", varF(fv[1].mode), Object.assign({}, fv[0], { collect: fv[0].fields || [] }), save("/api/admin/variation", { id: id, product_id: fv[1].id })); }
        else if (a === "inv") inventory(id, findVar(id)[0]);
      };
    });
  };

  function inventory(vid, v) {
    var m = C.modal('<h3>Inventory · ' + esc(v.name) + '</h3><form class="form" id="af"><label class="fld"><span>New items (one per line: account details, link or code)</span><textarea name="text" rows="6" placeholder="email:password"></textarea></label><button class="btn btn-primary" type="submit">Add items</button></form><div id="il" style="margin-top:16px"></div>', { wide: true });
    var load = function () {
      C.api("GET", "/api/admin/inventory?variation_id=" + vid).then(function (d) {
        $("#il", m.el).innerHTML = d.items.length ? '<div class="tbl"><table><tr><th>#</th><th>Content</th><th>Status</th><th></th></tr>' + d.items.map(function (i) {
          return "<tr><td>" + i.id + '</td><td class="mono wrapc">' + esc(i.content) + '</td><td><span class="badge ' + (i.status === "available" ? "b-in" : "b-out") + '">' + i.status + (i.order_id ? " #" + i.order_id : "") + "</span></td><td>" + (i.status === "available" ? '<button class="btn btn-ghost btn-sm" data-del="' + i.id + '">Delete</button>' : "") + "</td></tr>";
        }).join("") + "</table></div>" : '<p class="muted">No items yet.</p>';
      });
    };
    load();
    $("#af", m.el).onsubmit = function (e) {
      e.preventDefault();
      C.busy($("button", e.target), function () {
        return P("/api/admin/inventory", { variation_id: vid, text: e.target.elements.text.value }).then(function (r) {
          C.toast(r.added + " added, " + r.skipped_duplicates + " duplicates skipped" + (r.preorders_fulfilled ? ", " + r.preorders_fulfilled + " pre-orders delivered" : ""));
          e.target.elements.text.value = ""; load();
        });
      });
    };
    m.el.addEventListener("click", function (e) {
      var b = e.target.closest("[data-del]"); if (!b) return;
      P("/api/admin/inventory/delete", { id: parseInt(b.dataset.del, 10) }).then(load).catch(function (x) { C.toast(x.message, true); });
    });
    var x = $(".x", m.el), old = x.onclick; x.onclick = function () { old(); reload(); };
  }

  /* ---------- quick add: product in any app + plans + inventory, in one go ---------- */
  function quickAdd(done) {
    C.api("GET", "/api/staff/meta").then(function (meta) {
      var appOpts = '<option value="0">— no app —</option>' + meta.apps.map(function (a) { return '<option value="' + a.id + '">' + esc(a.name) + "</option>"; }).join("");
      var catOpts = '<option value="0">Auto (same as the app)</option>' + meta.categories.map(function (c) { return '<option value="' + c.id + '">' + esc(c.name) + "</option>"; }).join("");
      var planRow = '<div class="card inner qa-plan" style="margin-top:10px;padding:12px"><div class="grid" style="grid-template-columns:2fr 1fr 1fr 1fr;gap:8px"><label class="fld"><span>Plan name</span><input class="pn" placeholder="1 Month"></label><label class="fld"><span>Price (USD)</span><input class="pp" type="number" step="0.01"></label><label class="fld"><span>Min qty</span><input class="pmin" type="number" value="1"></label><label class="fld"><span>Max qty</span><input class="pmax" type="number" value="1"></label></div>' +
        '<div class="fld"><span>Ask the buyer for, at checkout (tick any)</span>' + C.checksHtml("pco") + '</div>' +
        '<label class="fld"><span>Inventory for this plan (one per line: account, link or code)</span><textarea class="pit" rows="3" placeholder="email:password"></textarea></label><button type="button" class="btn btn-ghost btn-sm qa-rm">Remove plan</button></div>';
      var m = C.modal('<h3>⚡ Quick add product</h3><form class="form" id="qaf"><label class="fld"><span>App (the logo + name will show on this product)</span><select name="app_id">' + appOpts + '</select></label>' +
        '<label class="fld"><span>Category</span><select name="category_id">' + catOpts + '</select></label><label class="fld"><span>Product name</span><input name="name" required></label>' +
        '<label class="fld"><span>Description (your own words: how to activate, warranty…)</span><textarea name="description" rows="4"></textarea></label>' +
        '<div id="qap">' + planRow + '</div><button type="button" class="btn btn-ghost btn-sm" id="qaadd" style="margin-top:10px">+ Add another plan</button><br><br><button class="btn btn-primary" type="submit">Create product</button></form>', { wide: true });
      var f = $("#qaf", m.el);
      $("#qaadd", m.el).onclick = function () { $("#qap", m.el).insertAdjacentHTML("beforeend", planRow); };
      f.onclick = function (e) { var b = e.target.closest(".qa-rm"); if (b && f.querySelectorAll(".qa-plan").length > 1) b.closest(".qa-plan").remove(); };
      f.onsubmit = function (e) {
        e.preventDefault();
        var plans = [].map.call(f.querySelectorAll(".qa-plan"), function (r) {
          return { name: $(".pn", r).value, price: $(".pp", r).value, min_qty: $(".pmin", r).value, max_qty: $(".pmax", r).value, items: $(".pit", r).value, collect: C.checksValue($(".pco", r)) };
        });
        C.busy($("button[type=submit]", f), function () {
          return P("/api/staff/quickadd", { app_id: parseInt(f.elements.app_id.value, 10), category_id: parseInt(f.elements.category_id.value, 10), name: f.elements.name.value, description: f.elements.description.value, plans: plans }).then(function (r) {
            m.close(); C.toast("Created: " + r.plans + " plan(s), " + r.items_added + " item(s) added" + (r.app ? " in " + r.app : "")); (done || reload)();
          });
        });
      };
    }).catch(function (x) { C.toast(x.message, true); });
  }


  /* ---------- reseller (support) ---------- */
  var stat = function (l, v, hint) { return '<div class="card stat"><small>' + l + "</small><b>" + v + "</b>" + (hint ? '<span class="muted small">' + hint + "</span>" : "") + "</div>"; };
  var stBadge = function (s) { return '<span class="badge ' + (s === "completed" || s === "paid" ? "b-in" : s === "refunded" || s === "cancelled" || s === "rejected" ? "b-out" : "b-pre") + '">' + esc(s) + "</span>"; };

  function profileHtml(d, adminView) {
    var t = d.totals;
    var h = '<div class="grid g-3">' + stat("Available to withdraw", money(t.balance), "Confirmed sales minus payouts") + stat("Pending (not confirmed yet)", money(t.pending), "Counted once the order is completed") +
      stat("Total paid out", money(t.paid), t.requested ? money(t.requested) + " requested" : "") + stat("Confirmed earnings", money(t.confirmed)) + stat("Orders sold", t.sales, "Sales value " + money(t.gross)) + stat("Your share", d.user.share + "%", "Store keeps " + d.user.cut + "%") + "</div>";
    h += '<div class="card" style="margin-top:18px"><h3>Products</h3>' + (d.products.length ? '<div class="tbl"><table><tr><th>Product</th><th>Category</th><th>Sold</th><th>Earned</th></tr>' + d.products.map(function (p) {
      return "<tr><td>" + esc(p.name) + (p.active ? "" : ' <span class="badge b-out">hidden</span>') + "</td><td>" + esc(p.category) + "</td><td>" + p.sold + "</td><td>" + money(p.earned) + "</td></tr>";
    }).join("") + "</table></div>" : '<p class="muted">No products yet.</p>') + "</div>";
    h += '<div class="card" style="margin-top:18px"><h3>Recent sales</h3>' + (d.sales.length ? '<div class="tbl"><table><tr><th>Order</th><th>Item</th><th>Qty</th><th>Total</th><th>Your earning</th><th>Status</th><th>Date</th></tr>' + d.sales.map(function (o) {
      return "<tr><td>#" + o.id + "</td><td>" + esc(o.product) + " · " + esc(o.plan) + "</td><td>" + o.qty + "</td><td>" + money(o.total) + "</td><td>" + money(o.earn) + "</td><td>" + stBadge(o.status) + "</td><td>" + dt(o.at) + "</td></tr>";
    }).join("") + "</table></div>" : '<p class="muted">No sales yet.</p>') + "</div>";
    h += '<div class="card" style="margin-top:18px"><div class="orow"><h3>Payouts</h3>' + (adminView ? "" : '<button class="btn btn-primary btn-sm" id="reqpay">Request payout</button>') + "</div>" + (d.payouts.length ? '<div class="tbl"><table><tr><th>#</th><th>Amount</th><th>Pay to</th><th>Status</th><th>Note</th><th>Date</th></tr>' + d.payouts.map(function (x) {
      return "<tr><td>" + x.id + "</td><td>" + money(x.amount) + '</td><td class="wrapc">' + esc(x.note) + "</td><td>" + stBadge(x.status) + "</td><td>" + esc(x.admin_note || "") + "</td><td>" + dt(x.paid_at || x.at) + "</td></tr>";
    }).join("") + "</table></div>" : '<p class="muted">No payouts yet.</p>') + "</div>";
    if (!adminView) {
      h += '<div class="card" style="margin-top:18px"><h3>🔔 Telegram alerts</h3><p class="muted small">' + (d.user.tg_bot ? 'Open <b>@' + esc(d.user.tg_bot) + '</b> in Telegram, press Start, and it shows your Telegram ID. ' : "Ask the owner for the bot name. Open it in Telegram, press Start, and it shows your Telegram ID. ") +
        "Paste the number here and you get a message for every new order on your products and when a payout is paid.</p>" +
        '<div class="orow"><input id="tgid" class="search" inputmode="numeric" placeholder="Your Telegram ID" value="' + esc(d.user.tg || "") + '"><button class="btn btn-primary btn-sm" id="tgsave">Save</button></div></div>';
    }
    return h;
  }

  views.profile = function (el) {
    return C.api("GET", "/api/staff/profile").then(function (d) {
      el.innerHTML = '<p class="muted" style="margin-bottom:14px">' + esc(d.user.email) + " · you earn " + d.user.share + "% of every sale of your products.</p>" + profileHtml(d, false);
      var tgb = $("#tgsave", el);
      if (tgb) tgb.onclick = function () { P("/api/staff/telegram", { chat_id: $("#tgid", el).value }).then(function () { ok("Telegram saved. Check your Telegram for the test message."); }); };
      var b = $("#reqpay", el);
      if (b) b.onclick = function () {
        C.formModal("Request payout", [{ k: "amount", label: "Amount in USD (max " + money(d.totals.balance) + ")", type: "number", step: "0.01", def: d.totals.balance }, { k: "note", label: "Where should we pay you? (UPI id, bank, wallet…)" }], {},
          function (v) { return P("/api/staff/payout", v).then(function () { ok("Payout requested"); reload(); }); });
      };
    });
  };

  views.mine = function (el) {
    return Promise.all([C.api("GET", "/api/staff/profile"), C.api("GET", "/api/admin/catalog"), C.api("GET", "/api/staff/meta")]).then(function (r) {
      var cats = r[1].categories, meta = r[2], mine = {};
      var vars = {}, prods = {};
      cats.forEach(function (c) { c.products.forEach(function (p) { if (p.owner_id) { prods[p.id] = p; p.variations.forEach(function (v) { vars[v.id] = [v, p]; }); } }); });
      var ids = Object.keys(prods);
      var h = '<div class="orow" style="margin-bottom:14px"><h3>My products</h3><span><button class="btn btn-primary btn-sm" data-a="quickadd">⚡ Quick add</button> <button class="btn btn-ghost btn-sm" data-a="newprod">+ Product</button></span></div>';
      h += '<p class="muted" style="margin-bottom:14px">Add a product, give it plans with prices, then add inventory (accounts / codes, one per line). Delivery is automatic when someone buys.</p>';
      ids.forEach(function (id) {
        var p = prods[id];
        h += '<div class="card" style="margin-bottom:14px"><div class="orow"><div class="mhead" style="margin:0">' + C.icon(p, 44) + "<div><b>" + esc(p.name) + "</b>" + (p.active ? "" : ' <span class="badge b-out">hidden</span>') + '</div></div><div><button class="btn btn-ghost btn-sm" data-a="editprod" data-id="' + p.id + '">Edit</button> <button class="btn btn-ghost btn-sm" data-a="newvar" data-id="' + p.id + '">+ Plan</button></div></div>';
        if (p.variations.length) h += '<div class="tbl"><table><tr><th>Plan</th><th>Price</th><th>Qty</th><th>In stock</th><th></th></tr>' + p.variations.map(function (v) {
          var COLLECT_LABEL = { email: "✉ Email", password: "🔑 Password", phone: "☎ Phone", note: "📝 Details" };
          return "<tr><td>" + esc(v.name) + (v.active ? "" : " <small>(hidden)</small>") + ((v.fields || []).length ? ' <span class="badge b-low">' + v.fields.map(function (x) { return COLLECT_LABEL[x]; }).join(" + ") + "</span>" : "") + "</td><td>" + money(v.price) + "</td><td>" + v.min_qty + "–" + v.max_qty + "</td><td>" + v.available + '</td><td><button class="btn btn-ghost btn-sm" data-a="editvar" data-id="' + v.id + '">Edit</button> <button class="btn btn-primary btn-sm" data-a="inv" data-id="' + v.id + '">Inventory</button></td></tr>';
        }).join("") + "</table></div>";
        h += "</div>";
      });
      if (!ids.length) h += '<div class="empty">You have no products yet. Click “+ Product”.</div>';
      el.innerHTML = h;
      var prodF = [{ k: "category_id", label: "Category", type: "select", options: meta.categories.map(function (c) { return [c.id, c.name]; }) },
        { k: "app_id", label: "App (optional)", type: "select", options: [[0, "— no app —"]].concat(meta.apps.map(function (a) { return [a.id, a.name]; })), def: 0 },
        { k: "name", label: "Product name" }, { k: "description", label: "Description (activation steps etc.)", type: "textarea", rows: 5 },
        { k: "image", label: "Image (optional)", type: "image" }, { k: "active", label: "Visible", type: "checkbox", def: 1 }];
      var varF = [{ k: "name", label: "Plan name (1 Month, 1 Year…)" }, { k: "price", label: "Price (USD)", type: "number", step: "0.01" }, { k: "min_qty", label: "Min qty", type: "number", def: 1 }, { k: "max_qty", label: "Max qty", type: "number", def: 1 },
        { k: "collect", label: "Ask the buyer for, at checkout (tick any; leave empty for nothing)", type: "checks", options: C.COLLECT_OPTS, help: "Delivery is made on what the buyer enters. Details = a free message box (about 200 words)." },
        { k: "active", label: "Visible", type: "checkbox", def: 1 }];
      var save = function (path, extra) { return function (v) { return P(path, Object.assign({}, v, extra)).then(function () { ok(); reload(); }); }; };
      el.onclick = function (e) {
        var b = e.target.closest("[data-a]"); if (!b) return;
        var a = b.dataset.a, id = parseInt(b.dataset.id, 10);
        if (a === "quickadd") quickAdd();
        else if (a === "newprod") C.formModal("New product", prodF, {}, save("/api/staff/product", {}));
        else if (a === "editprod") C.busy(b, function () { return C.api("GET", "/api/admin/product-desc?id=" + id).then(function (d) { var full = Object.assign({}, prods[id], { description: d.description }); C.formModal("Edit product", prodF, full, save("/api/staff/product", { id: id })); }); });
        else if (a === "newvar") C.formModal("New plan", varF, {}, save("/api/staff/variation", { product_id: id }));
        else if (a === "editvar") C.formModal("Edit plan", varF, Object.assign({}, vars[id][0], { collect: vars[id][0].fields || [] }), save("/api/staff/variation", { id: id, product_id: vars[id][1].id }));
        else if (a === "inv") inventory(id, vars[id][0]);
      };
    });
  };

  views.resellers = function (el) {
    return C.api("GET", "/api/admin/resellers").then(function (d) {
      var h = '<div class="card"><h3>Resellers (support accounts)</h3><p class="muted">Make a user “support” in the Users tab. “Store keeps” is your cut of each sale; the reseller earns the rest.</p>';
      h += d.resellers.length ? '<div class="tbl"><table><tr><th>Reseller</th><th>Products</th><th>Sales</th><th>Sales value</th><th>Store keeps</th><th>Confirmed</th><th>Pending</th><th>Paid</th><th>Owed now</th><th></th></tr>' + d.resellers.map(function (u) {
        return "<tr><td>" + esc(u.email) + "</td><td>" + u.products + "</td><td>" + u.sales + "</td><td>" + money(u.gross) + "</td><td>" + u.cut + "%</td><td>" + money(u.confirmed) + "</td><td>" + money(u.pending) + "</td><td>" + money(u.paid) + "</td><td><b>" + money(u.balance) + '</b></td><td><button class="btn btn-ghost btn-sm" data-a="view" data-id="' + u.id + '">Profile</button> <button class="btn btn-ghost btn-sm" data-a="cut" data-id="' + u.id + '" data-cut="' + u.cut + '">Set cut %</button></td></tr>';
      }).join("") + "</table></div>" : '<p class="muted">No support accounts yet.</p>';
      h += "</div>";
      h += '<div class="card" style="margin-top:18px"><h3>Payout requests</h3>' + (d.requests.length ? '<div class="tbl"><table><tr><th>#</th><th>Reseller</th><th>Amount</th><th>Pay to</th><th>Date</th><th></th></tr>' + d.requests.map(function (x) {
        return "<tr><td>" + x.id + "</td><td>" + esc(x.email) + "</td><td><b>" + money(x.amount) + '</b></td><td class="wrapc">' + esc(x.note) + "</td><td>" + dt(x.at) + '</td><td><button class="btn btn-primary btn-sm" data-a="pay" data-id="' + x.id + '">Mark paid</button> <button class="btn btn-ghost btn-sm" data-a="rej" data-id="' + x.id + '">Reject</button></td></tr>';
      }).join("") + "</table></div>" : '<p class="muted">No pending requests.</p>') + "</div>";
      el.innerHTML = h;
      el.onclick = function (e) {
        var b = e.target.closest("[data-a]"); if (!b) return;
        var a = b.dataset.a, id = parseInt(b.dataset.id, 10), err = function (x) { C.toast(x.message, true); };
        if (a === "cut") C.formModal("Store keeps (%)", [{ k: "cut", label: "Percent of each sale the store keeps (0–100). The reseller gets the rest. Applies to new sales only.", type: "number", def: parseInt(b.dataset.cut, 10) }], {}, function (v) { return P("/api/admin/reseller/cut", { id: id, cut: v.cut }).then(function () { ok(); reload(); }); });
        else if (a === "view") C.api("GET", "/api/admin/reseller?id=" + id).then(function (p) { var m = C.modal("<h3>" + esc(p.user.email) + "</h3>" + profileHtml(p, true), { wide: true }); }).catch(err);
        else if (a === "pay") { if (confirm("Mark as paid? Do this after you have sent the money.")) P("/api/admin/payout/pay", { id: id }).then(function () { ok("Marked paid"); reload(); }).catch(err); }
        else if (a === "rej") C.formModal("Reject payout", [{ k: "note", label: "Reason (shown to the reseller)" }], {}, function (v) { return P("/api/admin/payout/reject", { id: id, note: v.note }).then(function () { ok(); reload(); }); });
      };
    });
  };

  /* ---------- users ---------- */
  views.users = function (el) {
    return C.api("GET", "/api/admin/users").then(function (d) {
      el.innerHTML = '<div class="tbl card"><table><tr><th>#</th><th>Email</th><th>Balance</th><th>Joined</th><th></th></tr>' + d.users.map(function (u) {
        return "<tr><td>" + u.id + "</td><td>" + esc(u.email) + (u.is_admin ? ' <span class="badge b-pre">admin</span>' : "") + (u.is_support ? ' <span class="badge b-in">support</span>' : "") + (u.blocked ? ' <span class="badge b-out">blocked</span>' : "") + "</td><td>" + money(u.balance) + "</td><td>" + dt(u.created_at) +
          '</td><td><button class="btn btn-ghost btn-sm" data-a="adj" data-id="' + u.id + '">Adjust balance</button> <button class="btn btn-ghost btn-sm" data-a="rst" data-id="' + u.id + '">Reset link</button> <button class="btn btn-ghost btn-sm" data-a="sup" data-id="' + u.id + '" data-on="' + (u.is_support ? 0 : 1) + '">' + (u.is_support ? "Remove support" : "Make support") + '</button> <button class="btn btn-ghost btn-sm" data-a="blk" data-id="' + u.id + '" data-b="' + (u.blocked ? 0 : 1) + '">' + (u.blocked ? "Unblock" : "Block") + "</button></td></tr>";
      }).join("") + "</table></div>";
      el.onclick = function (e) {
        var b = e.target.closest("[data-a]"); if (!b) return;
        var id = parseInt(b.dataset.id, 10);
        if (b.dataset.a === "adj") C.formModal("Adjust balance", [{ k: "amount", label: "Amount in USD (+ to add, − to deduct)", type: "number", step: "0.01" }, { k: "reason", label: "Reason", def: "adjust" }], {}, function (v) { return P("/api/admin/user/adjust", { id: id, amount: v.amount, reason: v.reason }).then(function () { ok(); reload(); }); });
        else if (b.dataset.a === "rst") P("/api/admin/user/reset-link", { id: id }).then(function (d) { C.formModal("Password reset link", [{ k: "l", label: "Send this link to " + d.email + " (valid for " + d.valid_minutes + " minutes, single use)" }], { l: location.origin + d.path }, function () { return Promise.resolve(); }); }).catch(function (x) { C.toast(x.message, true); });
        else if (b.dataset.a === "sup") P("/api/admin/user/support", { id: id, on: parseInt(b.dataset.on, 10) }).then(function () { ok(); reload(); }).catch(function (x) { C.toast(x.message, true); });
        else P("/api/admin/user/block", { id: id, blocked: parseInt(b.dataset.b, 10) }).then(function () { ok(); reload(); }).catch(function (x) { C.toast(x.message, true); });
      };
    });
  };

  /* ---------- supplier API keys ---------- */
  function supChip(i) {
    var t = { queued: ["b-low", "Queued to send"], sent: ["b-low", "Sent · waiting for delivery"], delivered: ["b-in", "Delivered by supplier"], failed: ["b-out", "Failed · customer refunded"], attention: ["b-out", "Needs attention"] }[i.status] || ["b-low", i.status];
    return '<span class="badge ' + t[0] + '">' + t[1] + "</span>" + (i.error ? '<div class="muted small">' + esc(i.error) + "</div>" : "");
  }

  views.suppliers = function (el) {
    return C.api("GET", "/api/admin/suppliers").then(function (d) {
      var F = function (editing) {
        return [{ k: "name", label: "Supplier name" },
          { k: "kind", label: "API type", type: "select", options: [["prodseller", "ProdSeller (full order forwarding)"], ["buyer", "Shopper Stop 2.0 (new project: Buyer API, canboso: key + product_id purchase)"], ["generic", "Other (catalog import only)"]], def: "prodseller" },
          { k: "base_url", label: "API base URL", help: "ProdSeller: https://prodseller.com/v1 (do not add /balance here). Buyer API: https://canboso.com (no path)" },
          { k: "rate", label: "Supplier currency units per 1 USD (needed for Buyer API, e.g. 26000 for VND)", type: "number", step: "any", help: "Prices from the supplier are divided by this to get USD. Leave empty if the supplier already prices in USD." },
          { k: "auth_mode", label: "Authentication", type: "select", options: [["header", "API key in a header"], ["bearer", "Authorization: Bearer key"]] },
          { k: "auth_header", label: "Header name (header mode)", def: "X-API-Key" },
          { k: "api_key", label: editing ? "API key (leave blank to keep the saved key)" : "API key", type: "password", help: "Stored on the server only. It is never shown again after saving." },
          { k: "markup", label: "Your markup % added to the supplier price", type: "number", step: "0.1", def: 20, help: "Applied to every product that comes in automatically." },
          { k: "auto_sync", label: "Bring in ALL its products automatically and keep prices and stock fresh (every 10 minutes)", type: "checkbox", def: 1 },
          { k: "active", label: "Enabled", type: "checkbox", def: 1 }];
      };
      el.innerHTML = '<div class="bar"><button class="btn btn-primary btn-sm" id="ns">+ Add supplier</button></div>' +
        (d.suppliers.length ? '<div class="tbl card"><table><tr><th>Name</th><th>Base URL</th><th>Key</th><th>Status</th><th>Products</th><th></th></tr>' + d.suppliers.map(function (x) {
          return "<tr><td>" + esc(x.name) + '</td><td class="mono wrapc">' + esc(x.base_url) + '</td><td class="mono">' + (x.has_key ? esc(x.key_hint) : '<span class="muted">none</span>') + '</td><td><span class="badge ' + (x.active ? "b-in" : "b-out") + '">' + (x.active ? "enabled" : "off") + '</span></td><td class="small">' + (x.synced_at ? esc(x.sync_note) + '<br><span class="muted">' + dt(x.synced_at) + "</span>" : '<span class="muted">' + (x.active && x.auto_sync ? "syncing soon…" : "not synced") + "</span>") + '</td><td>' +
            '<button class="btn btn-primary btn-sm" data-a="sync" data-id="' + x.id + '">Sync now</button> <button class="btn btn-ghost btn-sm" data-a="imp" data-id="' + x.id + '">Import (manual)</button> <button class="btn btn-ghost btn-sm" data-a="bal" data-id="' + x.id + '">Balance</button> <button class="btn btn-ghost btn-sm" data-a="test" data-id="' + x.id + '">Test</button> <button class="btn btn-ghost btn-sm" data-a="edit" data-id="' + x.id + '">Edit</button> <button class="btn btn-ghost btn-sm" data-a="del" data-id="' + x.id + '">Delete</button></td></tr>';
        }).join("") + "</table></div>" : '<div class="empty">No supplier connected yet.</div>') +
        '<p class="muted small" style="margin-top:12px">Add the API key given by your supplier and save: every product it offers is brought in automatically (no manual import) and refreshed every 10 minutes. Use Test to check the connection: it sends one read-only GET request (for example /balance) and shows the response. Keys are stored on the server and are never displayed again.</p>';
      C.api("GET", "/api/admin/supplier-orders").then(function (so) {
        var h = '<h3 style="margin:22px 0 8px">Orders sent to suppliers</h3>' + (so.items.length ? '<div class="tbl card"><table><tr><th>Order</th><th>Item</th><th>Supplier</th><th>Status</th><th>Cost</th><th>Profit</th><th></th></tr>' + so.items.map(function (i) {
          return "<tr><td>#" + i.order_id + "</td><td>" + esc(i.product_name) + " · " + esc(i.plan_name) + "</td><td>" + esc(i.sname) + "</td><td>" + supChip(i) + "</td><td>" + money(i.cost) + "</td><td>" + money(i.total - i.cost) + "</td><td>" +
            (i.status === "attention" ? '<button class="btn btn-primary btn-sm" data-r="' + i.id + '">Retry</button>' : "") + "</td></tr>";
        }).join("") + "</table></div>" : '<div class="empty">No order has been sent to a supplier yet.</div>');
        var box = document.createElement("div"); box.innerHTML = h; el.appendChild(box);
        box.onclick = function (e) { var b = e.target.closest("[data-r]"); if (b) P("/api/admin/supplier-order/retry", { id: +b.dataset.r }).then(function () { ok("Sent again"); reload(); }); };
      });
      $("#ns", el).onclick = function () { C.formModal("Add supplier", F(false), {}, function (v) { return P("/api/admin/supplier", v).then(function () { ok(); reload(); }); }); };
      el.onclick = function (e) {
        var b = e.target.closest("[data-a]"); if (!b) return;
        var id = parseInt(b.dataset.id, 10), x = d.suppliers.filter(function (s) { return s.id === id; })[0];
        if (b.dataset.a === "edit") C.formModal("Edit supplier", F(true), x, function (v) { v.id = id; return P("/api/admin/supplier", v).then(function () { ok(); reload(); }); });
        else if (b.dataset.a === "del") { if (confirm("Delete " + x.name + " and its saved key?")) P("/api/admin/supplier/delete", { id: id }).then(function () { ok("Deleted"); reload(); }); }
        else if (b.dataset.a === "sync") P("/api/admin/supplier/sync", { id: id }).then(function () { ok("Syncing… refresh in a minute"); setTimeout(reload, 8000); }).catch(function (e2) { C.toast(e2.message, true); });
        else if (b.dataset.a === "imp") importFlow(x);
        else if (b.dataset.a === "bal") P("/api/admin/supplier/balance", { id: id }).then(function (t) { C.toast("Supplier balance: $" + t.balance + (t.username ? " (" + t.username + ")" : "")); });
        else C.formModal("Test " + x.name, [{ k: "path", label: "Path to call (GET)", def: x.kind === "buyer" ? "/api/v2/telegram-buyer/products" : "/balance" }], { path: x.kind === "buyer" ? "/api/v2/telegram-buyer/products" : "/balance" }, function (v) {
          return P("/api/admin/supplier/test", { id: id, path: v.path }).then(function (t) {
            C.modal("<h3>Response " + t.status + (t.ok ? " ✓" : "") + '</h3>' + (t.status === 404 ? '<div class="note">This path does not exist on the supplier. Use <b>Import products</b> to search for the catalog path automatically, or check the base URL (many suppliers use a prefix such as /api/reseller).</div>' : "") + '<p class="muted small">' + esc(t.content_type) + (t.keys ? " · keys: " + esc(Array.isArray(t.keys) ? t.keys.join(", ") : t.keys) : "") + '</p><pre class="deliv">' + esc(t.preview) + "</pre>", { wide: true });
          });
        });
      };
    });
  };

  function importFlow(sup) {
    var m = C.modal('<h3>Import products · ' + esc(sup.name) + '</h3><p class="muted small">Step 1: find the catalog endpoint. Step 2: preview. Step 3: import. Imported products are created as manual-delivery plans; prices = supplier cost + your markup. Re-importing refreshes price and stock only.</p>' +
      '<div id="fd"><button class="btn btn-primary btn-sm" id="find">Find catalog automatically</button></div><form class="form" id="imf" style="margin-top:14px" hidden>' +
      '<label class="fld"><span>Catalog path</span><input name="path" required></label>' +
      '<label class="fld"><span>Markup % added to supplier price</span><input name="markup" type="number" min="0" max="1000" step="0.1" value="20"></label>' +
      '<label class="fld"><span>Supplier prices are in</span><select name="cents"><option value="0">Dollars (e.g. 4.99)</option><option value="1">Cents (e.g. 499)</option></select></label>' +
      '<button class="btn btn-ghost" type="submit">Preview</button></form><div id="pv" style="margin-top:14px"></div>', { wide: true });
    var form = $("#imf", m.el), run = function (dry) {
      var f = form.elements;
      return P("/api/admin/supplier/import", { id: sup.id, path: f.path.value.trim(), markup: parseFloat(f.markup.value) || 0, cents: f.cents.value === "1", dry: dry });
    };
    var show = function (path) { form.hidden = false; form.elements.path.value = path; };
    $("#find", m.el).onclick = function () {
      var b = this;
      C.busy(b, function () {
        return P("/api/admin/supplier/discover", { id: sup.id }).then(function (d) {
          if (!d.found.length) { $("#fd", m.el).innerHTML = '<div class="note">No catalog found automatically. Enter the products path from your supplier\'s documentation below.</div>'; show(sup.kind === "buyer" ? "/api/v2/telegram-buyer/products" : "/products"); return; }
          $("#fd", m.el).innerHTML = '<p>Found: ' + d.found.map(function (x) { return '<button type="button" class="btn btn-ghost btn-sm" data-path="' + esc(x.path) + '">' + esc(x.path) + " (" + x.count + " products)</button>"; }).join(" ") + "</p>";
          show(d.found[0].path);
          $("#fd", m.el).onclick = function (e) { var p = e.target.closest("[data-path]"); if (p) show(p.dataset.path); };
        });
      });
    };
    form.onsubmit = function (e) {
      e.preventDefault();
      C.busy($("button", form), function () {
        return run(true).then(function (d) {
          $("#pv", m.el).innerHTML = "<b>" + d.total + " products found.</b> Sample:" + '<div class="tbl"><table><tr><th>Category</th><th>Name</th><th>Cost</th><th>Your price</th><th>Stock</th></tr>' + d.preview.map(function (i) {
            return "<tr><td>" + esc(i.category) + "</td><td>" + esc(i.name) + "</td><td>" + money(i.cost / 100) + "</td><td>" + money(i.price / 100) + "</td><td>" + i.stock + (i.stock_note ? " <small>(" + esc(i.stock_note) + ")</small>" : "") + "</td></tr>";
          }).join("") + '</table></div><p class="muted small">Check that prices look right (dollars vs cents). Stock reported only as available/unavailable is set to 1 or 0; edit it afterwards if needed.</p><button class="btn btn-primary" id="go">Import all ' + d.total + " products</button>";
          $("#go", m.el).onclick = function () {
            C.busy(this, function () { return run(false).then(function (r) { C.toast(r.created + " added, " + r.updated + " updated, " + r.images + " images"); m.close(); reload(); }); });
          };
        });
      });
    };
  }

  /* ---------- activity log ---------- */
  /* ---------- AI video generator (Agnes AI). The API key stays on the server: this page only sees "saved ••••1234". ---------- */
  views.notices = function (el) {
    function draw() {
      return C.api("GET", "/api/admin/notices").then(function (d) {
        el.innerHTML = '<div class="card"><h3>🔔 Send a notification to all users</h3><p class="muted small">It shows on the bell in every logged-in user\'s header with a red badge until they open it. Kept for 30 days.</p>' +
          '<label class="fld"><span>Title (max 80)</span><input id="nt" maxlength="80" placeholder="e.g. 🎉 Netflix price dropped!"></label>' +
          '<label class="fld"><span>Message (optional, max 500)</span><textarea id="nb" rows="4" maxlength="500" placeholder="Short and useful: what changed and what to do"></textarea></label>' +
          '<label class="fld"><span>Link (optional)</span><input id="nl" placeholder="plans.html  or  https://…"></label>' +
          '<button class="btn btn-primary" id="nsend">Send to everyone</button></div>' +
          '<div class="card" style="margin-top:18px"><h3>Sent</h3>' + (d.items.length ? '<div class="tbl"><table><tr><th>Date</th><th>Title</th><th>Message</th><th></th></tr>' + d.items.map(function (n) {
            return "<tr><td>" + dt(n.at) + "</td><td>" + esc(n.title) + '</td><td class="wrapc">' + esc(n.body) + (n.link ? ' <span class="muted">→ ' + esc(n.link) + "</span>" : "") + '</td><td><button class="btn btn-sm" data-del="' + n.id + '">Delete</button></td></tr>';
          }).join("") + "</table></div>" : '<p class="muted">Nothing sent yet.</p>') + "</div>";
        $("#nsend", el).onclick = function () {
          var t = $("#nt", el).value.trim();
          if (!t) return C.toast("Write a title", true);
          if (!confirm("Send this to ALL users?")) return;
          P("/api/admin/notice", { title: t, body: $("#nb", el).value, link: $("#nl", el).value }).then(function () { ok("Sent"); draw(); });
        };
        el.querySelectorAll("[data-del]").forEach(function (b) { b.onclick = function () { P("/api/admin/notice/delete", { id: +b.dataset.del }).then(draw); }; });
      });
    }
    return draw();
  };

  views.aivideo = function (el) {
    var G = "/api/admin/aivideo", timers = [];
    var stop = function () { timers.forEach(clearInterval); timers = []; };
    return C.api("GET", G).then(function (d) {
      var sel = function (id, rows, cur) { return '<select id="' + id + '">' + rows.map(function (r) { return '<option value="' + esc(r[0]) + '"' + (r[0] === cur ? " selected" : "") + ">" + esc(r[1]) + "</option>"; }).join("") + "</select>"; };
      var st = d.status, badge = st ? '<span class="badge ' + (st.ok ? "b-in" : "b-out") + '">' + (st.ok ? "Connected" : "Not connected") + "</span> <span class=\"muted small\">" + esc(st.message) + " · " + dt(st.at) + "</span>" : '<span class="badge b-low">Not tested yet</span>';
      el.innerHTML = '<div class="aiv-hero"><div><h3>🎬 AI Video Generator</h3><p>Promotional videos for Vault OTT with your real logo, app pictures and prices. Provider: <b>' + esc(d.provider) + "</b></p></div>" +
        '<label class="aiv-sw"><input type="checkbox" id="av_on"' + (d.enabled ? " checked" : "") + '><span>' + (d.enabled ? "Enabled" : "Disabled") + "</span></label></div>" +
        '<div class="card aiv-card"><h4>API connection</h4><div class="aiv-row"><label class="fld"><span>Agnes AI API key</span><input type="password" id="av_key" autocomplete="off" placeholder="' + esc(d.key_hint ? d.key_hint + " (type to replace)" : "Paste your API key") + '"></label>' +
        '<button class="btn btn-primary" id="av_save">Save API key</button><button class="btn btn-ghost" id="av_test">Test API connection</button></div>' +
        '<div class="aiv-stat" id="av_stat">' + badge + (d.key_from_env ? ' <span class="muted small">(key comes from the server environment)</span>' : "") + '</div>' +
        '<p class="muted small">The key is stored on the server only and is never sent back to this page. The test sends a deliberately invalid request that Agnes rejects before any billing: a wrong key answers 401/403, a valid key answers 400.</p></div>' +
        '<div class="card aiv-card" id="av_form"' + (d.enabled ? "" : ' style="opacity:.55;pointer-events:none"') + '><h4>Create a video</h4>' +
        '<label class="fld"><span>Video prompt (what should the video show?)</span><textarea id="av_prompt" rows="4" maxlength="1500" placeholder="e.g. Fast-paced reel: Netflix, Prime and Spotify tiles fly in, price drops to $2, big text: Premium subscriptions at lowest price"></textarea></label>' +
        '<div class="aiv-grid"><label class="fld"><span>Website URL</span><input id="av_site" value="' + esc(d.site_url) + '"></label>' +
        '<label class="fld"><span>Model / quality</span>' + sel("av_model", d.models.map(function (m) { return [m.id, m.label]; }), "agnes-video-2.5-flash") + "</label>" +
        '<label class="fld"><span>Resolution</span><select id="av_size"></select></label>' +
        '<label class="fld"><span>Aspect ratio</span>' + sel("av_aspect", d.aspects.map(function (a) { return [a.id, a.label]; }), "9:16") + "</label>" +
        '<label class="fld"><span>Duration</span>' + sel("av_secs", d.seconds.map(function (s) { return [s, s + " seconds"]; }), "8") + "</label></div>" +
        '<div class="fld"><span>Featured apps (their real logos and lowest plan price go into the video)</span><div class="aiv-apps" id="av_apps">' + (d.apps.length ? d.apps.map(function (a) {
          return '<label class="aiv-app"><input type="checkbox" value="' + a.id + '"><img src="' + esc(a.image) + '" alt=""><span>' + esc(a.name) + "</span></label>";
        }).join("") : '<span class="muted small">No app pictures yet. Add apps in Catalog &amp; inventory.</span>') + '</div><small class="muted" id="av_cap"></small></div>' +
        '<label class="aiv-chk"><input type="checkbox" id="av_hero"> Also use the website hero picture as a backdrop</label>' +
        '<div class="aiv-actions"><button class="btn btn-primary" id="av_go">🎬 Generate video</button><small class="muted">The Vault logo is always included. Brand look: dark navy, black, electric blue and silver. 4:5 is not offered because the Agnes API does not support it (3:4 is the closest).</small></div></div>' +
        '<h4 style="margin:26px 0 10px">Generated videos</h4><div id="av_list"></div>';

      var model = $("#av_model", el), size = $("#av_size", el), cap = $("#av_cap", el);
      var M = function () { return d.models.filter(function (m) { return m.id === model.value; })[0]; };
      var onModel = function () {
        size.innerHTML = M().sizes.map(function (s) { return "<option>" + s + "</option>"; }).join("");
        cap.textContent = "Up to " + (M().max_images - 1) + " apps with this model (one picture slot is the logo).";
      };
      model.onchange = onModel; onModel();
      $("#av_apps", el).onchange = function (e) {
        var on = [].slice.call(document.querySelectorAll("#av_apps input:checked"));
        var lim = M().max_images - 1 - ($("#av_hero", el).checked ? 1 : 0);
        if (on.length > lim) { e.target.checked = false; C.toast("Maximum " + lim + " apps for this model", true); }
      };

      $("#av_on", el).onchange = function () {
        var on = this.checked;
        P(G + "/enable", { enabled: on }).then(function () { ok(on ? "AI Video Generator enabled" : "AI Video Generator disabled"); reload(); }).catch(function (e) { C.toast(e.message, true); });
      };
      var shown = function (r) { $("#av_stat", el).innerHTML = '<span class="badge ' + (r.ok ? "b-in" : "b-out") + '">' + (r.ok ? "Connected" : "Not connected") + '</span> <span class="muted small">' + esc(r.message) + "</span>"; };
      $("#av_save", el).onclick = function () {
        var v = $("#av_key", el).value.trim();
        if (!v) { C.toast("Paste the API key first", true); return; }
        C.busy(this, function () { return P(G + "/key", { api_key: v }).then(function (r) { $("#av_key", el).value = ""; shown(r.test); ok("API key saved"); }); });
      };
      $("#av_test", el).onclick = function () { C.busy(this, function () { return P(G + "/test", {}).then(shown); }); };

      var fmt = function (v) {
        var pr = { queued: "Queued", in_progress: "Generating", completed: "Ready", failed: "Failed" }[v.status] || v.status;
        var media = v.ready ? '<video controls playsinline preload="metadata" src="' + (v.has_file ? G + "/file?id=" + v.id : esc(v.url)) + '"></video>' :
          v.status === "failed" ? '<div class="aiv-fail">' + esc(v.error || "Generation failed") + "</div>" :
          '<div class="aiv-prog"><div class="aiv-bar"><i style="width:' + Math.max(4, v.progress) + '%"></i></div><b>' + v.progress + "%</b><small>" + pr + "… this takes a few minutes. You can leave this page open.</small></div>";
        return '<div class="card aiv-item" data-id="' + v.id + '" data-st="' + v.status + '"><div class="aiv-media ar-' + v.aspect_ratio.replace(":", "x") + '">' + media + '</div><div class="aiv-meta"><span class="badge ' + (v.status === "completed" ? "b-in" : v.status === "failed" ? "b-out" : "b-low") + '">' + pr + "</span>" +
          '<p class="aiv-p">' + esc(v.prompt) + '</p><small class="muted">' + esc(v.model) + " · " + v.seconds + "s · " + esc(v.size) + " · " + esc(v.aspect_ratio) + " · " + dt(v.created_at) + "</small>" +
          '<div class="aiv-btns">' + (v.ready ? '<a class="btn btn-primary btn-sm" href="' + (v.has_file ? G + "/file?id=" + v.id + "&dl=1" : esc(v.url)) + '"' + (v.has_file ? "" : ' target="_blank" rel="noopener"') + (v.has_file ? " download" : "") + ">⬇ Download</a>" : "") + '<button class="btn btn-ghost btn-sm" data-del="' + v.id + '">Delete</button></div></div></div>';
      };
      var draw = function (list) {
        $("#av_list", el).innerHTML = list.length ? '<div class="aiv-list">' + list.map(fmt).join("") + "</div>" : '<div class="empty">No videos yet. Write a prompt above and press Generate.</div>';
        stop();
        list.filter(function (v) { return v.status === "queued" || v.status === "in_progress"; }).forEach(function (v) {
          timers.push(setInterval(function () {
            if (!document.body.contains(el)) { stop(); return; }
            C.api("GET", G + "/status?id=" + v.id).then(function (n) {
              if (n.status !== v.status || n.progress !== v.progress) {
                var cur = d.videos.map(function (x) { return x.id === n.id ? n : x; }); d.videos = cur; draw(cur);
              }
            }).catch(function () {});
          }, 4000));
        });
      };
      draw(d.videos);
      $("#av_list", el).onclick = function (e) {
        var b = e.target.closest("[data-del]"); if (!b) return;
        if (!confirm("Delete this video? This cannot be undone.")) return;
        C.busy(b, function () { return P(G + "/delete", { id: parseInt(b.dataset.del, 10) }).then(function () { d.videos = d.videos.filter(function (x) { return x.id !== parseInt(b.dataset.del, 10); }); draw(d.videos); ok("Video deleted"); }); });
      };
      $("#av_go", el).onclick = function () {
        var apps = [].slice.call(document.querySelectorAll("#av_apps input:checked")).map(function (i) { return parseInt(i.value, 10); });
        var body = { prompt: $("#av_prompt", el).value, site_url: $("#av_site", el).value.trim(), model: model.value, size: size.value, aspect_ratio: $("#av_aspect", el).value, seconds: $("#av_secs", el).value, app_ids: apps, use_hero: $("#av_hero", el).checked };
        C.busy(this, function () { return P(G + "/generate", body).then(function () { ok("Video generation started"); return C.api("GET", G).then(function (n) { d.videos = n.videos; draw(d.videos); }); }); });
      };
    });
  };

  views.audit = function (el) {
    return C.api("GET", "/api/admin/audit").then(function (d) {
      el.innerHTML = d.audit.length ? '<div class="tbl card"><table><tr><th>Time</th><th>Admin</th><th>Action</th><th>Detail</th></tr>' + d.audit.map(function (a) {
        return "<tr><td>" + dt(a.created_at) + "</td><td>" + esc(a.admin || "") + '</td><td class="mono">' + esc(a.action) + "</td><td>" + esc(a.detail) + "</td></tr>";
      }).join("") + "</table></div>" : '<div class="empty">No activity yet.</div>';
    });
  };

  /* ---------- coupons ---------- */
  views.coupons = function (el) {
    return C.api("GET", "/api/admin/coupons").then(function (d) {
      el.innerHTML = '<div class="bar"><button class="btn btn-primary btn-sm" id="nc">+ Coupon</button></div>' + (d.coupons.length ? '<div class="tbl card"><table><tr><th>Code</th><th>Discount</th><th>Used</th><th>Status</th><th></th></tr>' + d.coupons.map(function (c) {
        return "<tr><td class=\"mono\">" + esc(c.code) + "</td><td>" + c.percent + "%</td><td>" + c.uses + "/" + c.max_uses + '</td><td><span class="badge ' + (c.active ? "b-in" : "b-out") + '">' + (c.active ? "active" : "off") + '</span></td><td><button class="btn btn-ghost btn-sm" data-id="' + c.id + '" data-c="' + c.code + '" data-p="' + c.percent + '" data-on="' + (c.active ? 0 : 1) + '">' + (c.active ? "Disable" : "Enable") + "</button></td></tr>";
      }).join("") + "</table></div>" : '<div class="empty">No coupons.</div>') + '<p class="muted small" style="margin-top:12px">Each user can use a given coupon only once.</p>';
      $("#nc", el).onclick = function () { C.formModal("New coupon", [{ k: "code", label: "Code" }, { k: "percent", label: "Discount %", type: "number", def: 10 }, { k: "max_uses", label: "Maximum number of uses", type: "number", def: 1 }], {}, function (v) { return P("/api/admin/coupon", v).then(function () { ok(); reload(); }); }); };
      el.onclick = function (e) { var b = e.target.closest("[data-id]"); if (b) P("/api/admin/coupon", { id: +b.dataset.id, code: b.dataset.c, percent: +b.dataset.p, active: +b.dataset.on }).then(function () { ok(); reload(); }); };
    });
  };

  /* ---------- settings ---------- */
  views.settings = function (el) {
    return C.api("GET", "/api/admin/settings").then(function (r) {
      var s = r.settings, H = r.secret_hints || {};
      var F = [
        { k: "store_name", label: "Store name" },
        { k: "methods_enabled", label: "Enabled payment methods", help: "Comma-separated: upi,binance_id,usdt_bep20" },
        { k: "upi_id", label: "UPI ID (where users pay)" }, { k: "upi_name", label: "UPI account name" },
        { k: "upi_qr", label: "UPI QR code (image)", type: "image", help: "Upload the QR image of your UPI. Users see it on the payment page and can scan it." },
        { k: "usd_inr_rate", label: "Conversion rate: ₹ per $1 (e.g. 100)", help: "₹100 = $1 when set to 100. Used for the ₹ prices users can switch to on the site and for the INR amount on UPI deposits." },
        { k: "google_client_id", label: "Google sign-in: OAuth Client ID", help: "From Google Cloud Console → Credentials → OAuth client ID (Web). Needs an https domain. Leave empty to hide the Google button." },
        { k: "firebase_api_key", label: "Firebase Web API key (optional)", help: "Firebase console → Project settings → General → Web API key. When set, Google users are also saved in that Firebase project (Authentication → Users), shared with any other site using it." },
        { k: "upi_auto", label: "UPI auto-verify via email", help: "Switches on by itself when you save the mailbox email + app password below. 1 = on, 0 = off." },
        { k: "imap_host", label: "UPI mailbox: IMAP host", help: "Gmail: imap.gmail.com" },
        { k: "imap_user", label: "UPI mailbox: email address", help: "The mailbox that receives your bank / FamPay credit alerts" },
        { k: "imap_pass", label: "UPI mailbox: app password", type: "password", secret: 1, help: "Gmail: turn on 2-step verification, then create an App password. Never your normal password. Leave empty to keep the saved one." },
        { k: "upi_alert_senders", label: "Bank alert sender(s)", help: "Comma-separated, e.g. alerts@yourbank.com or @yourbank.com. Only emails from these senders are trusted" },
        { k: "upi_require_dkim", label: "Require sender DKIM check", help: "1 = accept only emails that pass DKIM (recommended)" },
        { k: "support_telegram", label: "Support: Telegram username", help: "Only the username, e.g. vaultsupport (a t.me link also works). Leave empty to hide Telegram." },
        { k: "support_whatsapp", label: "Support: WhatsApp number", help: "With country code, e.g. 919876543210. Leave empty to hide WhatsApp." },
        { k: "support_instagram", label: "Support: Instagram username", help: "Only the username. Leave empty to hide Instagram." },
        { k: "support_email", label: "Support: email address", help: "Leave empty to hide email." },
        { k: "tg_bot_token", label: "Telegram alert bot: token", type: "password", secret: 1, help: "Make a bot with @BotFather and paste its token. Alerts switch on by themselves when you save. Leave empty to keep the saved one." },
        { k: "tg_owner_id", label: "Telegram alert bot: your Telegram ID (owner)", help: "Open your bot, send /start, it replies with your number. Paste it here. Several owners: separate with commas. You get every new order, deposit, payout request and reseller product." },
        { k: "tg_enabled", label: "Telegram alerts on", help: "1 = on, 0 = off." },
        { k: "binance_id", label: "Binance ID (Pay ID)" },
        { k: "binance_auto", label: "Binance auto-verify via API", help: "Switches on by itself when you save the API key + secret below. 1 = on, 0 = off." },
        { k: "binance_api_key", label: "Binance API key", type: "password", secret: 1, help: "Create a key with only Enable Reading ticked (no trading, no withdrawals). Leave empty to keep the saved one." },
        { k: "binance_api_secret", label: "Binance API secret", type: "password", secret: 1, help: "Leave empty to keep the saved one." },
        { k: "usdt_address", label: "USDT BEP20 wallet address (0x…)", help: "Public address only. Never enter a private key here." },
        { k: "usdt_contract", label: "USDT token contract (BSC)", help: "Defaults to BSC-USD (USDT). Do not change it unless you know why." },
        { k: "bsc_rpc", label: "BSC RPC URL (https://)" }, { k: "confirmations", label: "Required confirmations", type: "number" },
        { k: "min_deposit", label: "Minimum deposit (USD)" }, { k: "max_deposit", label: "Maximum deposit (USD)" },
        { k: "referral_reward", label: "Referral reward (USD)" },
        { k: "support_text", label: "Support text (shown on the Support page)", type: "textarea", rows: 3 }, { k: "support_url", label: "Support link (https://… optional)" },
        { k: "site_url", label: "Site URL (used in password-reset emails)", help: "For example https://yourdomain.com. Emails are sent only when SMTP is configured on the server." }];
      el.innerHTML = '<div class="card" id="apstat" style="margin-bottom:18px"><h3>Auto-payment status</h3><div class="skeleton" style="height:60px"></div></div><div class="card"><div class="orow"><h3>Settings</h3><button class="btn btn-primary btn-sm" id="es">Edit</button></div><div class="tbl"><table>' + F.map(function (f) { return "<tr><td>" + esc(f.label) + '</td><td class="mono wrapc">' + (f.secret ? (H[f.k] ? '<span class="badge b-in">' + esc(H[f.k]) + "</span>" : '<span class="muted">not set</span>') : f.type === "image" ? (s[f.k] ? '<img src="' + esc(s[f.k]) + '" alt="" style="height:64px;border-radius:8px;background:#fff;padding:3px">' : '<span class="muted">—</span>') : (esc(s[f.k]) || '<span class="muted">—</span>')) + "</td></tr>"; }).join("") + "</table></div></div>";
      $("#es", el).onclick = function () { C.formModal("Settings", F.map(function (f) { return f.secret ? Object.assign({}, f, { ph: H[f.k] ? H[f.k] + " (type to replace)" : "" }) : f; }), s, function (v) { return P("/api/admin/settings", v).then(function (r) {
        ok();
        [r.mail, r.binance, r.telegram].forEach(function (t) { if (t) C.toast((t.ok ? "✓ " : "✗ ") + t.message, !t.ok); });
        reload();
      }); }); };
      autopayStatus($("#apstat", el));
    });
  };

  function autopayStatus(box) {
    var ago = function (t, now) { if (!t) return "not yet"; var d = Math.max(0, now - t); return d < 90 ? d + "s ago" : Math.round(d / 60) + " min ago"; };
    var line = function (name, on, configured, st, now, at, chk) {
      var badge, hint = "";
      if (!configured) badge = '<span class="badge b-out">not set up</span>';
      else if (chk) { badge = chk.ok ? '<span class="badge b-in">✓ Connected</span>' : '<span class="badge b-out">✗ Failed</span>'; hint = esc(chk.message); }
      else if (!on) badge = '<span class="badge b-low">saved, switched off</span>';
      else if (/^ok/.test(st || "")) badge = '<span class="badge b-in">✓ Active</span>', hint = "last checked " + ago(at, now);
      else if (st) badge = '<span class="badge b-out">✗ Problem</span>', hint = esc(st.replace(/^error:\s*/, ""));
      else badge = '<span class="badge b-low">starting…</span>';
      return '<tr><td><b>' + name + "</b></td><td>" + badge + '</td><td class="wrapc">' + hint + "</td></tr>";
    };
    var load = function (chk) {
      C.api("GET", "/api/admin/autopay").then(function (a) {
        var s = a.status || {};
        var warn = a.mail_on && !a.senders_set ? '<div class="note" style="margin-top:12px">⚠ “Bank alert sender(s)” is empty, so every payment email is ignored. Add the sender address (for FamPay: the address on the alert email).</div>' : "";
        box.innerHTML = '<div class="orow"><h3>Auto-payment status</h3><button class="btn btn-primary btn-sm" id="apchk">Check now</button></div><div class="tbl"><table>' +
          line("UPI email", a.mail_on, a.mail_env, s.mail, a.now, s.at, chk && chk.mail) + line("Binance", a.binance_on, a.binance_env, s.binance, a.now, s.at, chk && chk.binance) + "</table></div>" + warn +
          '<details style="margin-top:12px"><summary>Test an alert email</summary><p class="muted small">Paste the text of a payment email. It shows the amount and UTR the system would read.</p><textarea id="aptxt" rows="4" style="width:100%"></textarea><button class="btn btn-ghost btn-sm" id="apparse" style="margin-top:8px">Read it</button> <span id="apres" class="muted"></span></details>';
        var bal = function (x, fmt) { return x ? fmt(x.value) + ' <span class="muted small">(' + ago(x.at, a.now) + ")</span>" : '<span class="muted">not known yet</span>'; };
        box.insertAdjacentHTML("beforeend", '<div class="grid g-3" style="margin-top:14px"><div class="card inner" style="padding:12px"><small class="muted">UPI balance (from the last alert email)</small><br><b>' + bal(a.upi_balance, function (v) { return "₹" + Number(v).toLocaleString("en-IN", { minimumFractionDigits: 2 }); }) + '</b></div><div class="card inner" style="padding:12px"><small class="muted">Binance balance (press Check now)</small><br><b>' + bal(a.binance_balance, esc) + "</b></div></div>" +
          '<h4 style="margin:16px 0 6px">Recent payments received</h4>' + ((a.recent || []).length ? '<div class="tbl"><table><tr><th>When</th><th>Via</th><th>Amount</th><th>Reference</th><th>Result</th></tr>' + a.recent.map(function (x) {
            return "<tr><td>" + ago(x.at, a.now) + "</td><td>" + (x.source === "upi" ? "UPI" : "Binance") + "</td><td><b>" + (x.source === "upi" ? "₹" : "$") + Number(x.amount).toLocaleString("en-IN", { maximumFractionDigits: 2 }) + (x.currency && x.source !== "upi" ? " " + esc(x.currency) : "") + '</b></td><td class="mono">' + esc(x.ref) + "</td><td>" + (x.credited_to ? '<span class="badge b-in">credited · ' + esc(x.credited_to) + "</span>" : '<span class="badge b-low">not matched yet: no request with this ID or amount (approve the matching deposit by hand)</span>') + "</td></tr>";
          }).join("") + "</table></div>" : '<p class="muted">Nothing received yet. Payments appear here the moment the email or Binance transfer is seen.</p>'));
        $("#apchk", box).onclick = function () { C.busy(this, function () { return P("/api/admin/autopay/check", {}).then(function (r) { load(r); }); }); };
        $("#apparse", box).onclick = function () {
          P("/api/admin/autopay/test-parse", { text: $("#aptxt", box).value }).then(function (r) { $("#apres", box).textContent = r.ok ? "✓ Amount ₹" + r.amount_inr + " · UTR " + r.utr : "✗ Could not find a credit amount and a 12-digit UTR"; }).catch(function (x) { C.toast(x.message, true); });
        };
      }).catch(function (x) { box.innerHTML = '<div class="empty">' + esc(x.message) + "</div>"; });
    };
    load(null);
  }


  C.me().then(function (u) {
    if (!u) { location.href = "account.html?next=admin.html"; return; }
    if (!u.is_admin && !u.is_support) { root.innerHTML = '<div class="empty">This page is for administrators only.</div>'; return; }
    STAFF = !u.is_admin;
    shell();
  });
})();
