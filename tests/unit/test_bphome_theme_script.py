"""theme.js hands the dashboard's light or dark choice to the pages in its frames. The whole file
runs with node, with stand-ins for the page."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "home/bphome/static/theme.js"
NODE = shutil.which("node")
PAGE = """
function element(tag) {
  var set = {};
  return {tagName: tag, on: {},
    getAttribute: function (name) { return name in set ? set[name] : null; },
    setAttribute: function (name, value) { set[name] = value; },
    addEventListener: function (name, run) { this.on[name] = run; }};
}
var store = SAVED === null ? {} : {"bp-theme": SAVED};
var own = element("IFRAME"), other = element("IFRAME"), button = element("BUTTON"), heard = [];
own.contentDocument = {documentElement: element("HTML")};
other.contentDocument = null;  // another origin, or a sandboxed page
var document = {documentElement: element("HTML"),
  addEventListener: function (name, run, capture) { heard.push([name, run, capture === true]); },
  getElementById: function (id) { return id === "theme" ? button : null; },
  querySelector: function () { return null; },
  querySelectorAll: function (what) { return what === "iframe" ? [own, other] : []; }};
var window = {matchMedia: function () { return {matches: false, addEventListener: function () {}}; },
  localStorage: {getItem: function (key) { return key in store ? store[key] : null; },
                 setItem: function (key, value) { store[key] = value; }}};
function fire(name, target) {
  // A frame's "load" does not bubble: only a capturing listener on the document hears it.
  heard.forEach(function (one) {
    if (one[0] === name && (name !== "load" || one[2])) { one[1]({target: target}); }
  });
}
function framed() { return own.contentDocument.documentElement.getAttribute("data-theme"); }
"""
STEPS = """
var seen = [];
fire("DOMContentLoaded", document);
fire("load", element("LINK")); fire("load", own); fire("load", other); seen.push(framed());
button.on.click(); seen.push(framed());
own.contentDocument = {documentElement: element("HTML")};  // a link followed inside the frame
fire("load", own); seen.push(framed());
button.on.click(); seen.push(framed());
console.log(JSON.stringify(seen));
"""


@pytest.mark.skipif(NODE is None, reason="node runs the script")
@pytest.mark.parametrize("saved, seen", [
    ("dark", ["dark", "light", "light", "dark"]),
    ("light", ["light", "dark", "dark", "light"]),
    (None, [None, "dark", "dark", "light"]),  # no choice yet: the page follows the system itself
])
def test_a_framed_page_gets_the_choice_on_load_and_on_each_switch(saved, seen):
    code = f"var SAVED = {json.dumps(saved)};" + PAGE + SCRIPT.read_text("utf-8") + STEPS
    ran = subprocess.run([NODE], input=code, capture_output=True, text=True, timeout=30)
    assert ran.returncode == 0, ran.stderr
    assert json.loads(ran.stdout) == seen
