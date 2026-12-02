// The documentation is English first. On the first visit of the start page, a browser
// set to German, French, Italian or Spanish is taken to that language's start page.
// Choosing a language - in the header, or with the links at the top of the start
// pages - is remembered and wins from then on.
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
    if (["en", "de", "fr", "it", "es"].indexOf(lang) >= 0) remember(lang);
  });

  var OTHERS = ["de", "fr", "it", "es"]; // each has a start page of its own: <code>/index.html
  var browser = (navigator.language || "").slice(0, 2).toLowerCase();
  var lang = chosen() || (OTHERS.indexOf(browser) >= 0 ? browser : "en");
  if (ENGLISH.test(location.pathname) && OTHERS.indexOf(lang) >= 0) {
    location.replace(lang + "/index.html" + location.hash);
  }
})();
