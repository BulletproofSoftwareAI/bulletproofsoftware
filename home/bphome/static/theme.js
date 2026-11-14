/* theme.js: the light and dark switch (Task 1.7, plan Revision 6, call 21).
 *
 * Loaded from the page's <head> as a file (the content security policy allows no inline
 * script). Until the user chooses, the page follows the system setting (prefers-color-scheme
 * in bphome.css). The choice is kept in localStorage under "bp-theme" (never a cookie) and
 * applied before the page is drawn, so a reload keeps it. Without this script the button
 * stays hidden and the system setting applies.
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

  var choice = saved();
  if (choice) {
    root.setAttribute("data-theme", choice);
  }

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
