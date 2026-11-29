"""Тесты лимитов и нормализации запроса Suno."""

from backend.models import ProductionPlan
from backend.services.suno_input import build_suno_custom_payload
from backend.utils.suno_payload import (
    SUNO_DURATION_DEFAULT,
    SUNO_DURATION_LONG,
    SUNO_DURATION_MAX,
    SUNO_STYLE_MAX_LEN,
    clamp_suno_duration,
    compact_suno_style,
    duration_from_lyrics,
    sanitize_negative_tags,
    sanitize_suno_title,
)


def test_clamp_duration_caps_eight_minutes():
    assert clamp_suno_duration(480) == SUNO_DURATION_MAX
    assert clamp_suno_duration(0) == 240
    assert clamp_suno_duration(120) == 120


def _sung_body(char_count: int) -> str:
    line = "Строка куплета про наши дни"
    lines = ["[Verse 1]"]
    filled = 0
    while filled < char_count:
        lines.append(line)
        filled += len(line)
    lines.append("[Chorus]")
    lines.append("Это припев")
    return "\n".join(lines)


def test_duration_from_lyrics_normal_stays_four_minutes():
    lyrics = _sung_body(1800)
    assert duration_from_lyrics(lyrics) == SUNO_DURATION_DEFAULT


def test_duration_from_lyrics_long_goes_five_then_six():
    assert duration_from_lyrics(_sung_body(2300)) == SUNO_DURATION_LONG
    assert duration_from_lyrics(_sung_body(3200)) == SUNO_DURATION_MAX


def test_duration_from_lyrics_ignores_section_tags():
    tags = "\n".join(["[Verse 1 - soft intimate vocal]"] * 80)
    body = _sung_body(1000)
    assert duration_from_lyrics(tags + "\n" + body) == SUNO_DURATION_DEFAULT


def test_duration_from_lyrics_user_minutes_win():
    long_lyrics = _sung_body(4000)
    assert duration_from_lyrics(long_lyrics, requested_sec=180) == 180
    assert duration_from_lyrics(long_lyrics, requested_sec=480) == SUNO_DURATION_MAX


def test_duration_from_lyrics_kids_and_instrumental_stay_four():
    long_lyrics = _sung_body(4000)
    assert (
        duration_from_lyrics(long_lyrics, idea="колыбельная для малыша")
        == SUNO_DURATION_DEFAULT
    )
    assert (
        duration_from_lyrics(long_lyrics, instrumental=True)
        == SUNO_DURATION_DEFAULT
    )


def test_suno_does_not_sing_a_previous_variant_note():
    lyrics = "\n".join(
        [
            "[Chorus]",
            "Маму\u0301ля, ма\u0301ма, не верну\u0301ть тех лет",
            "",
            "[Переход]",
            "Я ду\u0301мал, ста\u0301ну взро\u0301слым",
            "",
            "[Chorus]",
            "Маму\u0301ля, ма\u0301ма, не верну\u0301ть тех лет",
            "Ваш прежний вариант: Шансон лирический реп голос хрипловатый",
        ]
    )
    style = (
        "Russian hip-hop, rap vocals, 808 drums, boom bap flow, urban beat, "
        "sung in Russian, native Russian vocals, clear Russian pronunciation, "
        "Ваш прежний вариант: Шансон лирический реп голос хрипловатый"
    )
    payload = build_suno_custom_payload(
        lyrics=lyrics,
        style=style,
        title="Маму\u0301ля, ма\u0301ма, не верну\u0301ть тех лет",
        plan=ProductionPlan(),
    )
    prompt = payload["prompt"]
    assert "прежний вариант" not in prompt.lower()
    assert "\u0301" not in prompt
    assert "[Переход]" not in prompt
    assert "[Bridge]" in prompt
    assert "[Chorus]" in prompt
    assert "Мамуля, мама, не вернуть тех лет" in prompt
    assert "Я думал, стану взрослым" in prompt
    assert "прежний вариант" not in payload["style"].lower()
    assert "шансон лирический" in payload["style"].lower()
    assert "russian hip-hop" in payload["style"].lower()
    assert payload["title"] == "Мамуля, мама, не вернуть тех лет"
    assert payload["styleWeight"] == ProductionPlan().style_weight
    assert payload["audioWeight"] == ProductionPlan().audio_weight


