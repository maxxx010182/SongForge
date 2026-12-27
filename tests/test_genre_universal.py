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


def test_normalize_idea_placeholders_cleans_unfilled_and_keeps_song_tags():
    from backend.utils.text import normalize_idea_placeholders

    tmpl = (
        "Нежная тёплая колыбельная для ребёнка ([пол]) по имени [Имя]: "
        "тихая акустическая гитара и мягкое фортепиано, спокойный баюкающий голос, "
        "звёздное небо и любимая игрушка [плюшевый мишка или укажите свою] перед сном. "
        "[Можете добавить ещё интересные факты о ребёнке]"
    )
    cleaned_empty = normalize_idea_placeholders(tmpl)
    assert "[" not in cleaned_empty
    assert "]" not in cleaned_empty
    assert "укажите" not in cleaned_empty
    assert "Можете добавить" not in cleaned_empty
    assert "плюшевый мишка перед сном." in cleaned_empty
    assert "для ребёнка:" in cleaned_empty

    filled = (
        "Нежная тёплая колыбельная для ребёнка ([девочка]) по имени [Ариша]: "
        "любимая игрушка [зайчик] перед сном. [Любит звёзды и котят]"
    )
    cleaned_filled = normalize_idea_placeholders(filled)
    assert cleaned_filled == (
        "Нежная тёплая колыбельная для ребёнка (девочка) по имени Ариша: "
        "любимая игрушка зайчик перед сном. Любит звёзды и котят"
    )

    own_song = "[Intro]\nТихо ночь пришла\n[Verse 1 - soft vocal]\nСпи, малыш"
    assert normalize_idea_placeholders(own_song) == own_song


def test_lullaby_pipeline_not_hijacked_by_guitar_or_sticky_pop():
    from backend.services.ai_music_analyst import AiMusicAnalyst
    from backend.services.ai_prompt_composer import AiPromptComposer
    from backend.services.idea_parser import merge_parsed_with_request, parse_idea
    from backend.services.lyrics_craft_prompt import lyrics_screenplay_user_hint

    idea = (
        "Нежная тёплая колыбельная для ребёнка по имени Соня: "
        "тихая акустическая гитара и мягкое фортепиано, звёздное небо"
    )
    assert infer_genre_from_idea(idea) == ("Lullaby", "Gentle Lullaby")
    parsed = parse_idea(idea)
    eff_genre, _, _, _, _, _, _ = merge_parsed_with_request(parsed, genre="Поп")
    assert eff_genre == "Колыбельная"

    fallback_plan = AiMusicAnalyst._fallback(idea)
    assert fallback_plan.genre == "Lullaby"
    assert fallback_plan.energy == "low"
    assert fallback_plan.bpm <= 72

    composer = AiPromptComposer.__new__(AiPromptComposer)
    neg = composer._build_negative_tags("Lullaby")
    assert "heavy drums" in neg
    assert "upbeat pop" in neg

    style = enforce_style(
        "Modern Pop, electric guitars, 120 BPM",
        ProductionPlan(genre="Lullaby", subgenre="Gentle Lullaby", mood="calm", bpm=68, energy="low"),
    ).lower()
    assert "lullaby" in style
    assert "modern pop" not in style
    assert "electric guitars" not in style

    hint = lyrics_screenplay_user_hint(
        genre="Lullaby",
        subgenre="Gentle Lullaby",
        mood="calm",
        energy="low",
        idea=idea,
        backing_vocal=False,
    )
    assert "КОЛЫБЕЛЬНОЙ" in hint
