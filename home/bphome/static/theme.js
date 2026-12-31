/* theme.js: the light and dark switch (Task 1.7, plan Revision 6, call 21), and the
 * cue on a tool's tabs (owner's ruling 2026-11-15, with Task 1.8).
 *
 * Loaded from the page's <head> as a file (the content security policy allows no inline
 * script). Until the user chooses, the page follows the system setting (prefers-color-scheme
 * in bphome.css). The choice is kept in localStorage under "bp-theme" (never a cookie) and
 * applied before the page is drawn, so a reload keeps it. Without this script the button
 * stays hidden and the system setting applies.
 *
 * A component's page in a frame cannot see that choice: it is handed over as data-theme on
 * the framed page, each time a page loads in the frame and on each switch. A page of another
 * origin, or a sandboxed one, gives no contentDocument and is left alone.
 *
 * Where a tool's tabs have no room they scroll sideways inside their bar. data-more on the bar
 * names the side or sides where tabs are hidden ("start", "end") and bphome.css fades that
 * edge; with nothing hidden it is removed. The
 * current page's tab on load, and a focused tab, are scrolled into view clear of the
 * fade (the bar's scroll-padding), instantly.
 * Without this script nothing is marked and the bar still scrolls.
 */
(function () {
  "use strict";
  var KEY = "bp-theme";
  var root = document.documentElement;
  var system = window.matchMedia("(prefers-color-scheme: dark)");

  function saved() {
    try {
      var value = window.localStorage.getItem(KEY);
      return value === "light" || value === "dark" ? value : null;
    } catch (err) {
      return null; // storage is off (a private window): follow the system setting
    }
  }

  function isDark() {
    var chosen = root.getAttribute("data-theme");
    return chosen ? chosen === "dark" : system.matches;
  }

  function label(button) {
    button.textContent = isDark() ? "Light theme" : "Dark theme";
  }

  function handOver(frame) {
    var chosen = root.getAttribute("data-theme");
    var page = frame.contentDocument;
    if (chosen && page && page.documentElement) {
      page.documentElement.setAttribute("data-theme", chosen);
    }
  }

  function markNav(nav) {
    var room = nav.scrollWidth - nav.clientWidth;
    var hidden = [];
    if (room > 1) {
      if (nav.scrollLeft > 1) {
        hidden.push("start");
      }
      if (nav.scrollLeft < room - 1) {
        hidden.push("end");
      }
    }
    if (hidden.length) {
      nav.setAttribute("data-more", hidden.join(" "));
    } else {
      nav.removeAttribute("data-more");
    }
  }

  var choice = saved();
  if (choice) {
    root.setAttribute("data-theme", choice);
  }

  // "load" does not bubble, so it is caught on its way down to the frame.
  document.addEventListener("load", function (event) {
    if (event.target.tagName === "IFRAME") {
      handOver(event.target);
    }
  }, true);

  document.addEventListener("DOMContentLoaded", function () {
    var nav = document.querySelector("nav.tabs");
    if (!nav) {
      return;
    }
    var update = function () {
      markNav(nav);
    };
    var here = nav.querySelector('[aria-current="page"]');
    // Only the bar is moved, sideways: the page itself is never scrolled from here, so a
    // reader who has already scrolled down keeps their place.
    var showHere = function () {
      if (here && nav.scrollWidth > nav.clientWidth + 1) {
        var pad = parseFloat(window.getComputedStyle(nav).scrollPaddingRight) || 0;
        var bar = nav.getBoundingClientRect();
        var box = here.getBoundingClientRect();
        if (box.right > bar.right - pad) {
          nav.scrollLeft += box.right - (bar.right - pad);
        } else if (box.left < bar.left + pad) {
          nav.scrollLeft -= bar.left + pad - box.left;
        }
      }
      update();
    };
    showHere();
    nav.addEventListener("scroll", update, {passive: true});
    window.addEventListener("resize", update);
    if (window.ResizeObserver) {
      var watch = new window.ResizeObserver(update);
      watch.observe(nav);
      if (nav.firstElementChild) {
        watch.observe(nav.firstElementChild);
      }
    }
    if (document.fonts && document.fonts.ready) {
      // the entries change width when the fonts arrive: place the current one again
      document.fonts.ready.then(showHere);
    }
    nav.addEventListener("focusin", function (event) {
      if (event.target && event.target.scrollIntoView) {
        event.target.scrollIntoView({block: "nearest", inline: "nearest"});
      }
      update();
    });
  });

  document.addEventListener("DOMContentLoaded", function () {
    var button = document.getElementById("theme");
    if (!button) {
      return;
    }
    label(button);
    button.hidden = false;
    button.addEventListener("click", function () {
      var next = isDark() ? "light" : "dark";
      root.setAttribute("data-theme", next);
      document.querySelectorAll("iframe").forEach(handOver);
      try {
        window.localStorage.setItem(KEY, next);
      } catch (err) {
        // storage is off: the choice holds for this page only
      }
      label(button);
    });
    system.addEventListener("change", function () {
      label(button);
    });
  });
}());
