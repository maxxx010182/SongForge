"""Универсальное следование жанру из идеи (не только рэп)."""

from backend.models import ProductionPlan
from backend.services.genre_resolver import infer_genre_from_idea
from backend.services.idea_parser import merge_parsed_with_request, parse_idea
from backend.services.style_enforcer import enforce_style


def test_infer_jazz_rock_metal_not_only_rap():
    assert infer_genre_from_idea("песня в стиле джаз")[0] == "Jazz"
    assert infer_genre_from_idea("мощный рок про дорогу")[0] == "Rock"
    assert infer_genre_from_idea("тяжёлый металл")[0] == "Metal"
    assert infer_genre_from_idea("жанр реп про город")[0] == "Hip-Hop"
    assert infer_genre_from_idea("электронная танцевальная")[0] == "Electronic"


def test_default_ui_pop_does_not_override_idea_jazz():
    parsed = parse_idea("Сделай джазовую композицию про дождь в городе")
    genre, *_ = merge_parsed_with_request(
        parsed,
        genre="Поп",
        mood="uplifting",
        artist_ref="",
    )
    assert genre in ("Jazz", "Джаз") or "jazz" in genre.lower() or genre == "Jazz"


def test_default_ui_pop_does_not_override_idea_rock():
    parsed = parse_idea("Рок-баллада про ночной поезд")
    genre, *_ = merge_parsed_with_request(
        parsed,
        genre="Поп",
        mood="",
        artist_ref="",
    )
    g = genre.lower()
    assert "rock" in g or "рок" in g or genre == "Rock"


def test_explicit_ui_chip_beats_idea_keyword():
    """Явный чип «Джаз» важнее слова «реп» в тексте (не дефолт-поп)."""
    parsed = parse_idea("немного репа в куплете, но в целом спокойно")
    genre, *_ = merge_parsed_with_request(
        parsed,
        genre="Джаз",
        mood="",
        artist_ref="",
    )
    assert genre == "Джаз"


def test_enforce_style_jazz_strips_pop_head():
    plan = ProductionPlan(
        genre="Jazz",
        subgenre="Contemporary Jazz",
        mood="calm",
        bpm=90,
        energy="low",
        instruments=["piano", "upright bass", "drums"],
        atmosphere="smoky club",
        production_style="warm live room",
        vocal="male",
        vocal_description="smooth male vocals",
    )
    out = enforce_style(
        "Modern Pop, uplifting, synth, powerful melodic vocals, radio-ready polished mix",
        plan,
    ).lower()
    assert "jazz" in out or "contemporary jazz" in out
    # не должен остаться «modern pop» как ведущий чужой жанр
    assert not out.startswith("modern pop")


def test_enforce_style_rock_not_forced_rap_delivery():
    plan = ProductionPlan(
        genre="Rock",
        subgenre="Alternative Rock",
        mood="uplifting",
        bpm=120,
        energy="high",
        instruments=["electric guitar", "drums", "bass"],
        atmosphere="live",
        production_style="raw rock mix",
        vocal="male",
        vocal_description="gritty male vocals",
    )
    out = enforce_style("Modern Pop, soft synth", plan).lower()
    assert "rock" in out
    assert "rap delivery" not in out


def test_enforce_style_prioritizes_vocal_and_russian_before_long_reference():
    from backend.services.reference_translator import ReferenceTranslation
    from backend.utils.suno_payload import SUNO_STYLE_MAX_LEN

    assert SUNO_STYLE_MAX_LEN == 700
    long_ref = ReferenceTranslation(
        source="Ненси",
        genre="Russian Pop",
        subgenre="Romantic Chanson",
        style_tags=(
            "Russian pop, romantic chanson, late 1990s and early 2000s sound, "
            "melodic electric guitar, acoustic guitar strumming, warm synthesizer pads, "
            "melodic keyboard hooks, nostalgic atmosphere, catchy chorus, "
            "warm analog-style production, mid-tempo groove, heartfelt storytelling"
        ),
    )
    plan = ProductionPlan(
        genre="Ballad",
        subgenre="Russian Pop Chanson",
        mood="Romantic",
        bpm=100,
        energy="medium",
        instruments=["Melodic Electric Guitar", "Expressive Piano", "Strings"],
        atmosphere="Nostalgic late 1990s romantic atmosphere",
        production_style="Warm analog-style production",
        vocal="duet",
        vocal_description="Male and female duet",
    )
    out = enforce_style(
        "Russian pop ballad, intimate vocals",
        plan,
        reference=long_ref,
        backing_vocal=True,
    )
    low = out.lower()
    assert len(out) <= 700
    assert "sung in russian" in low
    assert "male and female duet vocals" in low
    assert "layered backing vocals" in low
    assert "100 bpm" in low
    assert low.index("male and female duet vocals") < low.index("late 1990s")


def test_enforce_style_deduplicates_instruments_and_skips_long_prose_tail():
    plan = ProductionPlan(
        genre="Pop",
        subgenre="Modern Pop",
        mood="romantic",
        bpm=104,
        energy="medium",
        instruments=["Piano", "Acoustic Guitar", "Deep Bass", "Pop Drums", "String Ensemble"],
        atmosphere="Intimate warm dreamy celebration of love with personal memories",
        production_style="Polished contemporary romantic pop production with warm analog textures",
        vocal="female",
    )
    out = enforce_style(
        "Pop, romantic, 104 BPM, delicate piano, acoustic guitar, deep smooth bass, gentle pop drums, subtle string ensemble, warm analog textures, spacious reverb",
        plan,
    )
    low = out.lower()
    # Инструменты и длинное предложение production_style не должны дублироваться в хвосте
    assert low.count("piano") == 1
    assert low.count("acoustic guitar") == 1
    assert "with warm analog textures" not in low
    assert "celebration of love" not in low
    assert len(out) <= 450
