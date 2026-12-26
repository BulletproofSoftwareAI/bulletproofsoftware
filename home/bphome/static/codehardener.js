/* codehardener.js: a scan's page follows the scan while it runs.
 *
 * The page is complete without this script: its Refresh link asks again. With it, while the
 * scan is not over (data-active on #scan-live), or its findings could not be read because Code
 * Hardener was busy (data-busy), the page asks for itself every ten seconds and
 * puts the new #scan-live in place of the old one. The answer is parsed as a document, in
 * which nothing runs and nothing loads. It only reads this page's own address; it stores
 * nothing, and it waits while the page is not visible. Every refresh is two requests to Code
 * Hardener, which counts them: when it has had too many (429, or data-busy on #scan-live) or
 * does not answer, each wait is twice the last one, up to two minutes, and the page says since when it
 * was not refreshed (#scan-stale, and once in the status line). A change of the scan's status is said
 * in the page's status line for a screen reader; a refresh that changes nothing is not.
 */
(function () {
  "use strict";

  var EVERY = 10000;
  var LONGEST = 120000;
  var ANSWER = 30000;
  var fresh = new Date();
  var wait = EVERY;
  var timer = null;

  function region(doc) {
    return doc.getElementById("scan-live");
  }

  function follows() {
    var now = region(document);
    return Boolean(now) && (now.getAttribute("data-active") === "true" ||
      now.getAttribute("data-busy") === "true");
  }

  function say(text) {
    var line = document.getElementById("scan-said");
    if (line.textContent !== text) {
      line.textContent = text;
    }
  }

  function later() {
    window.clearTimeout(timer);
    if (follows() && !document.hidden) {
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
    if (said !== old.getAttribute("data-said") || !document.getElementById("scan-stale").hidden) {
      say(said);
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

  // Nothing new came: what is shown was true at the last good refresh, and may not be now.
  function failed(why) {
    slower();
    var since = "Not refreshed since " + fresh.toISOString().slice(11, 16) + " UTC: ";
    var note = document.getElementById("scan-stale");
    note.firstElementChild.textContent = since + why +
      " What you see below is from then. This page keeps trying.";
    note.hidden = false;
    say(since + why);
  }

  function ask() {
    fetch(window.location.href, {
      cache: "no-store", credentials: "same-origin", signal: AbortSignal.timeout(ANSWER)
    })
      .then(function (answer) {
        if (answer.redirected) {
          window.location.reload();
          return null;
        }
        // Keep what is shown, say how old it is, and ask again.
        if (answer.status === 429) {
          failed("Code hardener is busy.");
          return null;
        }
        if (answer.status >= 500) {
          failed("Code hardener does not answer.");
          return null;
        }
        return answer.text();
      })
      .then(function (text) {
        if (text) {
          put(text);
          fresh = new Date();
          if (region(document).getAttribute("data-busy") === "true") {
            slower();
          } else {
            wait = EVERY;
          }
        }
      })
      .catch(function () {
        failed("the dashboard does not answer.");
      })
      .then(later);
  }

  document.addEventListener("visibilitychange", function () {
    if (document.hidden) {
      window.clearTimeout(timer);
    } else if (wait > EVERY) {
      later();
    } else if (follows()) {
      ask();
    }
  });
  later();
})();
