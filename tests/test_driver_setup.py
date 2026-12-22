import hashlib

import pytest

from portal_app import driver_setup as D


def test_pin_is_consistent():
    assert D.VERSION in D.URL and D.VERSION != D.BAD_VERSION
    assert D.URL.startswith("https://github.com/vadimgrn/usbip-win2/") and len(bytes.fromhex(D.SHA256)) == 32


def test_only_a_matching_download_survives(tmp_path):
    src, out = tmp_path / "src", tmp_path / "out"
    src.write_bytes(b"installer" * 50_000)
    good, seen = hashlib.sha256(src.read_bytes()).hexdigest(), []
    D.download(out, src.as_uri(), good, seen.append)
    assert out.read_bytes() == src.read_bytes() and seen[-1] == 100
    with pytest.raises(D.SetupError, match="checksum"):
        D.download(out, src.as_uri(), "0" * 64)
    assert not out.exists()
    with pytest.raises(D.SetupError, match="Download failed"):
        D.download(out, (tmp_path / "missing").as_uri(), good)
