"""The script of the PRD and Design editors (home/bphome/static/prd.js): the title that an imported
file gives. The functions are taken from the file and run with node, with stand-ins for the page."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "home/bphome/static/prd.js"
NODE = shutil.which("node")
SPACES = "x" + " " * 200_000 + "y"
PAGE = """
var limit = 262144, text = {}, form = {elements: {title: {value: "", maxLength: 300000}}};
function preview() {}
function say(line) { throw new Error(line); }
"""


def imported(content):
    """The title that the editor's import gives for a file with ``content``."""
    script = SCRIPT.read_text("utf-8")
    code = PAGE + "".join(re.findall(r"^  function (?:headingOf|read)\(.*?^  \}\n", script, re.S | re.M)) + f"""
read(new Blob([{json.dumps(content)}]));
setTimeout(function () {{ console.log(JSON.stringify(form.elements.title.value)); }}, 200);"""
    ran = subprocess.run([NODE], input=code, capture_output=True, text=True, timeout=30)
    assert ran.returncode == 0, ran.stderr
    return json.loads(ran.stdout)


@pytest.mark.skipif(NODE is None, reason="node runs the script")
@pytest.mark.parametrize("content, title", [
    ("# Shop", "Shop"), ("# Shop ##", "Shop"), ("#\tShop\t#\t", "Shop"), ("# A # B", "A # B"),
    ("# #", "#"), ("text\n## Two\n# One\r\n# Next", "One"), ("#Shop\n", "")])
def test_an_imported_file_gives_its_first_heading_as_the_title(content, title):
    assert imported(content) == title


@pytest.mark.skipif(NODE is None, reason="node runs the script")
@pytest.mark.parametrize("title", [SPACES, SPACES.replace(" ", "#")], ids=["spaces", "hashes"])
def test_a_long_heading_does_not_freeze_the_tab(title):
    """It took minutes; the 30 seconds are for a busy computer."""
    assert imported("# " + title) == title
