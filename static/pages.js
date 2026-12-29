/* Small page behaviours. Everything here improves a normal form; the forms still post the same fields. */
(function () {
  "use strict";
  var calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
  function all(s, r) { return [].slice.call((r || document).querySelectorAll(s)); }

  /* ---- tracker board ---- */
  var board = document.querySelector("[data-board]"), held = null;
  function recount() { all(".col", board).forEach(function (c) { c.querySelector(".n").textContent = all(".kcard", c).length; }); }
  function party(el) {
    if (calm) return;
    var r = el.getBoundingClientRect(), tones = ["#ffa366", "#ffe190", "#ffc5bf", "#cfe2ff", "#e3d9ff"];
    for (var i = 0; i < 36; i++) {
      var d = document.createElement("i"); d.className = "bit"; d.style.background = tones[i % 5];
      d.style.left = r.left + r.width / 2 + "px"; d.style.top = r.top + 20 + "px"; document.body.appendChild(d);
      var x = (Math.random() - .5) * 460, y = -80 - Math.random() * 200;
      d.animate([{ transform: "none", opacity: 1 }, { transform: "translate(" + x + "px," + y + "px) rotate(300deg)", opacity: 1, offset: .4 },
        { transform: "translate(" + x * 1.2 + "px," + (y + 420) + "px) rotate(720deg)", opacity: 0 }], { duration: 1500, easing: "cubic-bezier(.2,.7,.4,1)" })
        .onfinish = (function (n) { return function () { n.remove(); }; })(d);
    }
  }
  function move(card, col) {
    var from = card.closest(".col"); if (from === col) return;
    var next = card.nextSibling, home = card.parentNode, form = card.querySelector(".move"), sel = form.elements.stage;
    col.querySelector(".drop").prepend(card); sel.value = col.dataset.stage; recount();
    fetch(form.action, { method: "POST", body: new URLSearchParams(new FormData(form)) }).then(function (r) {
      if (!r.ok) throw 0; if (col.dataset.stage === "offer") party(card);
    }).catch(function () {
      home.insertBefore(card, next); sel.value = from.dataset.stage; recount(); alert("That move wasn't saved. Please try again.");
    });
  }
  if (board) {
    board.addEventListener("submit", function (e) { if (e.target.matches(".kdel") && !confirm("Remove this application from your tracker?")) e.preventDefault(); });
    board.addEventListener("dragstart", function (e) { held = e.target.closest && e.target.closest(".kcard"); if (!held) return; e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", ""); setTimeout(function () { if (held) held.classList.add("held"); }); });
    board.addEventListener("dragend", function () { if (held) held.classList.remove("held"); held = null; all(".over", board).forEach(function (c) { c.classList.remove("over"); }); });
    all(".col", board).forEach(function (c) {
      c.addEventListener("dragover", function (e) { if (held) { e.preventDefault(); c.classList.add("over"); } });
      c.addEventListener("dragleave", function (e) { if (!c.contains(e.relatedTarget)) c.classList.remove("over"); });
      c.addEventListener("drop", function (e) { e.preventDefault(); c.classList.remove("over"); if (held) move(held, c); });
    });
    board.addEventListener("change", function (e) { if (e.target.name === "stage") move(e.target.closest(".kcard"), board.querySelector('[data-stage="' + e.target.value + '"]')); });
  }

  /* ---- comma lists as tags; the original field keeps the real value ---- */
  all("[data-tags]").forEach(function (src) {
    var box = document.createElement("div"), type = document.createElement("input"), items = [];
    box.className = "tags"; type.type = "text"; type.id = src.id; src.removeAttribute("id"); type.placeholder = src.placeholder;
    src.type = "hidden"; src.after(box); box.append(type);
    function draw() {
      all(".tag", box).forEach(function (t) { t.remove(); });
      items.forEach(function (v, i) {
        var t = document.createElement("span"), b = document.createElement("button");
        t.className = "tag"; t.textContent = v; b.type = "button"; b.textContent = "×"; b.setAttribute("aria-label", "Remove " + v);
        b.onclick = function () { items.splice(i, 1); sync(); type.focus(); }; t.append(b); box.insertBefore(t, type);
      });
      type.placeholder = items.length ? "Add more" : src.placeholder;
    }
    function sync() { src.value = items.join(", "); draw(); src.dispatchEvent(new Event("input", { bubbles: true })); }
    function take() {
      var add = type.value.split(/[,;\n]/).map(function (s) { return s.trim(); }).filter(function (s) { return s && items.indexOf(s) < 0; });
      type.value = ""; if (add.length) { items = items.concat(add); sync(); }
    }
    items = src.value.split(/[,;\n]/).map(function (s) { return s.trim(); }).filter(Boolean); draw();
    type.addEventListener("keydown", function (e) {
      if (e.key === "Enter" || e.key === ",") { e.preventDefault(); take(); }
      else if (e.key === "Backspace" && !type.value && items.length) { items.pop(); sync(); }
    });
    type.addEventListener("blur", take);
    src.form.addEventListener("submit", take, true);
    box.addEventListener("click", function (e) { if (e.target === box) type.focus(); });
  });

  /* ---- optional entries stay folded until asked for ---- */
  all("[data-entries]").forEach(function (s) {
    var more = s.querySelector("[data-more]"), empty = all("[data-empty]", s);
    empty.forEach(function (e) { e.hidden = true; }); more.hidden = !empty.length;
    more.onclick = function () { var e = empty.shift(); e.hidden = false; e.querySelector("input").focus(); more.hidden = !empty.length; };
  });

  /* ---- on phones the section tabs scroll sideways: start at the current one ---- */
  all(".steps [aria-current]").forEach(function (a) { a.parentNode.scrollLeft = a.offsetLeft - a.parentNode.offsetLeft - 16; });

  /* ---- profile: one section at a time, all still in the same form ---- */
  var prof = document.querySelector("[data-panes]");
  if (prof) {
    var keep = { get: function () { try { var v = sessionStorage.getItem("pane"); sessionStorage.removeItem("pane"); return v; } catch (e) {} }, set: function (v) { try { sessionStorage.setItem("pane", v); } catch (e) {} } };
    var openPane = function (id) {
      var next = id && document.getElementById(id); if (!next || !next.matches(".pane")) return false;
      all(".pane", prof).forEach(function (p) { p.classList.toggle("cur", p === next); });
      all(".steps a", prof).forEach(function (a) {
        if (a.hash !== "#" + id) return a.removeAttribute("aria-current");
        a.setAttribute("aria-current", "true"); var n = a.parentNode; n.scrollLeft = a.offsetLeft - n.offsetLeft - 16;
      });
      var pdf = next.querySelector("iframe[data-src]"); if (pdf && !pdf.src) pdf.src = pdf.dataset.src;
      return true;
    };
    prof.addEventListener("click", function (e) {
      var a = e.target.closest(".steps a"); if (!a) return;
      e.preventDefault(); openPane(a.hash.slice(1)); history.replaceState(null, "", a.hash);
      var top = prof.querySelector(".pmain").getBoundingClientRect().top; if (top < 0) scrollTo(0, 0);
    });
    addEventListener("hashchange", function () { openPane(location.hash.slice(1)); });
    var form = document.getElementById("pf"), told = false;
    /* a required answer may sit in another section: go there so the browser can point at it */
    form.addEventListener("invalid", function (e) {
      if (told) return; told = true; setTimeout(function () { told = false; });
      openPane(e.target.closest(".pane").id); form.querySelector("[data-state]").textContent = "Finish this section to save";
    }, true);
    form.addEventListener("submit", function () { keep.set(prof.querySelector(".cur").id); });
    var back = keep.get(), tab = new URLSearchParams(location.search).get("tab");
    (tab === "details" && openPane(back)) || openPane(location.hash.slice(1)) || openPane(prof.querySelector(".cur").id);
  }

  /* ---- unsaved changes ---- */
  addEventListener("beforeunload", function (e) { if (document.querySelector("form.dirty")) e.preventDefault(); });
  all("form[data-dirty]").forEach(function (f) {
    f.addEventListener("submit", function () { f.classList.remove("dirty"); });
    f.addEventListener("input", function () { f.classList.add("dirty"); var s = f.querySelector("[data-state]"); if (s) s.textContent = "You have unsaved changes"; });
  });

  /* ---- number with - and + ---- */
  all("[data-stepper]").forEach(function (s) {
    var n = s.querySelector("input"), b = all("button", s);
    function paint() { b[0].disabled = +n.value <= +n.min; b[1].disabled = +n.value >= +n.max; }
    b.forEach(function (x, i) { x.hidden = false; x.onclick = function () { i ? n.stepUp() : n.stepDown(); n.dispatchEvent(new Event("input", { bubbles: true })); }; });
    n.addEventListener("input", paint); paint();
  });

  /* ---- resume drop zone ---- */
  all("[data-dropzone]").forEach(function (z) {
    var input = z.querySelector("input"), name = z.querySelector("[data-name]");
    input.addEventListener("change", function () { if (input.files[0]) { name.textContent = input.files[0].name; z.classList.add("has"); } });
    ["dragover", "dragleave", "drop"].forEach(function (t) { z.addEventListener(t, function (e) {
      e.preventDefault(); z.classList.toggle("over", t === "dragover");
      if (t === "drop" && e.dataTransfer.files.length) { input.files = e.dataTransfer.files; input.dispatchEvent(new Event("change")); }
    }); });
  });

  /* ---- auto apply: every change saves itself ---- */
  all("form[data-autosave]").forEach(function (f) {
    f.addEventListener("change", function () { f.requestSubmit(f.querySelector("button")); });
  });
})();
