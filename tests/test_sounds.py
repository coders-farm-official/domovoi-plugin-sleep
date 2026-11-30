"""Pure-unit sound tests: key normalization, catalog scanning, spoken
resolution, and generation drift (ffmpeg mocked — the fake just creates
the output file the real one would)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from domovoi_plugin_sleep import sounds

from tests.conftest import make_settings


def _folder(tmp_path, cfg=None) -> Path:
    """The sounds folder: in the plugin's own data folder (1.5.0)."""
    return tmp_path / "data" / "sounds"


def _seed_builtins(tmp_path, cfg, *stems: str) -> Path:
    folder = _folder(tmp_path, cfg)
    folder.mkdir(parents=True, exist_ok=True)
    for stem in stems:
        (folder / f"{stem}.ogg").write_bytes(b"ogg")
    return folder


# ─── normalize_key ───────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Brown Noise", "brown noise"),
        ("Rain_On-Tent!", "rain on tent"),
        ("  ocean   waves ", "ocean waves"),
        ("box-fan (loud)", "box fan loud"),
    ],
)
def test_normalize_key(raw, expected):
    assert sounds.normalize_key(raw) == expected


# ─── catalog ─────────────────────────────────────────────────────────────

def test_catalog_builtins_and_user_files(tmp_path):
    cfg = make_settings()
    folder = _seed_builtins(tmp_path, cfg, "white-noise", "ocean")
    (folder / "Rain On Tent.mp3").write_bytes(b"mp3")
    (folder / "notes.txt").write_text("not audio")
    (folder / sounds.SIDECAR_NAME).write_text("{}")

    cat = sounds.catalog(_folder(tmp_path))
    assert set(cat) == {"white noise", "ocean", "rain on tent"}
    assert cat["white noise"].builtin is True
    assert cat["rain on tent"].builtin is False
    assert cat["rain on tent"].title == "Rain On Tent"


def test_catalog_missing_folder_is_empty(tmp_path):
    cfg = make_settings()
    assert sounds.catalog(_folder(tmp_path)) == {}


# ─── resolve (the voice pattern strips the sounds/noise suffix) ──────────

@pytest.mark.parametrize(
    "spoken,expected_key",
    [
        ("white", "white noise"),            # "play white noise" capture
        ("white noise", "white noise"),
        ("brown", "brown noise"),
        ("ocean", "ocean"),
        ("waves", "ocean"),                  # alias
        ("the ocean", "ocean"),              # alias
        ("fan", "fan"),
        ("rain", "rain"),                    # natural pack
        ("thunder", "thunderstorm"),         # alias
        ("storm", "thunderstorm"),           # alias
        ("fireplace", "campfire"),           # alias
        ("creek", "stream"),                 # alias
        ("crickets", "crickets"),
        ("rain on tent", "rain on tent"),    # user file
        ("Rain On Tent", "rain on tent"),
    ],
)
def test_resolve_variants(tmp_path, spoken, expected_key):
    cfg = make_settings()
    folder = _seed_builtins(
        tmp_path, cfg, "white-noise", "brown-noise", "soft-fan", "ocean",
        "rain", "thunderstorm", "campfire", "stream", "crickets",
    )
    (folder / "rain on tent.mp3").write_bytes(b"mp3")
    sound = sounds.resolve(_folder(tmp_path), spoken)
    assert sound is not None and sound.key == expected_key


def test_resolve_unknown_is_none(tmp_path):
    cfg = make_settings()
    _seed_builtins(tmp_path, cfg, "white-noise")
    assert sounds.resolve(_folder(tmp_path), "whale songs") is None


# ─── a person's own sounds ───────────────────────────────────────────────

@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Rain On Tent.mp3", "Rain On Tent.mp3"),
        ("C:\\Users\\alex\\Music\\box fan.ogg", "box fan.ogg"),
        ("../../etc/passwd.mp3", "passwd.mp3"),
        ("notes.txt", None),
        (".hidden.mp3", None),
        ("rain.ogg", None),                     # a built-in's file
        ("!!!.mp3", None),                      # no name left to say
        ("", None),
    ],
)
def test_upload_name(raw, expected):
    assert sounds.upload_name(raw) == expected


