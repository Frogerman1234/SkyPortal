import pytest

from portal_app import profiles as G
from portal_app import protocol as P
from portal_app.catalog import Catalog
from portal_app.config import Config
from portal_app.figures import FigureStore, blank_image
from portal_app.hotkeys import parse_hotkey
from portal_app.virtual_portal import VirtualPortal


def fig(store, cat, key):
    return store.load(cat.by_key[key])


@pytest.fixture
def cat():
    return Catalog()


def test_frames():
    assert P.build(b"R\x02\x1b") == b"\x0b\x14R\x02\x1b" + bytes(27)
    p = P.parse(P.build(b"C\x01\x02\x03"))
    assert p.kind == "msg" and p.headered and p.msg[:4] == b"C\x01\x02\x03"
    assert P.parse(b"\x0b\x17abc").kind == "audio"
    assert not P.parse(b"S".ljust(32, b"\0")).headered
    assert P.unpack_slots(P.pack_slots([1, 3, 2])) == [1, 3, 2] + [0] * 13
    assert P.crc16(b"123456789") == 0x29B1  # published CCITT-FALSE check value


def test_blank_image():
    a, b = blank_image(450, 12288), blank_image(450, 12288)
    assert len(a) == 1024 and a[:4] != b[:4]
    assert a[4] == a[0] ^ a[1] ^ a[2] ^ a[3]
    assert a[0x10:0x12] == (450).to_bytes(2, "little")
    assert a[0x1C:0x1E] == (12288).to_bytes(2, "little")
    assert int.from_bytes(a[0x1E:0x20], "little") == P.crc16(a[:0x1E])
    assert a[0x36:0x3A] == b"\x0f\x0f\x0f\x69" and a[0x3F6:0x3FA] == b"\x7f\x0f\x08\x69"


def test_reset_ids_and_layouts(cat):
    ids = {k: p.portal_id.hex() for k, p in G.PROFILES.items()}
    assert ids == {"ssa": "0128", "giants": "0148", "swap": "0203", "trap": "021b",
                   "super": "020a0302", "imag": "020a0508"}
    for p in G.PROFILES.values():
        assert [s.index for s in p.slots] == list(range(len(p.slots)))
        for e in cat.for_profile(p):  # every allowed figure has somewhere to go
            assert p.slot_for(e.kind) is not None, (p.key, e)
        assert VirtualPortal(p.portal_id).handle(b"R".ljust(30, b"\0")) == b"R" + p.portal_id
    kinds = {k: {e.kind for e in cat.for_profile(p)} for k, p in G.PROFILES.items()}
    assert "trap" in kinds["trap"] and "trap" not in kinds["super"]
    assert "vehicle" in kinds["super"] and "vehicle" not in kinds["imag"]
    assert "crystal" in kinds["imag"] and "swap_top" not in kinds["giants"]
    assert len({e.id for e in cat.entries if e.kind == "crystal"}) == 10
    tops = {e.id for e in cat.entries if e.kind == "swap_top"}
    assert tops == {e.id + 1000 for e in cat.entries if e.kind == "swap_bottom"}


def test_commands(tmp_path, cat):
    store = FigureStore(tmp_path)
    vp = VirtualPortal(b"\x02\x1b")
    f = fig(store, cat, "00016_00000")
    vp.place(1, f)
    pad = lambda m: m.ljust(30, b"\0")
    assert vp.handle(pad(b"A\x01")) == b"A\x01\xff\x77"
    assert vp.handle(pad(b"C\x0a\x14\x1e")) is None and vp.rgb == (10, 20, 30)
    assert vp.handle(pad(b"J")) == b"J" and vp.handle(pad(b"M\x01")) == b"M\x01\x00\x19"
    assert vp.handle(pad(b"L\x01")) is None
    for slot in (0x11, 0x21):  # both addressing forms
        r = vp.handle(pad(bytes((ord("Q"), slot, 1))))
        assert r[:3] == b"Q\x11\x01" and r[3:5] == b"\x10\x00" and len(r) == 19
    assert vp.handle(pad(b"Q\x10\x01")) == b"Q\x00\x01"  # empty slot
    assert vp.handle(pad(b"Q\x11\x40")) == b"Q\x01\x40"  # block out of range
    data = bytes(range(16))
    for slot in (0x11, 0x21):
        assert vp.handle(pad(bytes((ord("W"), slot, 8)) + data)) == b"W\x11\x08"
    assert vp.handle(pad(b"Q\x11\x08"))[3:] == data
    uid = f.read_block(0)
    vp.handle(pad(b"W\x11\x00" + data))
    assert f.read_block(0) == uid  # UID block is read-only


def trace(vp, slot, polls):
    out = []
    for _ in range(polls):
        out.append(P.unpack_slots(vp.word())[slot])
        vp.advance(1)
    return out


