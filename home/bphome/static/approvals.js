/* Task 5.2: keeps the governance approvals list live (the overview's "Needs you" panel and
   the Approvals view). The server sends the list as server-sent events from
   /approvals/events, on this origin, with the session cookie; each change replaces the
   list. Every field is the workspace's text: it is set with textContent, and the rows are
   built with DOM calls, never from markup. Without this script the page still shows the
   list as it was when it loaded. */
(function () {
  "use strict";
  var list = document.querySelector("[data-approvals]");
  if (!list || typeof window.EventSource !== "function") {
    return;
  }
  var none = document.querySelector("[data-approvals-none]");
  var token = list.getAttribute("data-approvals") === "decide" ? list.getAttribute("data-csrf") : null;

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

  function row(r) {
    var li = el("li");
    li.setAttribute("data-id", String(r.id));
    li.appendChild(el("b", null, r.tool));
    li.appendChild(document.createTextNode(" "));
    li.appendChild(el("span", "sub", r.requester));
    li.appendChild(el("p", null, r.summary));
    li.appendChild(el("span", "sub", "Waits until " + r.expires));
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

  function render(rows) {
    if (!Array.isArray(rows)) {
      return;
    }
    while (list.firstChild) {
      list.removeChild(list.firstChild);
    }
    rows.forEach(function (r) {
      list.appendChild(row(r));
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