def test_remove_own_never_removes_a_builtin(tmp_path):
    folder = _seed_builtins(tmp_path, None, "rain")
    (folder / "my fan.mp3").write_bytes(b"mp3")
    assert sounds.remove_own(folder, "rain") is False
    assert (folder / "rain.ogg").exists()
    assert sounds.remove_own(folder, "my fan") is True
    assert not (folder / "my fan.mp3").exists()
    assert sounds.remove_own(folder, "my fan") is False


# ─── moving out of the music library (1.5.0) ─────────────────────────────

def test_the_old_music_folder_is_emptied_once(tmp_path):
    old = tmp_path / "music" / "Ambient sounds"
    (old / "Stories").mkdir(parents=True)
    for name in ("rain.ogg", "white-noise.ogg", sounds.SIDECAR_NAME):
        (old / name).write_bytes(b"old render")
    (old / "Rain On Tent.mp3").write_bytes(b"theirs")
    (old / "Stories" / "story-3-001.ogg").write_bytes(b"passage")
    (old / "cover.jpg").write_bytes(b"not audio")
    new = _folder(tmp_path)

    moved = sounds.move_out_of_music(old, new)
    assert moved == {"removed": 3, "moved": 2, "left": 1}
    assert not (old / "rain.ogg").exists() and not (new / "rain.ogg").exists()
    assert (new / "Rain On Tent.mp3").read_bytes() == b"theirs"
    assert (new / "Stories" / "story-3-001.ogg").read_bytes() == b"passage"
    assert (old / "cover.jpg").exists() and not (old / "Stories").exists()
    # Done: the sidecar went last, so the next start leaves the folder be.
    assert not (old / sounds.SIDECAR_NAME).exists()
    assert sounds.move_out_of_music(old, new) == {"removed": 0, "moved": 0, "left": 0}
    assert (old / "cover.jpg").exists()


def test_moving_out_never_overwrites_and_tidies_an_empty_folder(tmp_path):
    old = tmp_path / "music" / "Ambient sounds"
    old.mkdir(parents=True)
    new = _folder(tmp_path)
    new.mkdir(parents=True)
    (old / sounds.SIDECAR_NAME).write_text("{}")
    (old / "box fan.mp3").write_bytes(b"old")
    (new / "box fan.mp3").write_bytes(b"new")
    assert sounds.move_out_of_music(old, new)["left"] == 1
    assert (new / "box fan.mp3").read_bytes() == b"new"
    assert (old / "box fan.mp3").read_bytes() == b"old"

    emptied = tmp_path / "music2" / "Ambient sounds"
    emptied.mkdir(parents=True)
    (emptied / sounds.SIDECAR_NAME).write_text("{}")
    (emptied / "white-noise.ogg").write_bytes(b"old render")
    sounds.move_out_of_music(emptied, new)
    assert not emptied.exists()                   # empty: gone
    assert sounds.move_out_of_music(tmp_path / "nowhere", new) == {"removed": 0, "moved": 0, "left": 0}


# The folder of that name is only Sleep's when Sleep's sidecar is in it, it
# is a real folder directly inside the music library, and the setting is a
# single folder name. Anything else is the household's music: never moved.

def _musics_own(tmp_path):
    music = tmp_path / "music"
    old = music / "Ambient sounds"
    old.mkdir(parents=True)
    (old / "rain.ogg").write_bytes(b"their own rain")      # a built-in's name
    (old / "Whale Song.mp3").write_bytes(b"theirs")
    return music, old


def test_a_music_folder_with_the_same_name_is_left_alone(tmp_path):
    music, old = _musics_own(tmp_path)
    new = _folder(tmp_path)
    out = sounds.move_out_of_music(old, new, str(music))
    assert out == {"removed": 0, "moved": 0, "left": 0}
    assert (old / "rain.ogg").read_bytes() == b"their own rain"
    assert (old / "Whale Song.mp3").exists() and not new.exists()


