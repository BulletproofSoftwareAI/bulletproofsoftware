/* project.js: the keyboard for the progress chart on the Project page.
 *
 * The page is complete without this script: every day of the chart is in the table below it,
 * and pointing at a day shows its numbers (bphome.css). With it the chart takes the focus and
 * the arrow keys, Home and End move from day to day. A screen reader hears the same line that
 * is drawn: the chart is then a read-only slider whose value text is the day's numbers.
 * The numbers are the page's own text; nothing is requested, stored or built from them.
 */
(function () {
  "use strict";

  function start(chart) {
    var group = chart.querySelector(".days");
    var days = group ? group.querySelectorAll(".day") : [];
    var now = days.length - 1;
    if (now < 1) {
      return;
    }

    function read(day) {
      return day.querySelector(".reading").textContent;
    }

    function clear() {
      days[now].removeAttribute("data-on");
      group.removeAttribute("data-reading");
    }

    function show(next) {
      clear();
      now = Math.max(0, Math.min(days.length - 1, next));
      days[now].setAttribute("data-on", "");
      group.setAttribute("data-reading", "");
      chart.setAttribute("aria-valuenow", String(now));
      chart.setAttribute("aria-valuetext", read(days[now]));
    }

    chart.setAttribute("tabindex", "0");
    chart.setAttribute("role", "slider");
    chart.setAttribute("aria-readonly", "true");
    chart.setAttribute("aria-valuemin", "0");
    chart.setAttribute("aria-valuemax", String(now));
    chart.setAttribute("aria-valuenow", String(now));
    chart.setAttribute("aria-valuetext", read(days[now]));
    chart.addEventListener("keydown", function (event) {
      var to = {ArrowLeft: now - 1, ArrowDown: now - 1, ArrowRight: now + 1, ArrowUp: now + 1,
                Home: 0, End: days.length - 1}[event.key];
      if (to === undefined || event.altKey || event.ctrlKey || event.metaKey) {
        return;
      }
      event.preventDefault();
      show(to);
    });
    chart.addEventListener("focus", function () {
      show(now);
    });
    chart.addEventListener("blur", clear);
    chart.addEventListener("pointermove", clear);
  }

  document.querySelectorAll(".chart.plot").forEach(start);
}());