def test_swap_never_changes_a_slot_in_place(tmp_path, cat):
    store = FigureStore(tmp_path)
    vp = VirtualPortal(b"\0\0")
    a, b = fig(store, cat, "00016_00000"), fig(store, cat, "00026_00000")
    vp.place(0, a)
    assert trace(vp, 0, 9) == [3] * 8 + [1]
    vp.place(0, b)
    assert vp.shown(0) is b and vp.slots[0].figure is None
    assert trace(vp, 0, 17) == [2] * 2 + [0] * 6 + [3] * 8 + [1]
    assert vp.slots[0].figure is b
    vp.remove(0)
    assert trace(vp, 0, 10) == [2, 2] + [0] * 8
    # Rapid clicking ends on the last choice.
    vp.place(0, a); vp.place(0, b); vp.place(0, a)
    trace(vp, 0, 30)
    assert vp.slots[0].figure is a and vp.word() == 1
    # Moving a toy: it leaves the old slot before it shows up in the new one.
    vp.place(3, a)
    steps = [(vp.slots[0].state, vp.slots[3].state, vp.advance(1))[:2] for _ in range(20)]
    assert steps[-1] == (0, 1)
    assert next(i for i, s in enumerate(steps) if s[1]) > max(i for i, s in enumerate(steps) if s[0])


def test_storage(tmp_path, cat):
    store = FigureStore(tmp_path)
    f = fig(store, cat, "00680_21000")
    f.write_block(9, b"imaginator crystl"[:16])
    assert f.dirty and store.flush() and not f.dirty
    again = fig(FigureStore(tmp_path), cat, "00680_21000")
    assert again.read_block(9) == b"imaginator cryst"
    assert again.read_block(0) == f.read_block(0)
    assert store.path(f.key).with_name(f.key + ".bin.bak").exists()
    f.write_block(9, bytes(16))
    store._write = lambda *a: (_ for _ in ()).throw(OSError("disk full"))
    errors = []
    store.on_error = errors.append
    assert not store.flush() and f.dirty and "disk full" in errors[0]
    store.path("00016_00000").write_bytes(b"short")
    with pytest.raises(ValueError, match="damaged"):
        fig(store, cat, "00016_00000")


def test_config_survives_damage(tmp_path):
    path = tmp_path / "settings.json"
    c = Config(profile="trap")
    c.seats[2] = ["02000_08192", "01005_08192"]
    c.save(path)
    assert Config.load(path) == c
    path.write_text("{broken")
    assert Config.load(path) == Config() and path.with_suffix(".bad.json").exists()


def test_hotkey_parsing():
    assert parse_hotkey("1") == (0, 0x31)
    assert parse_hotkey("Ctrl+Alt+F5") == (3, 0x74)
    assert parse_hotkey("num0") == (0, 0x60) and parse_hotkey(" ") is None
    for bad in ("Foo+1", "Ctrl+Wat"):
        with pytest.raises(ValueError):
            parse_hotkey(bad)


def test_versions_and_filters(cat):
    giants, trap = G.PROFILES["giants"], G.PROFILES["trap"]
    assert len(cat.entries) == 702
    assert len(cat.for_profile(giants, (), ("regular",))) == 64
    names = [e.name for e in cat.for_profile(giants)]
    assert names.index("Gnarly Tree Rex") == names.index("Tree Rex") + 1
    assert cat.identify(112, 9999).name == "Tree Rex" and cat.identify(9, 0).name == "Eruptor"

    figures = {e.name for e in cat.for_profile(giants, ("water",), ("series2",)) if e.kind == "core"}
    assert figures == {"Gill Grunt (Series 2)", "Slam Bam (Series 2)", "Zap (Series 2)"}
    both = cat.for_profile(giants, ("water", "fire"), ("series2", "lightcore"))
    assert {"Eruptor (LightCore)", "Zap (Series 2)"} <= {e.name for e in both}

    # Series numbers count re-releases, whatever game they came with.
    version = {e.name: e.version for e in cat.entries}
    assert version["Anchors Away Gill Grunt"] == "series3"
    assert version["Tidal Wave Gill Grunt"] == "series4"
    assert version["Blizzard Chill"] == "series2"

    # A water-only game still needs its items and matching traps.
    kinds = {e.kind for e in cat.for_profile(trap, ("water",), ("series2",))}
    assert {"trap", "item", "location"} <= kinds
    assert all(e.element in ("water", "") for e in cat.for_profile(trap, ("water",), ()))


def test_every_figure_is_reachable(cat):
    for e in cat.entries:
        shown = [p for p in G.PROFILES.values()
                 if e in cat.for_profile(p, (e.element,), (e.version,))]
        assert shown and all(p.slot_for(e.kind) is not None for p in shown), e
