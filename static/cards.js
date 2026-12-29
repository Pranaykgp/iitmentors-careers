/* Job cards: flip to apply, pass with undo, save in place.
   Every action posts the card's own form to the normal routes, so the server rules are unchanged. */
(function () {
  "use strict";
  var UNDO_MS = 5000, pending = null;
  var row = document.querySelector("[data-cards]");
  var toast = document.createElement("div");
  toast.className = "toast"; toast.setAttribute("role", "status"); toast.hidden = true;
  document.body.appendChild(toast);

  function say(text, undo) {
    toast.textContent = text; toast.hidden = false;
    clearTimeout(say.t);
    if (undo) {
      var b = document.createElement("button");
      b.type = "button"; b.textContent = "Undo"; b.onclick = undo; toast.appendChild(b);
    }
    say.t = setTimeout(function () { toast.hidden = true; }, UNDO_MS);
  }
  function post(card, url) {
    return fetch(url, { method: "POST", body: new URLSearchParams(new FormData(card)), keepalive: true })
      .then(function (r) { if (!r.ok) throw new Error(r.status); });
  }

  /* ---- flip ---- */
  var still = matchMedia("(prefers-reduced-motion: reduce)");
  function flip(card, open) {
    if (card.classList.contains("spin")) return;
    var front = card.querySelector(".front"), back = card.querySelector(".back"), turn = card.querySelector(".turn");
    var settle = function () {
      card.classList.toggle("flipped", open); card.classList.remove("spin", "turned");
      front.inert = open; back.inert = !open;
      (open ? back.querySelector("input[type=checkbox]") : front.querySelector("[data-flip]")).focus({ preventScroll: true });
    };
    if (still.matches) return settle();
    turn.style.transition = "none";
    card.classList.add("spin"); card.classList.toggle("turned", !open);
    void turn.offsetWidth;                              // start from the side that is showing
    turn.style.transition = ""; card.classList.toggle("turned", open);
    setTimeout(settle, 520);
  }

  /* ---- pass: sent only after the undo window, or when leaving the page ---- */
  function flush() {
    if (!pending) return;
    var p = pending; pending = null; clearTimeout(p.timer);
    post(p.card, p.url).catch(function () { restore(p); say("Couldn't pass that job. Try again."); });
  }
  function restore(p) { p.card.hidden = false; p.card.classList.remove("gone"); p.card.style.transform = ""; layout(); }
  function pass(card) {
    flush();
    var p = pending = { card: card, url: card.querySelector("[data-pass]").getAttribute("formaction") };
    card.classList.add("gone"); card.inert = true;
    setTimeout(function () { if (card.classList.contains("gone")) card.hidden = true; }, 320);
    layout();
    p.timer = setTimeout(flush, UNDO_MS);
    say((card.classList.contains("line") ? "Hidden: " : "Passed on ") + card.elements.title.value, function () {
      if (pending !== p) return;
      clearTimeout(p.timer); pending = null; toast.hidden = true; card.inert = false; restore(p);
    });
  }
  window.addEventListener("pagehide", flush);

  /* ---- save ---- */
  function mark(btn, on) {
    btn.classList.toggle("on", on); btn.setAttribute("aria-pressed", on); btn.title = on ? "Saved" : "Save";
  }
  function save(card, btn) {
    var on = !btn.classList.contains("on"); mark(btn, on);
    post(card, btn.getAttribute("formaction"))
      .then(function () { say(on ? "Saved. Find it in Saved jobs." : "Removed from saved.");
        var n = document.querySelector("[data-saved-n]"); if (n) n.textContent = +n.textContent + (on ? 1 : -1); })
      .catch(function () { mark(btn, !on); say("Couldn't save that job. Try again."); });
  }

  document.addEventListener("click", function (e) {
    var b = e.target.closest(".jc button"); if (!b) return;
    var card = b.closest(".jc");
    if (b.hasAttribute("data-flip")) { flip(card, !card.classList.contains("flipped")); }
    else if (b.hasAttribute("data-pass")) { e.preventDefault(); pass(card); }
    else if (b.hasAttribute("data-save")) { e.preventDefault(); save(card, b); }
  });
  document.addEventListener("keydown", function (e) {
    var c = e.key === "Escape" && document.querySelector(".jc.flipped"); if (c) flip(c, false);
  });

  /* ---- the dashboard row ---- */
  function layout() {
    if (!row) return;
    var left = row.querySelectorAll(".jc:not(.gone)").length;
    document.querySelector("[data-left]").textContent = left;
    document.querySelector("[data-end]").hidden = left > 0; row.hidden = !left; arrows();
  }
  function arrows() {
    var nav = document.querySelector("[data-nav]"), room = row.scrollWidth - row.clientWidth;
    nav.hidden = room < 8;
    nav.children[0].disabled = row.scrollLeft < 8; nav.children[1].disabled = row.scrollLeft > room - 8;
  }
  if (row) {
    arrows(); row.addEventListener("scroll", arrows, { passive: true }); addEventListener("resize", arrows);
    [].forEach.call(document.querySelectorAll("[data-nav] button"), function (b, i) {
      b.onclick = function () { row.scrollBy({ left: (i ? 1 : -1) * row.clientWidth * .7, behavior: still.matches ? "auto" : "smooth" }); };
    });
    // the dashboard isn't told which jobs are saved, so ask the saved list
    fetch(row.dataset.saved).then(function (r) { return r.text(); }).then(function (h) {
      var saved = {};
      new DOMParser().parseFromString(h, "text/html").querySelectorAll(".jc input[name=url]").forEach(function (i) { saved[i.value] = 1; });
      row.querySelectorAll(".jc").forEach(function (c) { if (saved[c.elements.url.value]) mark(c.querySelector("[data-save]"), true); });
    }).catch(function () {});
  }
})();
