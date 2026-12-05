Core.api("GET", "/api/settings").then(function (s) {
  if (s.support_text) document.getElementById("stext").textContent = s.support_text;
  var u = (s.support_url || "").trim();
  if (/^(https?:\/\/|mailto:|tel:)/i.test(u)) {
    var a = document.createElement("a");
    a.className = "btn btn-primary"; a.textContent = "Contact support"; a.href = u; a.rel = "noopener";
    if (/^https?:/i.test(u)) a.target = "_blank";
    document.getElementById("sbtn").appendChild(a);
  }
  var c = s.contacts || [], box = document.getElementById("scontacts");
  if (box && c.length) {
    var ic = { telegram: "✈", whatsapp: "✆", instagram: "◎", email: "✉" };
    box.innerHTML = c.map(function (x) {
      var a = document.createElement("a"); a.href = x.url; a.rel = "noopener"; if (/^https/.test(x.url)) a.target = "_blank";
      a.className = "supcard sc-" + x.kind;
      a.innerHTML = "<span class=\"supic\">" + ic[x.kind] + "</span><div><b></b><small></small></div>";
      a.querySelector("b").textContent = x.label; a.querySelector("small").textContent = x.value;
      return a.outerHTML;
    }).join("");
  }
}).catch(function () {});
