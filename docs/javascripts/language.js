// The documentation is English first. On the first visit of the start page, a browser
// set to German is taken to the German start page. Choosing a language - in the header,
// or with the link at the top of either start page - is remembered and wins from then on.
(function () {
  var KEY = "opstend-docs-lang";
  // The site lives under /opstend/ on GitHub Pages, under / when served locally.
  var ENGLISH = /^\/(opstend\/)?(index\.html)?$/;

  function remember(lang) {
    try { localStorage.setItem(KEY, lang); } catch (e) { /* private window: not kept */ }
  }
  function chosen() {
    try { return localStorage.getItem(KEY); } catch (e) { return null; }
  }

  document.addEventListener("click", function (event) {
    // Only links that name a language: the header's choice and the switch on the start
    // pages. The logo, for example, leads to the English start page without choosing.
    var link = event.target.closest && event.target.closest("a[hreflang]");
    var lang = link && link.getAttribute("hreflang").slice(0, 2);
    if (lang === "de" || lang === "en") remember(lang);
  });

  var lang = chosen() || ((navigator.language || "").slice(0, 2).toLowerCase() === "de" ? "de" : "en");
  if (ENGLISH.test(location.pathname) && lang === "de") {
    location.replace("de/index.html" + location.hash);
  }
})();