def test_a_folder_outside_the_music_library_is_left_alone(tmp_path):
    music = tmp_path / "music"
    music.mkdir()
    elsewhere = tmp_path / "elsewhere" / "Ambient sounds"
    elsewhere.mkdir(parents=True)
    (elsewhere / sounds.SIDECAR_NAME).write_text("{}")
    (elsewhere / "Whale Song.mp3").write_bytes(b"theirs")
    out = sounds.move_out_of_music(elsewhere, _folder(tmp_path), str(music))
    assert out == {"removed": 0, "moved": 0, "left": 0}
    assert (elsewhere / "Whale Song.mp3").exists()


def test_a_linked_folder_is_left_alone(tmp_path):
    music = tmp_path / "music"
    music.mkdir()
    target = tmp_path / "theirs"
    target.mkdir()
    (target / sounds.SIDECAR_NAME).write_text("{}")
    (target / "Whale Song.mp3").write_bytes(b"theirs")
    link = music / "Ambient sounds"
    _link_folder(link, target)
    out = sounds.move_out_of_music(link, _folder(tmp_path), str(music))
    assert out == {"removed": 0, "moved": 0, "left": 0}
    assert (target / "Whale Song.mp3").exists()


@pytest.mark.parametrize("setting", ["", "   ", ".", "..", "../Music", "a/b", "a\\b",
                                     "/etc", "C:/Users", "C:stuff"])
def test_a_setting_that_isnt_one_folder_name_moves_nothing(tmp_path, setting):
    assert sounds.sounds_dir(str(tmp_path), setting) is None
    assert sounds.move_out_of_music(None, _folder(tmp_path)) == {
        "removed": 0, "moved": 0, "left": 0}


def test_the_default_setting_is_the_old_folder(tmp_path):
    assert sounds.sounds_dir(str(tmp_path), "Ambient sounds") == tmp_path / "Ambient sounds"


# ─── generation drift ────────────────────────────────────────────────────

@pytest.fixture
def fake_ffmpeg(monkeypatch):
    """Stands in for ffmpeg AND the numpy natural renderer: records
    invocations and creates the output file, like the real ones would
    (rendering an hour of audio has no place in the unit tier)."""
    calls: list[tuple[str, ...]] = []

    async def _run(*args, timeout=600.0):
        calls.append(args)
        Path(args[-1]).write_bytes(b"ogg")

    def _render_wav(key, out_path, *, duration_sec, stereo=False):
        calls.append(("render_wav", key, str(duration_sec)))
        Path(out_path).write_bytes(b"wav")

    monkeypatch.setattr(sounds, "_run_ffmpeg", _run)
    monkeypatch.setattr(sounds.synth, "render_wav", _render_wav)
    return calls


async def test_generate_fresh_renders_all(tmp_path, fake_ffmpeg):
    cfg = make_settings()
    generated = await sounds.generate_builtins(cfg, _folder(tmp_path))
    assert len(generated) == 11          # 3 ffmpeg recipes + 8 natural
    folder = _folder(tmp_path, cfg)
    assert (folder / "brown-noise.ogg").exists()
    assert (folder / "rain.ogg").exists()
    assert not (folder / "rain.wav.tmp").exists()   # temp WAV cleaned up
    sidecar = json.loads((folder / sounds.SIDECAR_NAME).read_text())
    assert sidecar["file_length_min"] == cfg.file_length_min
    assert sidecar["natural_version"] == sounds.synth.NATURAL_VERSION
    # Mono by default; duration is minutes*60.
    assert any("-ac" in c and "1" in c for c in fake_ffmpeg)
    assert any(str(cfg.file_length_min * 60) in c for c in fake_ffmpeg)
    assert ("render_wav", "rain", str(float(cfg.file_length_min * 60))) in fake_ffmpeg


async def test_generate_skips_when_fresh(tmp_path, fake_ffmpeg):
    cfg = make_settings()
    await sounds.generate_builtins(cfg, _folder(tmp_path))
    fake_ffmpeg.clear()
    generated = await sounds.generate_builtins(cfg, _folder(tmp_path))
    assert generated == []
    assert fake_ffmpeg == []


