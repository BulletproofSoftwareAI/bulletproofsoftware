/* prd.js: the editor of a PRD and of a design (docs/design/prd-tool.md, design-tool.md). The pages
 * work without it, by form posts.
 *
 * With it the preview follows the typing: the form is posted to its own address with step=preview, which
 * stores nothing, and the preview of the answer takes the place of the old one. The markup is the
 * server's (bphome/markdown.py), never built here. A chosen file is read into the text field by
 * the browser and sent only with the form.
 *
 * Before a save the page asks the server whether the session still lives and takes a new form
 * token, so a session that ended (the dashboard was restarted) does not cost the typed text. The
 * text is kept in no browser storage.
 */
(function () {
  "use strict";
  var WAIT_MS = 900;
  var form = document.getElementById("prd-form");
  var text = document.getElementById("prd-text");
  var status = document.getElementById("prd-status");
  var file = document.getElementById("prd-file");
  var home = form.getAttribute("action").replace("/save", ""); // "/prd" or "/design"
  var limit = Number(form.getAttribute("data-bytes"));
  var first = text.value;
  var timer = null;
  var turn = 0;
  // An answer that shows typed text again (a refusal, or a preview by a form post) holds text
  // that is not saved.
  var unsaved = window.location.pathname !== home;
  var leaving = false;

  function say(line) {
    status.textContent = line;
  }

  function dirty() {
    return unsaved || text.value !== first;
  }

  function preview() {
    var mine = ++turn;
    var body = new URLSearchParams(new FormData(form));
    body.set("step", "preview");
    window.clearTimeout(timer);
    say("Updating the preview");
    window.fetch(form.action, { method: "POST", body: body, redirect: "manual" })
      .then(function (answer) {
        if (!answer.ok) {
          throw new Error("refused");
        }
        return answer.text();
      })
      .then(function (html) {
        var page = new DOMParser().parseFromString(html, "text/html");
        var next = page.querySelector("#preview .prd-scroll");
        var now = document.querySelector("#preview .prd-scroll");
        var top = now.scrollTop;
        var open = now.querySelector(".prd-sum").open;
        if (mine !== turn) {
          return; // a later preview is on its way
        }
        next = document.importNode(next, true);
        next.querySelector(".prd-sum").open = open;
        now.replaceWith(next);
        next.scrollTop = top;
        say("");
      })
      .catch(function () {
        if (mine === turn) {
          say("The preview could not be updated. Your text is still here.");
        }
      });
  }

  function save(button) {
    say("Saving");
    window.fetch(home + "?new=import", { redirect: "manual" })
      .then(function (answer) {
        if (answer.type === "opaqueredirect") {
          say("You are signed out. Sign in in another tab, then save again here. Your text is still here.");
          return null;
        }
        if (!answer.ok) {
          throw new Error("refused");
        }
        return answer.text();
      })
      .then(function (html) {
        var fresh, step;
        if (html === null) {
          return;
        }
        fresh = new DOMParser().parseFromString(html, "text/html")
          .querySelector("#prd-form input[name=csrf]");
        form.elements.csrf.value = fresh.value;
        step = document.createElement("input");
        step.type = "hidden";
        step.name = "step";
        step.value = button.value;
        form.appendChild(step);
        leaving = true;
        form.submit();
      })
      .catch(function () {
        say("The dashboard does not answer. Nothing was saved, and your text is still here.");
      });
  }

  function read(chosen) {
    if (chosen.size > limit) {
      say("That file is larger than " + limit / 1024 + " KiB.");
      return;
    }
    chosen.arrayBuffer()
      .then(function (bytes) {
        var heading;
        var content = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
        var title = form.elements.title;
        text.value = content;
        heading = /^#[ \t]+(.+?)[ \t#]*$/m.exec(content);
        if (!title.value && heading) {
          title.value = heading[1].slice(0, title.maxLength);
        }
        preview();
      })
      .catch(function () {
        say("That file is not UTF-8 text, so it was not imported.");
      });
  }

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    if (event.submitter && event.submitter.value === "save") {
      save(event.submitter);
    } else {
      preview();
    }
  });
  text.addEventListener("input", function () {
    window.clearTimeout(timer);
    timer = window.setTimeout(preview, WAIT_MS);
  });
  file.addEventListener("change", function () {
    var chosen = file.files[0];
    file.value = ""; // so that the same file can be chosen again
    if (chosen && (!dirty() || window.confirm("Replace the text with " + chosen.name + "?"))) {
      read(chosen);
    }
  });
  window.addEventListener("beforeunload", function (event) {
    if (dirty() && !leaving) {
      event.preventDefault();
    }
  });
  document.getElementById("prd-import").hidden = false;
}());
