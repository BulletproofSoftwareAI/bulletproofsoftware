/* codehardener.js: a scan's page follows the scan while it runs.
 *
 * The page is complete without this script: its Refresh link asks again. With it, while the
 * scan is not over, or nobody can say (data-active on #scan-live), or its findings could not be
 * read for now (data-busy, with the reason in data-why), the page asks for itself every ten
 * seconds and puts the new #scan-live in place of the old one. The answer is parsed as a
 * document, in which nothing runs and nothing loads. It only reads this page's own address; it
 * stores nothing, and it waits while the page is not visible. Every refresh is two requests to Code
 * Hardener, which counts them: when it has had too many (429, or data-busy on #scan-live) or
 * gives no usable answer, each wait is twice the last one, up to two minutes, and the page says
 * why and since when it was not refreshed (#scan-stale, and once in the status line). A change
 * of the scan's status is said in the page's status line for a screen reader; a refresh that
 * changes nothing is not.
 */
(function () {
  "use strict";

  var EVERY = 10000;
  var LONGEST = 120000;
  var ANSWER = 30000;
  var fresh = null;    // the last time all of the page could be read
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

  function parsed(text) {
    return new DOMParser().parseFromString(text, "text/html");
  }

  function focusAgain(id) {
    if (id) {
      (document.getElementById(id) || document.getElementById("main")).focus();
    }
  }

  function put(text) {
    var old = region(document);
    var next = region(parsed(text));
    if (!next) {
      window.location.reload();
      return;
    }
    var why = next.getAttribute("data-why");
    var said = next.getAttribute("data-said");
    var changed = said !== old.getAttribute("data-said");
    var noted = !document.getElementById("scan-stale").hidden;
    if (why) {
      note(next, why, "");
    } else {
      fresh = new Date();
    }
    if (next.outerHTML !== old.outerHTML) {
      var focused = old.contains(document.activeElement) ? document.activeElement.id || "main" : "";
      old.replaceWith(document.adoptNode(next));
      focusAgain(focused);
    }
    if (why) {
      say(said + ". " + since(why));
    } else if (changed || noted) {
      say(said);
    }
  }

  function slower() {
    wait = Math.min(wait * 2, LONGEST);
  }

  function since(why) {
    return (fresh ? "Not refreshed since " + fresh.toISOString().slice(11, 16) + " UTC: "
      : "Not complete: ") + why;
  }

  function note(where, why, more) {
    var stale = where.querySelector("#scan-stale");
    stale.firstElementChild.textContent = since(why) + more + " This page keeps trying.";
    stale.hidden = false;
  }

  // Nothing new came: what is shown was true at the last good refresh, and may not be now.
  function failed(why) {
    slower();
    note(region(document), why, fresh ? " What you see below is from then." : "");
    say(since(why));
  }

  // The dashboard's own page says why Code Hardener gave nothing; any other page is not from it.
  function reason(text) {
    var told = parsed(text).getElementById("scan-why");
    return told ? told.getAttribute("data-why") : "the dashboard answered with an error.";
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
        return answer.text().then(function (text) {
          // 429 or 5xx: keep what is shown, say how old it is, and ask again.
          if (answer.status === 429 || answer.status >= 500) {
            failed(reason(text));
            return;
          }
          put(text);
          if (region(document).getAttribute("data-busy") === "true") {
            slower();
          } else {
            wait = EVERY;
          }
        });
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
  if (region(document) && region(document).getAttribute("data-why")) {
    note(region(document), region(document).getAttribute("data-why"), "");
  } else {
    fresh = new Date();
  }
  later();
})();
