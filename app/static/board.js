// Expandable rows on the scoreboard: the ▸ button under a team inserts a row with this
// round's sparklines (/partials/spark/<team>). Open rows survive the board's auto-refresh:
// they're re-inserted from the last copy at once, then refreshed in the background.
// The watched teams' rows (the first table) open by default; one the viewer closes stays closed,
// also after a reload (remembered in this browser).
(function () {
  "use strict";
  var STORE = "board-closed";
  var open = new Set();   // "tableIndex:team"
  var closed = new Set(); // watched rows the viewer closed
  try { JSON.parse(localStorage.getItem(STORE) || "[]").forEach(function (k) { closed.add(k); }); } catch (e) { /* none */ }
  function saveClosed() {
    try { localStorage.setItem(STORE, JSON.stringify(Array.from(closed))); } catch (e) { /* private mode */ }
  }
  var cache = {};         // team -> last HTML

  function keyOf(btn) {
    var tables = Array.prototype.slice.call(document.querySelectorAll("#board table.board"));
    return tables.indexOf(btn.closest("table")) + ":" + btn.dataset.team;
  }

  function load(row, team) {
    fetch("/partials/spark/" + encodeURIComponent(team), { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.text() : Promise.reject(r.status); })
      .then(function (html) { cache[team] = html; row.firstChild.innerHTML = html; })
      .catch(function () { if (!cache[team]) row.firstChild.textContent = "Couldn't load the trend."; });
  }

  function expand(btn) {
    var tr = btn.closest("tr"), team = btn.dataset.team;
    var row = document.createElement("tr");
    row.className = "spark-row";
    var td = document.createElement("td");
    td.colSpan = tr.children.length;
    td.innerHTML = cache[team] || '<span class="muted small">Loading…</span>';
    row.appendChild(td);
    tr.after(row);
    btn.setAttribute("aria-expanded", "true");
    load(row, team);
  }

  function collapse(btn) {
    var next = btn.closest("tr").nextElementSibling;
    if (next && next.classList.contains("spark-row")) next.remove();
    btn.setAttribute("aria-expanded", "false");
  }

  document.addEventListener("click", function (e) {
    var btn = e.target.closest("#board button.expand");
    if (!btn) return;
    var key = keyOf(btn);
    if (btn.getAttribute("aria-expanded") === "true") { collapse(btn); open.delete(key); closed.add(key); }
    else { expand(btn); open.add(key); closed.delete(key); }
    saveClosed();
  });

  // "Search all divisions and states" and "Show all": set the filters in the header and refresh in place.
  document.addEventListener("click", function (e) {
    var link = e.target.closest("#board a.filter-link[data-set]");
    var form = document.getElementById("filters");
    if (!link || !form) return;
    e.preventDefault();
    var set = JSON.parse(link.getAttribute("data-set"));
    Object.keys(set).forEach(function (name) { if (form.elements[name]) form.elements[name].value = set[name]; });
    form.dispatchEvent(new Event("change", { bubbles: true }));
  });

  // Headings stick to the window, not the table's scroll box, whenever the table fits its box.
  function fit() {
    document.querySelectorAll("#board .table-wrap").forEach(function (wrap) {
      wrap.classList.remove("fits");
      var table = wrap.querySelector("table");
      if (table && table.scrollWidth <= wrap.clientWidth + 1) wrap.classList.add("fits");
    });
  }
  window.addEventListener("resize", fit);

  function restore() {
    document.querySelectorAll("#board table.watch-table button.expand").forEach(function (btn) {
      var key = keyOf(btn);
      if (!closed.has(key)) open.add(key);
    });
    document.querySelectorAll("#board button.expand").forEach(function (btn) {
      if (open.has(keyOf(btn)) && btn.getAttribute("aria-expanded") !== "true") expand(btn);
    });
  }

  // Keyboard focus survives a refresh: note the focused control before the board is replaced, then
  // focus the same one (same table, same team) afterwards, without scrolling.
  var focusKey = null;
  function focusKeyOf(el) {
    if (!el || !el.closest || !el.closest("#board")) return null;
    if (el.matches("button.expand")) return "expand|" + keyOf(el);
    var link = el.closest("a[href]");
    if (link && link.closest("table")) {  // a team link or "Full history": by table, address and position
      var tables = Array.prototype.slice.call(document.querySelectorAll("#board table.board"));
      var table = link.closest("table"), href = link.getAttribute("href");
      var same = Array.prototype.slice.call(table.querySelectorAll("a[href]")).filter(function (x) {
        return x.getAttribute("href") === href; });
      return "link|" + tables.indexOf(table) + "|" + href + "|" + same.indexOf(link);
    }
    return null;
  }
  function refocus() {
    if (!focusKey) return;
    var parts = focusKey.split("|"), target = null;
    focusKey = null;
    if (parts[0] === "expand") {
      document.querySelectorAll("#board button.expand").forEach(function (b) { if (keyOf(b) === parts[1]) target = b; });
    } else {
      var table = document.querySelectorAll("#board table.board")[+parts[1]];
      if (table) {
        var same = Array.prototype.slice.call(table.querySelectorAll("a[href]")).filter(function (x) {
          return x.getAttribute("href") === parts[2]; });
        target = same[+parts[3]] || same[0] || null;
      }
    }
    if (target) target.focus({ preventScroll: true });
  }
  document.body.addEventListener("htmx:beforeSwap", function (e) {
    if (e.detail.target && e.detail.target.id === "board") focusKey = focusKeyOf(document.activeElement);
  });
  document.body.addEventListener("htmx:afterSwap", function (e) {
    if (e.detail.target && e.detail.target.id === "board") { fit(); restore(); refocus(); }
  });

  // "Data as of" keeps counting between refreshes, and a notice appears when refreshes stop arriving,
  // so an old score never looks live.
  function ago(ms) {
    var s = Math.max(0, Math.floor(ms / 1000));
    if (s < 90) return s + "s ago";
    if (s < 5400) return Math.floor(s / 60) + "m ago";
    if (s < 172800) return Math.floor(s / 3600) + "h ago";
    return Math.floor(s / 86400) + "d ago";
  }
  var board = document.getElementById("board"), stale = document.getElementById("board-stale");
  var refresh = board ? (+board.getAttribute("data-refresh") || 60) * 1000 : 60000;
  var lastOk = Date.now(), failing = false, shownStale = false;
  function tick() {
    document.querySelectorAll("#board .ago[data-at]").forEach(function (el) {
      var at = Date.parse(el.getAttribute("data-at"));
      if (!isNaN(at)) el.textContent = ago(Date.now() - at);
    });
    if (!stale) return;
    var late = Date.now() - lastOk > 2.5 * refresh + 5000;
    if (failing || late) {
      stale.textContent = "⚠ Not updating: the page hasn't reached the server since " +
        new Date(lastOk).toLocaleTimeString() + ". Reconnecting… (the scores below may be out of date)";
      stale.hidden = false;
      stale.classList.remove("ok");
      shownStale = true;
    } else if (shownStale) {
      // Say so once when updates resume (the notice is a polite live region), then clear it on the next tick.
      shownStale = false;
      stale.textContent = "✓ Updating again.";
      stale.classList.add("ok");
      stale.hidden = false;
    } else if (!stale.hidden) {
      stale.hidden = true;
      stale.textContent = "";
    }
  }
  document.body.addEventListener("htmx:afterRequest", function (e) {
    if (!e.detail.target || e.detail.target.id !== "board") return;
    if (e.detail.successful) { lastOk = Date.now(); failing = false; } else { failing = true; }
    tick();
  });
  document.body.addEventListener("htmx:sendError", function (e) {
    if (e.detail.target && e.detail.target.id === "board") { failing = true; tick(); }
  });
  setInterval(tick, 5000);
  function start() { fit(); restore(); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
