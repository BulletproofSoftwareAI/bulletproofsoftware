/* Task 5.2: keeps the governance approvals live: the list on the Approvals view, and their
   number and light in the overview's row. The server sends the list as server-sent events from
   /approvals/events, on this origin, with the session cookie; each change replaces the
   list, or the number. Every field is the workspace's text: it is set with textContent, and the rows are
   built with DOM calls, never from markup. Without this script the page still shows the
   list as it was when it loaded. */
(function () {
  "use strict";
  var list = document.querySelector("[data-approvals]");
  var entry = document.querySelector("[data-approvals-row]");
  if ((!list && !entry) || typeof window.EventSource !== "function") {
    return;
  }
  var none = document.querySelector("[data-approvals-none]");
  var token = list && list.getAttribute("data-approvals") === "decide" ? list.getAttribute("data-csrf") : null;

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) {
      node.className = cls;
    }
    if (text !== undefined) {
      node.textContent = String(text);
    }
    return node;
  }

  function hidden(form, name, value) {
    var input = document.createElement("input");
    input.type = "hidden";
    input.name = name;
    input.value = String(value);
    form.appendChild(input);
  }

  function button(form, value, label, cls) {
    var b = el("button", cls, label);
    b.type = "submit";
    b.name = "decision";
    b.value = value;
    form.appendChild(b);
  }

  function row(r, opened) {
    var li = el("li");
    li.setAttribute("data-id", String(r.id));
    li.appendChild(el("b", null, r.plain));
    li.appendChild(el("p", "asked", r.summary));
    var raw = el("details", "raw");
    raw.open = r.altered || opened.indexOf(String(r.id)) !== -1;
    raw.appendChild(el("summary", null, "The complete request"));
    raw.appendChild(el("pre", null, r.raw));
    li.appendChild(raw);
    li.appendChild(el("span", "sub", "Asked by " + r.requester + ". Waits until " + r.until));
    if (token) {
      var form = el("form", "decide");
      form.method = "post";
      form.action = "/approvals/decide";
      hidden(form, "csrf", token);
      hidden(form, "id", r.id);
      hidden(form, "sha", r.sha);
      button(form, "approve", "Approve", "action");
      button(form, "deny", "Deny", "theme");
      li.appendChild(form);
    }
    return li;
  }

  function count(n) {
    var led = n > 0 ? "hold" : "ok";
    entry.setAttribute("data-led", led);
    entry.querySelector(".fact b").textContent = String(n);
    entry.querySelector(".says").textContent = entry.getAttribute("data-" + led) + ".";
  }

  function render(rows) {
    if (!Array.isArray(rows)) {
      return;
    }
    if (entry) {
      count(rows.length);
    }
    if (!list) {
      return;
    }
    /* a request being read stays open when another one arrives */
    var opened = Array.prototype.map.call(list.querySelectorAll("li details[open]"),
      function (d) { return d.parentNode.getAttribute("data-id"); });
    while (list.firstChild) {
      list.removeChild(list.firstChild);
    }
    rows.forEach(function (r) {
      list.appendChild(row(r, opened));
    });
    list.hidden = rows.length === 0;
    if (none) {
      none.hidden = rows.length > 0;
    }
  }

  var source = new window.EventSource("/approvals/events");
  source.addEventListener("pending", function (event) {
    var rows;
    try {
      rows = JSON.parse(event.data);
    } catch (err) {
      return;
    }
    render(rows);
  });
}());
