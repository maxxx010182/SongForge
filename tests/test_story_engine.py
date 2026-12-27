"""Тесты ядра конструктора детских сказок по фото (Phase 1)."""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image, ImageDraw

from backend.database.db import get_connection, init_db
from backend.services import story_image_engine
from backend.services.story_catalog import (
    PDF_FORMATS,
    STORY_AGES,
    STORY_PRICES,
    STORY_STYLES,
    STORY_THEMES,
    get_age,
    get_pdf_format,
    get_plot,
    get_style,
    get_theme,
)
from backend.services.story_image_engine import (
    StoryImageEngine,
    StoryImageError,
    cleanup_temp_refs,
    resolve_temp_ref,
)
from backend.services.story_pdf_builder import (
    build_book_pdf,
    render_format_guide_image,
    stamp_cover_title,
)
from backend.services.story_writer import (
    StoryWriter,
    build_cover_prompt,
    build_page_illustration_prompt,
)


def _make_sample_png(width: int = 512, height: int = 512, color: tuple[int, int, int] = (70, 120, 190)) -> bytes:
    """Создаёт нетривиальный PNG >= 2 КБ для реалистичного теста Pillow и PDF."""
    img = Image.new("RGB", (width, height), color)
    draw = ImageDraw.Draw(img)
    for idx in range(0, width, 16):
        c = ((color[0] + idx) % 255, (color[1] + idx * 2) % 255, (color[2] + idx * 3) % 255)
        draw.rectangle([idx, idx // 2, idx + 12, height - idx // 3], fill=c)
    buf = BytesIO()
    img.save(buf, format="PNG")
    raw = buf.getvalue()
    assert len(raw) >= 1500
    return raw


def test_catalog_structure() -> None:
    assert len(STORY_AGES) == 6
    assert len(STORY_STYLES) == 10
    assert len(STORY_THEMES) == 15
    assert all(len(t.plots) == 4 for t in STORY_THEMES if t.id != "custom")
    assert len(get_theme("custom").plots) == 1
    assert len(PDF_FORMATS) == 3
    assert STORY_PRICES == {"story_399": 399, "story_299": 299, "story_249": 249}

    assert get_age("4_6").label == "4–6 лет"
    assert get_style("watercolor").id == "watercolor"
    assert get_theme("new_year").id == "new_year"
    assert get_plot("new_year", "surprise").id in {p.id for p in get_theme("new_year").plots}
    assert get_pdf_format("square_21").layout == "square"


def test_story_writer_llm_and_fallback() -> None:
    llm_ok = MagicMock()
    payload = {
        "title": "Миша и Волшебный Фонарик",
        "moral": "Доброе сердце освещает любую дорогу.",
        "hero_visual": "boy in red knitted sweater with blue scarf, joyful smile",
        "cover_scene_prompt": "boy holding glowing golden lantern in snowy forest",
        "pages": [
            {
                "scene_title": f"Глава {i}",
                "text": f"Миша шагает по волшебной тропинке, сцена {i}.",
                "illustration_prompt": f"Misha discovering wonder {i} in snowy enchanted pine forest",
            }
            for i in range(1, 11)
        ],
    }
    llm_ok.complete.return_value = f"```json\n{json.dumps(payload, ensure_ascii=False)}\n```"
    plan = StoryWriter(llm=llm_ok).draft_story(
        hero_name="Миша",
        age_id="4_6",
        theme_id="new_year",
        plot_id="lost_sack",
        style_id="pixar_3d",
        facts="любит мандарины и собаку Рекса",
    )
    assert plan.title == "Миша и Волшебный Фонарик"
    assert len(plan.pages) == 10
    assert "Глава 10" == plan.pages[9]["scene_title"]

    # Fallback при сбое LLM
    llm_fail = MagicMock()
    llm_fail.complete.side_effect = RuntimeError("timeout")
    fb = StoryWriter(llm=llm_fail).draft_story(
        hero_name="Алиса",
        age_id="1_3",
        theme_id="animals",
        plot_id="surprise",
        style_id="watercolor",
    )
    assert len(fb.pages) == 10
    assert "Алиса" in fb.title
    assert "Алиса" in fb.pages[0]["text"]

    # Небезопасный промпт отклоняется check_art_safety
    with pytest.raises(ValueError):
        StoryWriter(llm=llm_ok).draft_story(
            hero_name="Вася",
            age_id="7_9",
            theme_id="space",
            plot_id="star_whale",
            style_id="classic_ru",
            facts="blood gore knife",
        )

    cover_prompt = build_cover_prompt(
        hero_name="Миша",
        age_label="4–6 лет",
        style_id="pixar_3d",
        theme_id="new_year",
        plot_title="Пропавший мешок",
        facts="любит бегать",
    )
    page_prompt = build_page_illustration_prompt(
        scene_prompt="boy opens glowing gift box",
        hero_visual=plan.hero_visual,
        style_id="pixar_3d",
        age_label="4–6 лет",
        page_num=3,
    )
    assert "NO text" in cover_prompt
    assert "NO text" in page_prompt

    # Второй проход Редактор-сказочник (polish_story)
    polish_payload = {
        "moral": "Даже крошечный фонарик согревает сердце друга в метель.",
        "pages": [
            {"scene_title": f"Глава {i}*", "text": f"Отточенный сказочный текст главы {i} для {plan.title}."}
            for i in range(1, 11)
        ],
    }
    llm_ok.complete.return_value = json.dumps(polish_payload, ensure_ascii=False)
    polished = StoryWriter(llm=llm_ok).polish_story(
        plan,
        hero_name="Миша",
        age_id="4_6",
        facts="любит мандарины",
    )
    assert len(polished.pages) == 10
    assert polished.moral == polish_payload["moral"]
    assert polished.pages[0]["scene_title"] == "Глава 1*"
    assert polished.pages[0]["illustration_prompt"] == plan.pages[0]["illustration_prompt"]


def test_story_image_engine_three_tier_fallback_and_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    init_db()
    monkeypatch.setattr(story_image_engine, "SITE_URL", "https://sozdaipesnu.ru")

    photo_path = tmp_path / "hero.png"
    sample_png = _make_sample_png()
    photo_path.write_bytes(sample_png)

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = sample_png

    # 1) Уровень 1 (SOUZ gpt-image-2.5) успешен и удаляет reference file_id
    souz = MagicMock()
    souz.configured.return_value = True
    souz.upload_reference.return_value = "fid_123"
    souz.create_image_job.return_value = {"job_id": "job_1", "status": "completed", "url": "https://cdn.example/out1.png"}

    kie = MagicMock()
    kie.configured.return_value = True

    engine = StoryImageEngine(souz=souz, kie=kie)
    with patch("backend.services.story_image_engine.requests.get", return_value=mock_resp):
        img, provider = engine.generate_image(prompt="test prompt", reference_paths=[photo_path])
    assert provider == "souz:gpt-image-2.5"
    assert len(img) == len(sample_png)
    assert souz.create_image_job.call_args.kwargs["model"] == "gpt-image-2.5"
    souz.delete_file.assert_called_once_with("fid_123")
    kie.create_task.assert_not_called()

    # 2) gpt-image-2.5 упал -> переключение на nano-banana-2 внутри СОЮЗ
    souz.reset_mock()
    souz.upload_reference.return_value = "fid_456"
    souz.create_image_job.side_effect = [
        RuntimeError("gpt-image busy"),
        {"job_id": "job_2", "status": "completed", "url": "https://cdn.example/out2.png"},
    ]
    with patch("backend.services.story_image_engine.requests.get", return_value=mock_resp):
        img, provider = engine.generate_image(prompt="test prompt", reference_paths=[photo_path])
    assert provider == "souz:nano-banana-2"
    assert souz.delete_file.call_count == 2

    # 3) Оба СОЮЗ упали -> резерв Kie nano-banana-2-1 + временный URL + автоудаление story_temp_refs
    souz.reset_mock()
    souz.upload_reference.return_value = "fid_789"
    souz.create_image_job.side_effect = RuntimeError("SOUZ down")
    seen_ref_tokens: list[str] = []

    def _fake_kie_create(prompt: str, **kwargs):
        urls = kwargs.get("image_input") or []
        assert len(urls) == 1
        assert urls[0].startswith("https://sozdaipesnu.ru/api/story-ref/")
        tok = urls[0].rsplit("/", 1)[-1]
        seen_ref_tokens.append(tok)
        assert resolve_temp_ref(tok) == photo_path.resolve()
        return "kie_task_1"

    kie.create_task.side_effect = _fake_kie_create
    kie.read_task.return_value = {"state": "success", "url": "https://cdn.kie.example/res.png"}

    with patch("backend.services.story_image_engine.requests.get", return_value=mock_resp):
        img, provider = engine.generate_image(prompt="test prompt", reference_paths=[photo_path])
    assert provider == "kie:nano-banana-2-1"
    assert seen_ref_tokens and resolve_temp_ref(seen_ref_tokens[0]) is None
    with get_connection() as conn:
        cnt = conn.execute(
            "SELECT COUNT(*) FROM story_temp_refs WHERE token = ?",
            (seen_ref_tokens[0],),
        ).fetchone()[0]
        assert cnt == 0

    # 4) Все 3 провайдера не сработали -> StoryImageError
    kie.read_task.return_value = {"state": "fail"}
    with pytest.raises(StoryImageError):
        engine.generate_image(prompt="test prompt", reference_paths=[photo_path])
    cleanup_temp_refs()


def test_pdf_builder_all_three_formats_and_stamp(tmp_path: Path) -> None:
    raw_cover = _make_sample_png(1024, 1024, (45, 95, 165))
    stamped = stamp_cover_title(raw_cover, "Ариша и Волшебный Фонарик")
    with Image.open(BytesIO(stamped)) as im:
        assert im.size == (1024, 1024)

    guide = render_format_guide_image()
    with Image.open(BytesIO(guide)) as gim:
        assert gim.size == (1280, 620)

    cover_path = tmp_path / "cover.jpg"
    cover_path.write_bytes(stamped)

    pages: list[dict] = []
    for idx in range(1, 11):
        p = tmp_path / f"scene_{idx}.png"
        p.write_bytes(_make_sample_png(1024, 1024, (30 + idx * 15, 80 + idx * 10, 140)))
        pages.append(
            {
                "scene_title": f"Глава {idx}. Встреча у звёздной тропы",
                "text": (
                    f"Ариша шла по мягкому снегу и видела, как фонарики зажигаются на ветвях сосны. "
                    f"На шаге номер {idx} добрые лесные друзья помогли отыскать заветный ключ."
                ),
                "image_path": str(p),
            }
        )

    for fmt in PDF_FORMATS:
        out = tmp_path / f"book_{fmt.id}.pdf"
        res = build_book_pdf(
            output_path=out,
            format_id=fmt.id,
            title="Ариша и Волшебный Фонарик",
            hero_name="Ариша",
            moral="Доброе сердце освещает любой путь.",
            cover_path=cover_path,
            pages=pages,
            qr_url="https://sozdaipesnu.ru/?utm_source=story_pdf&story_id=test1",
        )
        assert res.is_file()
        data = res.read_bytes()
        assert data.startswith(b"%PDF-")
        # Считаем PDF-страницы: каждая страница в Pillow PDF имеет отдельный объект /Type /Page\b
        page_markers = data.count(b"/Type /Page\n") + data.count(b"/Type /Page\r") + data.count(b"/Type /Page ")
        # Учитываем возможный сжатый вид — также проверяем pypdf/fitz не требуется, считаем /Count 12
        assert (b"/Count 12" in data) or (page_markers >= 12), f"{fmt.id}: page count check failed"
        size_mb = len(data) / (1024 * 1024)
        print(f"[{fmt.id}] PDF size: {size_mb:.2f} MB")
        assert size_mb < 35.0, f"{fmt.id} PDF unexpectedly large: {size_mb:.2f} MB"
