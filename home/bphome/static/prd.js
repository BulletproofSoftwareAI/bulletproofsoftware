/* prd.js: the editor of a PRD and of a design (docs/design/prd-tool.md, design-tool.md). The pages
 * work without it, by form posts.
 *
 * With it the preview follows the typing: the form is posted to its own address with step=preview, which
 * stores nothing, and the preview of the answer takes the place of the old one. The markup is the
 * server's (bphome/markdown.py), never built here. A chosen file is read into the text field by
 * the browser and sent only with the form.
 *
 * Before a save the page asks the server whether the session still lives and takes a new form
 * token, so a session that ended (the dashboard was restarted) does not cost the typed text. One
 * save runs at a time: a second click does nothing until the first is answered or has failed. The
 * text is kept in no browser storage.
 */
(function () {
  "use strict";
  var WAIT_MS = 900;
  var SAVE_MS = 20000;
  var form = document.getElementById("prd-form");
  var text = document.getElementById("prd-text");
  var status = document.getElementById("prd-status");
  var file = document.getElementById("prd-file");
  var home = form.getAttribute("action").replace("/save", ""); // "/prd" or "/design"
  var limit = Number(form.getAttribute("data-bytes"));
  var most = Number(text.getAttribute("data-lines"));
  var fields = ["title", "folder", "note", "text"];
  var choice = form.elements.prd; // only a design names a PRD
  var first = text.value;
  var opened = typed();
  var timer = null;
  var turn = 0;
  // An answer that shows typed text again (a refusal, or a preview by a form post) holds text
  // that is not saved.
  var unsaved = window.location.pathname !== home;
  var leaving = false;
  var saving = false;
  var late = null;
  // form.submit() sends no button, so this field names the step, once however often it is saved.
  var step = document.createElement("input");
  step.type = "hidden";
  step.name = "step";

  function say(line) {
    status.textContent = line;
  }

  // Every field that a save keeps.
  function typed() {
    return JSON.stringify(fields.map(function (name) {
      return form.elements[name].value;
    }).concat(choice ? choice.value : []));
  }

  function dirty() {
    return unsaved || typed() !== opened;
  }

  // Why the text is too large to send, or "". The front door answers a form that is much too large
  // with a page that does not have the text.
  function excess() {
    if (new TextEncoder().encode(text.value).length > limit) {
      return "The text is larger than " + limit / 1024 + " KiB. It is not sent, and it is still here. Shorten it.";
    }
    if (most && text.value.split("\n").length > most + 1) {
      return "The text has more than " + most.toLocaleString("en") + " lines. It is not sent, and it is still here. Shorten it.";
    }
    return "";
  }

  // What is typed while a save waits would not be in it.
  function lock(on) {
    fields.forEach(function (name) {
      form.elements[name].readOnly = on;
    });
    // A choice has no readOnly, and a disabled one is not sent: its other options go.
    Array.from(choice ? choice.options : []).forEach(function (option) {
      option.disabled = on && !option.selected;
    });
    file.disabled = on;
  }

  function preview() {
    var mine = ++turn;
    var body;
    window.clearTimeout(timer);
    if (excess()) {
      say(excess());
      return;
    }
    body = new URLSearchParams(new FormData(form));
    body.set("step", "preview");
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

  // The save ended without a new page. Another one may start.
  function ended(line) {
    window.clearTimeout(late);
    saving = false;
    leaving = false;
    lock(false);
    step.remove();
    say(line);
  }

  function save() {
    if (saving) {
      return;
    }
    if (excess()) {
      say(excess());
      return;
    }
    saving = true;
    lock(true);
    say("Saving");
    window.fetch(home + "?new=import", { redirect: "manual", signal: AbortSignal.timeout(SAVE_MS) })
      .then(function (answer) {
        if (answer.type === "opaqueredirect") {
          ended("You are signed out. Sign in in another tab, then save again here. Your text is still here.");
          return null;
        }
        if (!answer.ok) {
          throw new Error("refused");
        }
        return answer.text();
      })
      .then(function (html) {
        var fresh;
        if (html === null) {
          return;
        }
        fresh = new DOMParser().parseFromString(html, "text/html")
          .querySelector("#prd-form input[name=csrf]");
        form.elements.csrf.value = fresh.value;
        step.value = "save";
        form.appendChild(step);
        leaving = true;
        form.submit();
        // Stopped, or not answered: the page is still here, and so is the text.
        late = window.setTimeout(function () {
          ended("The dashboard has not answered yet. Your text is still here. Look at the list in " +
            "another tab before you save again: it may be saved.");
        }, SAVE_MS);
      })
      .catch(function () {
        ended("The dashboard does not answer. Nothing was saved, and your text is still here.");
      });
  }

  // The first "# " heading without its closing hashes, or "". They are cut in a loop: a pattern
  // that looks for the end of the title tries again at each space of a long line.
  function headingOf(content) {
    var found = /^#[ \t]+(.+)$/m.exec(content);
    var title = found ? found[1] : "";
    var end = title.length;
    while (end > 1 && " \t#".indexOf(title.charAt(end - 1)) >= 0) {
      end -= 1;
    }
    return title.slice(0, end);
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
        heading = headingOf(content);
        if (!title.value && heading) {
          title.value = heading.slice(0, title.maxLength);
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
      save();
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
    if (chosen && ((!unsaved && text.value === first) || window.confirm("Replace the text with " + chosen.name + "?"))) {
      read(chosen);
    }
  });
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) { // the Back button brought this page back as it was left
      ended("");
    }
  });
  window.addEventListener("beforeunload", function (event) {
    if (dirty() && !leaving) {
      event.preventDefault();
    }
  });
  document.getElementById("prd-import").hidden = false;
}());
