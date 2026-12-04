import pytest

from poe2agent import buildcode
from poe2agent.buildcode import BuildSourceError, decode_code, encode_xml, paste_url, resolve

POE2_XML = '<?xml version="1.0" encoding="UTF-8"?>\n<PathOfBuilding2><Build level="90"/></PathOfBuilding2>'
POE1_XML = '<?xml version="1.0" encoding="UTF-8"?>\n<PathOfBuilding><Build level="90"/></PathOfBuilding>'


def test_code_round_trip():
    assert decode_code(encode_xml(POE2_XML)) == POE2_XML


def test_decode_accepts_standard_base64_alphabet_and_whitespace():
    code = encode_xml(POE2_XML).replace("-", "+").replace("_", "/")
    assert decode_code(code[:20] + "\n " + code[20:]) == POE2_XML


def test_decode_rejects_garbage():
    with pytest.raises(BuildSourceError):
        decode_code("definitely not a build code")


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("https://pobb.in/Igv-YtdqJ4qk", "https://pobb.in/pob/Igv-YtdqJ4qk"),
        ("https://pobb.in/Igv-YtdqJ4qk/raw", "https://pobb.in/pob/Igv-YtdqJ4qk"),
        ("https://poe.ninja/poe2/pob/abc123", "https://poe.ninja/poe2/pob/raw/abc123"),
        ("https://poe2.ninja/pob/abc123", "https://poe.ninja/poe2/pob/raw/abc123"),
        ("https://pastebin.com/AbCd1234", "https://pastebin.com/raw/AbCd1234"),
    ],
)
def test_paste_links_map_to_raw_urls(link, expected):
    assert paste_url(link)[0] == expected


def test_resolve_link_fetches_and_decodes(monkeypatch):
    seen = []

    def fake_fetch(url, timeout=20.0):
        seen.append(url)
        return encode_xml(POE2_XML)

    monkeypatch.setattr(buildcode, "fetch_text", fake_fetch)
    resolved = resolve("pobb.in/Igv-YtdqJ4qk?source=share#build")
    assert seen == ["https://pobb.in/pob/Igv-YtdqJ4qk"]
    assert resolved.source == "pobb.in"
    assert resolved.xml == POE2_XML


def test_bad_share_page_has_a_readable_error(monkeypatch):
    monkeypatch.setattr(buildcode, "fetch_text", lambda url: "<html>not found</html>")
    with pytest.raises(BuildSourceError, match="Could not load the pobb.in build"):
        resolve("pobb.in/example")


def test_resolve_raw_xml_and_file(tmp_path):
    assert resolve(POE2_XML).xml == POE2_XML
    path = tmp_path / "build.txt"
    path.write_text(encode_xml(POE2_XML))
    assert resolve(str(path)).xml == POE2_XML


def test_poe1_builds_are_refused():
    with pytest.raises(BuildSourceError, match="Path of Exile 1"):
        resolve(encode_xml(POE1_XML))


def test_unknown_links_are_refused():
    with pytest.raises(BuildSourceError, match="Unsupported link"):
        resolve("https://example.com/build")