async def test_generate_regenerates_on_param_drift(tmp_path, fake_ffmpeg):
    cfg = make_settings()
    await sounds.generate_builtins(cfg, _folder(tmp_path))
    fake_ffmpeg.clear()

    longer = make_settings(file_length_min=120)
    generated = await sounds.generate_builtins(longer, _folder(tmp_path))
    assert len(generated) == 11
    assert any("7200" in c for c in fake_ffmpeg)


async def test_generate_leaves_user_files_alone(tmp_path, fake_ffmpeg):
    cfg = make_settings()
    folder = _folder(tmp_path, cfg)
    folder.mkdir(parents=True)
    (folder / "my rain.mp3").write_bytes(b"precious")
    await sounds.generate_builtins(cfg, _folder(tmp_path))
    assert (folder / "my rain.mp3").read_bytes() == b"precious"


def _link_folder(link, target):
    """A folder link: a symlink, or on Windows without the right to make
    one, a junction. Skips the test when neither can be made."""
    try:
        link.symlink_to(target, target_is_directory=True)
        return
    except (OSError, NotImplementedError):
        pass
    try:
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    except (ImportError, OSError, AttributeError):
        pytest.skip("this system can't make a folder link")


def test_a_linked_stories_folder_is_left_alone(tmp_path):
    music = tmp_path / "music"
    old = music / "Ambient sounds"
    old.mkdir(parents=True)
    (old / sounds.SIDECAR_NAME).write_text("{}")
    theirs = tmp_path / "theirs"
    theirs.mkdir()
    (theirs / "Wedding.mp3").write_bytes(b"theirs")
    (theirs / "draft.tmp").write_bytes(b"theirs too")
    _link_folder(old / "Stories", theirs)
    new = _folder(tmp_path)
    sounds.move_out_of_music(old, new, str(music))
    assert (theirs / "Wedding.mp3").read_bytes() == b"theirs"
    assert (theirs / "draft.tmp").exists()
    assert not (new / "Stories" / "Wedding.mp3").exists()


def test_the_move_runs_once_for_the_plugin(tmp_path):
    """Done is recorded in the plugin's own data folder: a marker file put
    back in the music library later can't start the move again."""
    music = tmp_path / "music"
    old = music / "Ambient sounds"
    old.mkdir(parents=True)
    (old / sounds.SIDECAR_NAME).write_text("{}")
    (old / "box fan.mp3").write_bytes(b"theirs")
    new = _folder(tmp_path)
    done = tmp_path / "data" / sounds.MOVE_DONE_NAME
    first = sounds.move_out_once(old, new, str(music), done)
    assert first["moved"] == 1 and done.exists()

    old.mkdir(exist_ok=True)
    (old / sounds.SIDECAR_NAME).write_text("{}")      # planted again
    (old / "rain.ogg").write_bytes(b"their own rain")
    (old / "Whale Song.mp3").write_bytes(b"theirs")
    assert sounds.move_out_once(old, new, str(music), done) is None
    assert (old / "rain.ogg").read_bytes() == b"their own rain"
    assert (old / "Whale Song.mp3").exists()


def test_the_move_never_runs_after_this_version_has_rendered(tmp_path):
    """An install that already moved (its own folder has a render) never
    runs the move again, even with a marker in the music library."""
    music = tmp_path / "music"
    old = music / "Ambient sounds"
    old.mkdir(parents=True)
    (old / sounds.SIDECAR_NAME).write_text("{}")
    (old / "Whale Song.mp3").write_bytes(b"theirs")
    new = _folder(tmp_path)
    new.mkdir(parents=True)
    (new / sounds.SIDECAR_NAME).write_text("{}")
    done = tmp_path / "data" / sounds.MOVE_DONE_NAME
    assert sounds.move_out_once(old, new, str(music), done) is None
    assert (old / "Whale Song.mp3").exists() and done.exists()