def test_note_in_brackets_or_on_the_same_line_is_not_sung():
    payload = build_suno_custom_payload(
        lyrics="\n".join(
            [
                "[Chorus]",
                "Ты мой прежний вариант",
                "Я дома. Ваш прежний вариант: шансон лирический",
                "[Ваш прежний вариант: голос хрипловатый]",
                "Жанр: шансон",
                "Настроение — это ты",
            ]
        ),
        style="hip-hop. Ваш прежний вариант: шансон лирический, warm vocal",
        title="Ваш прежний вариант: шансон",
        plan=ProductionPlan(),
    )
    prompt = payload["prompt"]
    assert "Ты мой прежний вариант" in prompt
    assert "Я дома." in prompt
    assert "Настроение — это ты" in prompt
    assert "прежний вариант:" not in prompt.lower()
    assert "жанр:" not in prompt.lower()
    assert "прежний вариант" not in payload["style"].lower()
    assert "шансон лирический" in payload["style"].lower()
    assert payload["title"] != "Ваш прежний вариант: шансон"


def test_real_verse_that_starts_with_transition_stays():
    payload = build_suno_custom_payload(
        lyrics="[Verse 2 - gritty]\nПереход через двор к маме был долгим",
        style="ballad, sung in Russian",
        title="Двор",
        plan=ProductionPlan(),
    )
    assert "[Verse 2 - gritty]" in payload["prompt"]
    assert "Переход через двор к маме был долгим" in payload["prompt"]
    assert "[Bridge]" not in payload["prompt"]


def test_own_voice_stays_out_of_the_shared_payload():
    plan = ProductionPlan(own_voice_id="secret-voice", vocal="female", vocal_gender="f")
    payload = build_suno_custom_payload(
        lyrics="строка песни",
        style="pop",
        title="Песня",
        plan=plan,
    )
    assert "personaId" not in payload
    assert payload.get("vocalGender") == "f"


def test_instrumental_payload_has_no_lyrics():
    plan = ProductionPlan(instrumental=True, duration_sec=360)
    payload = build_suno_custom_payload(
        lyrics="should not go",
        style="lo-fi house",
        title="Night drive",
        plan=plan,
    )
    assert payload["instrumental"] is True
    assert payload["prompt"] == ""


def test_compact_style_dedupes_and_limits():
    raw = (
        "rap, rock, rap, stadium, live, drums, "
        "sung in Russian, native Russian vocals, "
        "distorted guitar, orchestral strings, crowd, "
        "male and female duet, hip-hop, modern hip-hop, "
        "uplifting mood, 120 BPM, high energy, bass-heavy"
    )
    out = compact_suno_style(raw)
    assert len(out) <= SUNO_STYLE_MAX_LEN
    assert "rap" in out.lower()
    assert out.lower().count("rap") == 1


def test_sanitize_title_rejects_stage_direction():
    title = sanitize_suno_title(
        "[Crowd noise, stadium ambience]",
        idea="Гимн про Тюмень, stadium rap-rock",
    )
    assert title == "Тюмень"
    assert "[" not in title


def test_sanitize_negative_tags_keeps_rock_stadium():
    style = "Russian rap-rock stadium anthem, distorted guitar, crowd singalong"
    neg = sanitize_negative_tags(
        "unwanted noise, distortion, clipping, screaming, poor mix",
        style,
        "Rock",
    )
    assert "distortion" not in neg.lower()
    assert "screaming" not in neg.lower()
    assert "poor mix" in neg.lower()