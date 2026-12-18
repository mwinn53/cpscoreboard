// Round report navigation (#115): mark the section in view in the contents, give each section heading a link to
// share, close the "Jump to" menu after a pick, and open "How we know" for printing.
(function () {
  var body = document.querySelector(".report-body");
  if (!body) return;
  var heads = Array.prototype.filter.call(body.querySelectorAll("h2[id], h3[id='pace']"), function (h) {
    return document.querySelector('.toc a[href="#' + h.id + '"]');
  });

  heads.forEach(function (h) {
    var a = document.createElement("a");
    a.className = "anchor no-print";
    a.href = "#" + h.id;
    a.setAttribute("aria-label", "Link to this section");
    a.textContent = "#";
    h.appendChild(a);
  });

  function mark(id) {
    document.querySelectorAll(".toc a").forEach(function (a) {
      if (a.getAttribute("href") === "#" + id) a.setAttribute("aria-current", "true");
      else a.removeAttribute("aria-current");
    });
  }
  // The current section is the last heading above a line a quarter of the way down the window.
  function update() {
    var line = window.innerHeight / 4, current = heads.length ? heads[0].id : null;
    for (var i = 0; i < heads.length; i++) {
      if (heads[i].getBoundingClientRect().top <= line) current = heads[i].id; else break;
    }
    if (current) mark(current);
  }
  var pending = false;
  window.addEventListener("scroll", function () {
    if (pending) return;
    pending = true;
    requestAnimationFrame(function () { pending = false; update(); });
  }, { passive: true });
  update();

  var jump = document.querySelector(".toc-jump");
  if (jump) jump.addEventListener("click", function (e) { if (e.target.closest("a")) jump.open = false; });

  // Test details print open; whatever was closed on screen closes again afterwards.
  var opened = [];
  window.addEventListener("beforeprint", function () {
    opened = Array.prototype.filter.call(document.querySelectorAll("details.how"), function (d) { return !d.open; });
    opened.forEach(function (d) { d.open = true; });
  });
  window.addEventListener("afterprint", function () { opened.forEach(function (d) { d.open = false; }); opened = []; });
})();
