/* codehardener.js: a scan's page follows the scan while it runs.
 *
 * The page is complete without this script: its Refresh link asks again. With it, while the
 * scan is not over (data-active on #scan-live), the page asks for itself every few seconds and
 * puts the new #scan-live in place of the old one. The answer is parsed as a document, in
 * which nothing runs and nothing loads. It only reads this page's own address; it stores
 * nothing, and it waits while the page is not visible. A change of the scan's status is said
 * in the page's status line for a screen reader; a refresh that changes nothing is not.
 */
(function () {
  "use strict";

  var EVERY = 4000;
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
      timer = window.setTimeout(ask, EVERY);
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

  function ask() {
    fetch(window.location.href, { cache: "no-store", credentials: "same-origin" })
      .then(function (answer) {
        if (answer.redirected) {
          window.location.reload();
          return null;
        }
        // Code Hardener may be busy for a moment: keep what is shown and ask again.
        return answer.status === 503 ? null : answer.text();
      })
      .then(function (text) {
        if (text) {
          put(text);
        }
      })
      .catch(function () {
        document.getElementById("scan-said").textContent = "";
      })
      .then(later);
  }

  document.addEventListener("visibilitychange", function () {
    if (document.hidden) {
      window.clearTimeout(timer);
    } else if (active()) {
      ask();
    }
  });
  later();
})();
