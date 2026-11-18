"""No private value or sample text from the design mockup (Task 1.7 S3, plan Revision 6, call 7).

The approved mockup (outside the repo) holds two private values of the owner, a mesh network
address and a personal model tag, and sample text throughout. Only its design tokens and
layout are carried over. This test holds the values only as SHA-256 hashes, so the repo
never contains them, and checks:
  - every tracked or new file in the repo: no IPv4-shaped or model-tag-shaped token whose
    hash is one of the two private values;
  - every template and static file of the home app: no IPv4 address and no model tag at all
    (generic rules, whatever the value);
  - every text fragment and attribute text of the templates, the static files and every
    rendered page: none is one of the mockup's own sentences (by hash, after collapsing
    whitespace and case; fragments of 20 characters or more; the brand lockup,
    BulletproofSoftware.ai over "Dashboard", the product's own, is not counted).
The hashes were computed from the mockup by a script that prints hashes only.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import re
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "home"))

from bphome import app as home_app  # noqa: E402
from bphome.collector import Collector, Result, Source  # noqa: E402
from bphome.lights import LIGHTS  # noqa: E402
from bphome.gate import Gate  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402
from bphome.store import Store  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bphome import cheap_hasher, open_gate, signed_in  # noqa: E402

HOME = REPO_ROOT / "home" / "bphome"
IPV4 = re.compile(r"(?<![0-9.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9]|\.[0-9])")
MODEL_TAG = re.compile(r"(?<![A-Za-z0-9._-])[A-Za-z][A-Za-z0-9._-]*:[0-9][A-Za-z0-9._-]*"
                       r"(?![A-Za-z0-9._-])")
GENERIC_MODEL_TAG = re.compile(r"\b[a-z][a-z0-9.]*:[0-9]+(?:\.[0-9]+)?b\b", re.I)
MIN_FRAGMENT = 20

# SHA-256 of the two private values.
PRIVATE = {
    "063b803351271d9c7c0cd76cda6740dcc5360c5b29a5591d93f6d6eef070f43b",
    "67a86d1e56b9febbd5b2a9b5f2cbec77e71696655289842f6e90e865c65f32c6",
}
# SHA-256 of each normalised mockup text fragment of 20 characters or more.
MOCKUP_TEXT = {
    "0097e0d05d4bc80e42306ccb580f4845d134cf4b9601bd218d15e498cb02742e",
    "016b593b5f25f52197fa7980d4ade28304ea1a0bdeb5f22b6c89be0bb5edadd3",
    "0691d62d964494acdfd0af52926a737104143837693fbb840a0fb016a0bbe8be",
    "07702b4f9d638e96334bfe93e39aa5ab5c008190d4da9810abba7d0b4a52c103",
    "08d117dafe72a84d7cce1c6f4bb153a46ee5ccdd46b968c6e902f4c419be186a",
    "09c2db07ae949c6cc6bf9cc9b402467c81023a9aa1bb470d00d756b92b1028d8",
    "1221bad4d773f82ac4e38de9588e175108f502fd5100efd573b088ecb4244e59",
    "14288874d89c5b31513c9782647c69cceda0620206b32a773f8d6eeb9790e8f6",
    "17254e333a0b39b497d3a4bcc6c5392a3dd82e5defe2adb2d36ba743ccbcb4a2",
    "1a93634262eebd1e9990b6885bd20835a64ed312145ecaa5da61bb361c54dcd3",
    "1cb39ea38f8f2815925f4f30d9cdc93393069945694936dbb3595d34826e7b70",
    "1d5608ec61b53dce2e7b1e4abcc8b45b7a70d5000063193806b09d90e7a74a1c",
    "1d5ce5484c82c3241a115227a987d7d60c4acf88fbbac2dec62d56874b8d0feb",
    "1f045033cba8a920797e4501ad68a1e4be457ca55c534ffd2278cc8b1d5507d0",
    "232b822298720e388f2456dce3ae311738234313542b592ebc1a6c0fa4d33d8b",
    "28d102710961ef14db5718fbd54cd6d3dc138c7c782f4e9a79e6362746865770",
    "2934d6cb31e4e0a6e752c6c086e8a4c83fc736211987ac18fdb7e13c39441445",
    "2fd27a27bc7e7d4e9367bdd661c94481de77a4ea556ec721d4649c216a273afd",
    "37a7cf5b8a38664ac5141cdd0c61125601cb057ce6f1c3ae6e415003efdae79d",
    "3a8d111210b2232c78cb70e6da64e2712ea6c025679dc4e6961c73cf0a7e8554",
    "41dd67a81e25ce7e698861ca5b5471af8da76ef1bbdb7440569c77952da20049",
    "4308626f2cf2045cff978807ad90b2deeddea4aeed8d37c22ded395415e3a709",
    "439886d5bebc08b9875b1998bdf143e6c563675daa52ad7ace08cc4d5538f2d7",
    "4ebb8710a55b7468f5f0d54f9a7aa4bfb97d33b63de41b45a8510b76667bacc1",
    "4f1388ed880fd33273bfc62ddd1d0a81d26946a2bcd34d61e2c52368900b0c13",
    "4f369974728b1cbc576786529e1bd98819b36335226080c3fe2f37f50e57bf86",
    "5812fce385b760d95bd22ba373805b24f92f16d76d06796301425e3e960f9e98",
    "592ab52d333bbdbfd0ba4e672627235af0233423a6837f38925f345a783bab64",
    "5caea4a810d8f507301dbe841ddc05dbea0934cc42508cf2d18ce84e2070b2ac",
    "5cc0eea456506131b5bfa1c231dcb6e13799dc61224f9962fe19fcb837ca5864",
    "5e3003cc2ff518898d6c6190ca4ef902b218b925804dd8f29ac0c7e5afcb7da2",
    "5f050bff79444318e8486a1e511bf2dad2cb520fb3e76e392880e505886644ec",
    "5f18e5115557e245fdeb8f0d8f18be12d7e36036ef234c6e786df411869bfd08",
    "61d406701f95cddbe631e8f9254d37abd9bc37a8d5af32f47379e99a66596c93",
    "68ca0962824be39213cb68c039c50a33952d576933ab3ec7b613561b37e111cc",
    "6ffa14dbc8476920a7c9bb8b6c331514b4a26dd579e3d0e04a7dd9e9d503295e",
    "74ac4f2257a5bcd611981e2eac3d98cdce713d86f82eb80ece76cab0aec7ad37",
    "7f226c1e456cb1c25ace7a4f1555bf2f6c49bb0125195f606f68e1408d4e32fb",
    "808003e2d31c6766f37f4aab14f8a3472b60d5e70e793722913b8b748c913bb9",
    "8379d57ed6be8bfb91583cfe934178d6674e0543f3c56262c80e009a0013a51e",
    "83ccbd578b097ea7dabd3351019b76b25f40a754d7b806e6ef0b8d8ee87ce72a",
    "84954c041b86e56b47fc56ca50f99677d4ce8e0dc5ea0cf2f368d274b0d06543",
    "8d985107eba0c3fee8f3fc8cc87a87faa4e93a8bfc0d7cfda3eec09a1f1d95d7",
    "933cabc476078045d639a4308055e336f6780720d82d2255666317ce368566af",
    "9940c33b2719bb3c4121d01afec49f23ead1cbf2c4d7afbd07cc73aea75a1e3a",
    "9b7b96adb8e756e96c1d51caf80767d967e8b76bb500fe0a0173570c8765d894",
    "a6c0ba2469f9938ed52bebe7ba1b3fd826248eb003466dfad5f58affb4b214ab",
    "b0b6007d89ee78210a3ec904551d5a439c2894f1e7a57c2a2c72b7ca2ac50611",
    "b0d56adc7e67dd659650713cab1b9be7e822d849f19b91fb23ef1fde8a7d5ebe",
    "b1360a70cc1ac8bfbe53b3a39db691d932e25925f787950cfe3ca6c2c4475d41",
    "b1b451317f946ef2f444d31fe52db81ee96bb9329f922c79de2774dd31a52395",
    "b32588f554615c0cf732840db3e2a9d59f39f967c11fe51ccf997013442faac5",
    "b7c7a5f0c8a01445d5f0c146aa3a8aa9ef1172ff2f9b9a987658518202d435a5",
    "b7ceffc51a593b2023459b9182ab371bc15c8f48670981bf8dafa51dbf91fe53",
    "b827cc582b71d5f4cbcc20dfab3a0cae238140e95126305d0d0d78d0868ed09a",
    "c3097048ce1892a36e8676294ac658680d7bf593532716d0404e79c11e4b99d4",
    "d6920725157eace6262fcb751e3124c9171e190a94ca9b5bf53ad01ea463f61a",
    "d789827ff4594d1f014b00e8c4e1ded30d32cf0446d291cdd643fd36edcde516",
    "d861d8a27a2c3268e430c32bb3adfbcb6f6b7d0073a8eec77cfa78dda4b77aab",
    "d94df989cc5041c648c6a33b2f96749562a9c1c2e8e311d7ba230d27a08645f8",
    "dc41d660597c9dea2c6b151d4679cfa057172b63f1e3e220fc913af5cf67186f",
    "dc803087253929df8cad95c82bc22180dd1394f3b89ee0c799b9f48cc370ddd8",
    "dd8a2585e49a72868f68d9320b9aec4f3cb31a799d6472b6a12f3b13639e08ef",
    "e11173eea53a3181770ddd367df0a4cb23d5ca80f16a044604e4159bdbc76504",
    "e44824d0db29dfa629dd9320f11c0258dc3d2dbb3b697ce94798d1c5431ac8b3",
    "e6e02c4cbb318b1cc80ce9f3490f56962b5f87dd9d5a928011953112849f66c6",
    "edd1b8dff9cbb88f9910b796d83c746803daf3d7612a284313298e9fd503d567",
    "f119a007da3356034235c009e9f712b48cdc8d0a966ff8fc6967bbc379cd96d0",
    "f270d09109c98b73ed20407403aecc0153bcd52d18eb779f78e0cfd0a84ca132",
    "f7729a84581258828cce2302c20e4721f8806df369cf0b414c63a04c05a32af4",
    "f7bb5268415607ad45526c1c98f46c189590a996b539a98c44568b624689c3a2",
    "fccabf6bc5d8bcb09ba43486271dd8d55752cb9da62c48c568451bb4391eb404",
}


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def private_hits(text: str, hashes: set[str] = PRIVATE) -> list[str]:
    """The kinds of private token found in text (never the token itself)."""
    hits = []
    for kind, pattern in (("an address", IPV4), ("a model tag", MODEL_TAG)):
        if any(sha(m.group(0)) in hashes for m in pattern.finditer(text)):
            hits.append(kind)
    return hits


def fragments(markup: str) -> set[str]:
    """Text nodes, attribute texts and whole element texts of an HTML or text file."""
    out = set()
    for value in re.findall(r'(?:aria-label|title|alt|placeholder|content)="([^"]*)"', markup):
        out.add(norm(html.unescape(value)))
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", markup, flags=re.S)
    for piece in re.split(r"<[^>]+>", text):
        out.add(norm(html.unescape(piece)))
    for inner in re.findall(r"<(p|li|span|h1|h2|h3|strong|div)\b[^>]*>(.*?)</\1>", text, re.S):
        out.add(norm(html.unescape(re.sub(r"<[^>]+>", "", inner[1]))))
    for line in markup.splitlines():
        out.add(norm(line))
        out |= {norm(q) for q in re.findall(r'"([^"]{%d,})"' % MIN_FRAGMENT, line)}
    # Each sentence on its own too, so a mockup sentence inside a longer text is found.
    pieces = set()
    for f in out:
        pieces.add(f.rstrip("."))
        pieces |= {x.rstrip(".") for x in re.split(r"(?<=[.!?:;])\s+", f)}
    return {f for f in pieces if len(f) >= MIN_FRAGMENT}


def mockup_hits(markup: str, hashes: set[str] = MOCKUP_TEXT) -> int:
    return sum(1 for f in fragments(markup) if sha(f) in hashes)


def repo_files() -> list[Path]:
    names = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                           cwd=REPO_ROOT, capture_output=True, check=True).stdout.split(b"\0")
    return [REPO_ROOT / n.decode() for n in names if n and (REPO_ROOT / n.decode()).is_file()]


def own_files() -> list[Path]:
    return sorted(p for p in HOME.rglob("*") if p.is_file() and p.suffix in (".html", ".css", ".js",
                                                                              ".py"))


def rendered_pages(tmp_path) -> list[str]:
    class Clock:
        t = 1_800_000_000.0

        def __call__(self):
            return self.t

    async def fine():
        return {s.name: Result("green", f"{s.name}: ok") for s in LIGHTS}

    async def broken():
        return {s.name: Result("red", f"{s.name}: not reachable", "Run docker compose logs") for s in LIGHTS}

    pages = []
    for answer in (fine, broken):
        (tmp_path / "s").mkdir(exist_ok=True)
        clock = Clock()
        collector = Collector([Source("all", tuple(s.name for s in LIGHTS), answer)],
                              SecretStore(tmp_path / "s"), clock=clock)
        # Task 3.1: the pages are served only once setup is complete, so the app gets a
        # gate that is; the setup page itself is read from one that is not.
        (tmp_path / answer.__name__).mkdir()
        # Task 3.2: and only to a session, so the client carries one; the sign-in page is
        # read without it.
        app = home_app.create_app(collector, clock=clock, start_collector=False,
                                  gate=open_gate(tmp_path / answer.__name__),
                                  hasher=cheap_hasher())
        client = signed_in(app, clock)
        (tmp_path / answer.__name__ / "marks").mkdir()
        closed = TestClient(home_app.create_app(
            collector, clock=clock, start_collector=False,
            gate=Gate(Store(tmp_path / answer.__name__ / "gate-data"),
                      str(tmp_path / answer.__name__ / "marks")), hasher=cheap_hasher()))
        served = [client.get(path, follow_redirects=False).text for path in home_app.ROUTES]
        asyncio.run(collector.run_round())
        served += [client.get(path, follow_redirects=False).text for path in home_app.ROUTES]
        assert not any('action="/login"' in page for page in served), "a page was the sign-in form"
        pages += served
        login = TestClient(app).get("/login", follow_redirects=False).text
        assert 'action="/login"' in login
        pages.append(login)
        pages.append(closed.get("/setup", follow_redirects=False).text)
        assert all(pages), "a page came back empty: the scan would prove nothing"
    return pages


def test_hashes_are_well_formed():
    assert len(PRIVATE) == 2 and len(MOCKUP_TEXT) >= 40
    assert all(re.fullmatch(r"[0-9a-f]{64}", h) for h in PRIVATE | MOCKUP_TEXT)


def test_the_scanners_catch_a_planted_value():
    """The checks below can fail: a value whose hash is listed is found in any context."""
    planted_ip, planted_tag = "10.20.30.40", "examplemodel:7b-ctx"
    hashes = {sha(planted_ip), sha(planted_tag)}
    assert private_hits(f"run csf -a {planted_ip} now", hashes) == ["an address"]
    assert private_hits(f"`ollama pull {planted_tag}`", hashes) == ["a model tag"]
    assert private_hits("10.20.30.41 and examplemodel:7b-ctx2", hashes) == []
    assert GENERIC_MODEL_TAG.search("pull llama3.2:3b now") and IPV4.search("at 192.168.1.9.")
    sentence = "A sentence that came from the mockup, word for word."
    assert mockup_hits(f"<p>  {sentence.upper()} </p>", {sha(norm(sentence).rstrip("."))}) == 1
    assert mockup_hits(f"<p>A <b>sentence</b> that came from the mockup, word for word.</p>",
                       {sha(norm(sentence).rstrip("."))}) == 1
    inner = "Another sentence the mockup used for its sample panel"
    assert mockup_hits(f'X = ("Our own words come first. {inner}. And then more.")',
                       {sha(norm(inner).rstrip("."))}) == 1


def test_no_private_mockup_strings(tmp_path):
    found = {}
    for path in repo_files():
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        hits = private_hits(text)
        if hits:
            found[str(path.relative_to(REPO_ROOT))] = hits
    assert not found, f"a private value of the mockup is in: {found}"
    for path in own_files():
        text = path.read_text()
        if path.suffix != ".py":
            assert not IPV4.search(text), f"{path.name} holds an IPv4 address"
            assert not GENERIC_MODEL_TAG.search(text), f"{path.name} holds a model tag"
        assert mockup_hits(text) == 0, f"{path.name} reuses the mockup's text"
    for page in rendered_pages(tmp_path):
        assert not private_hits(page) and not IPV4.search(page)
        assert mockup_hits(page) == 0, "a rendered page reuses the mockup's text"
