/* codehardener.js: a scan's page follows the scan while it runs.
 *
 * The page is complete without this script: its Refresh link asks again. With it, while the
 * scan is not over (data-active on #scan-live), the page asks for itself every ten seconds and
 * puts the new #scan-live in place of the old one. The answer is parsed as a document, in
 * which nothing runs and nothing loads. It only reads this page's own address; it stores
 * nothing, and it waits while the page is not visible. Every refresh is two requests to Code
 * Hardener, which counts them: when it has had too many (429, or data-busy on #scan-live) or
 * does not answer, each wait is twice the last one, up to two minutes. A change of the scan's status is said
 * in the page's status line for a screen reader; a refresh that changes nothing is not.
 */
(function () {
  "use strict";

  var EVERY = 10000;
  var LONGEST = 120000;
  var wait = EVERY;
  var timer = null;

  function region(doc) {
    return doc.getElementById("scan-live");
  }

  function active() {
    var now = region(document);
    return Boolean(now) && now.getAttribute("data-active") === "true";
  }

  function later() {
    window.clearTimeout(timer);
    if (active() && !document.hidden) {
      timer = window.setTimeout(ask, wait);
    }
  }

  function put(text) {
    var old = region(document);
    var next = region(new DOMParser().parseFromString(text, "text/html"));
    if (!next) {
      window.location.reload();
      return;
    }
    var focused = document.activeElement && old.contains(document.activeElement)
      ? document.activeElement.id : "";
    var said = next.getAttribute("data-said");
    if (said !== old.getAttribute("data-said")) {
      document.getElementById("scan-said").textContent = said;
    }
    old.replaceWith(document.adoptNode(next));
    if (focused) {
      var again = document.getElementById(focused) || document.getElementById("main");
      again.focus();
    }
  }

  function slower() {
    wait = Math.min(wait * 2, LONGEST);
  }

  function ask() {
    fetch(window.location.href, { cache: "no-store", credentials: "same-origin" })
      .then(function (answer) {
        if (answer.redirected) {
          window.location.reload();
          return null;
        }
        // Code Hardener may be busy for a moment: keep what is shown and ask again.
        if (answer.status === 429 || answer.status === 503) {
          slower();
          return null;
        }
        return answer.text();
      })
      .then(function (text) {
        if (text) {
          put(text);
          if (region(document).getAttribute("data-busy") === "true") {
            slower();
          } else {
            wait = EVERY;
          }
        }
      })
      .catch(function () {
        slower();
        document.getElementById("scan-said").textContent = "";
      })
      .then(later);
  }

  document.addEventListener("visibilitychange", function () {
    if (document.hidden) {
      window.clearTimeout(timer);
    } else if (wait > EVERY) {
      later();
    } else if (active()) {
      ask();
    }
  });
  later();
})();
