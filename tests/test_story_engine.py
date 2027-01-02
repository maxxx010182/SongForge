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
        y0 = min(idx // 2, max(0, height - 10))
        y1 = max(y0 + 2, height - min(idx // 3, height - y0 - 2))
        draw.rectangle([idx, y0, min(width - 1, idx + 12), y1], fill=c)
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
    assert "CYRILLIC TITLE TYPOGRAPHY" in cover_prompt
    assert "STRICT NO-MOCKUP RULE" in cover_prompt
    assert "NO letters" in page_prompt
    assert "RIGHT ~42%" in page_prompt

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

    # 2) gpt-image-2.5 упал -> переключение на nano-banana-2.1 внутри СОЮЗ
    souz.reset_mock()
    souz.upload_reference.return_value = "fid_456"
    souz.create_image_job.side_effect = [
        RuntimeError("gpt-image busy"),
        {"job_id": "job_2", "status": "completed", "url": "https://cdn.example/out2.png"},
    ]
    with patch("backend.services.story_image_engine.requests.get", return_value=mock_resp):
        img, provider = engine.generate_image(prompt="test prompt", reference_paths=[photo_path])
    assert provider == "souz:nano-banana-2.1"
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

    # Новые 3:4 обложки с ИИ-текстом (cover_clean_path=None) + 3:2 широкие развороты
    ai_cover = tmp_path / "ai_cover_34.jpg"
    ai_cover.write_bytes(_make_sample_png(768, 1024, (28, 42, 86)))
    wide_pages: list[dict] = []
    for idx in range(1, 11):
        wp = tmp_path / f"wide_{idx}.png"
        wp.write_bytes(_make_sample_png(1152, 768, (35 + idx * 12, 70 + idx * 10, 145)))
        wide_pages.append(
            {
                "scene_title": f"Тайна леса {idx}",
                "text": (
                    f"Ариша осторожно ступала по мягкому мху и видела золотых светлячков. "
                    f"Впереди открывалась светлая поляна и добрая встреча на шаге {idx}."
                ),
                "image_path": str(wp),
            }
        )
    for fmt in PDF_FORMATS:
        wout = tmp_path / f"wide_book_{fmt.id}.pdf"
        wres = build_book_pdf(
            output_path=wout,
            format_id=fmt.id,
            title="Ариша и Тайна Озера",
            hero_name="Ариша",
            moral="Доброе сердце освещает любой путь.",
            cover_path=ai_cover,
            cover_clean_path=None,
            pages=wide_pages,
            qr_url="https://sozdaipesnu.ru/?utm_source=story_pdf&story_id=test2",
        )
        assert wres.is_file() and wres.read_bytes().startswith(b"%PDF-")


def test_story_image_prefer_backup_and_vision_qa_retry(tmp_path: Path, monkeypatch) -> None:
    from backend import settings
    from backend.database.db import get_connection, init_db
    from backend.services import kie_client as kie_mod
    from backend.services import story_service as ss_mod
    from backend.services.story_image_engine import StoryImageEngine
    from backend.services.story_service import StoryService
    from backend.services.story_writer import StoryPlan, StoryWriter

    # 1. prefer_backup=True разворачивает порядок моделей СОЮЗ: сначала nano-banana-2.1
    sample_png = _make_sample_png(512, 512, (60, 130, 190))
    souz_models_seen: list[str] = []

    class _OrderSouz:
        def configured(self) -> bool:
            return True

        def create_image_job(self, *, prompt: str, model: str, **kwargs):
            souz_models_seen.append(model)
            return {"job_id": "job_b", "status": "completed", "url": "https://cdn.example/backup.png"}

    kie_off = MagicMock()
    kie_off.configured.return_value = False
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = sample_png

    eng = StoryImageEngine(souz=_OrderSouz(), kie=kie_off)
    with patch("backend.services.story_image_engine.requests.get", return_value=mock_resp):
        img_b, prov = eng.generate_image(prompt="scene", reference_paths=[], prefer_backup=True)
    assert img_b == sample_png
    assert prov == "souz:nano-banana-2.1"
    assert souz_models_seen == ["nano-banana-2.1"]

    # 2. StoryWriter.inspect_story_image: ловит {"ok": false} и работает fail-open без ключа/при сбое
    monkeypatch.setattr(settings, "KIE_API_KEY", "")
    writer = StoryWriter()
    assert writer.inspect_story_image(sample_png, expected_desc="girl walking") == (True, "")

    monkeypatch.setattr(settings, "KIE_API_KEY", "test-key")
    monkeypatch.setattr(settings, "STORY_VISION_MODELS", ("gpt-5-2",))

    def _fake_vision_bad(self, system_prompt, user_text, image_data_url, **kwargs):
        assert image_data_url.startswith("data:image/jpeg;base64,")
        return '{"ok": false, "defect": "girl has three arms holding phone and sketchbook"}'

    monkeypatch.setattr(kie_mod.KieClient, "complete_with_image", _fake_vision_bad)
    ok, defect = writer.inspect_story_image(sample_png, expected_desc="girl at mirror")
    assert ok is False
    assert "three arms" in defect

    # Двухкадровый вызов передаёт и сцену, и оригинал ref_photo_path в extra_image_urls
    ref_file = tmp_path / "hero_orig.png"
    ref_file.write_bytes(sample_png)
    seen_extra: list[list[str]] = []

    def _fake_vision_two_frames(self, system_prompt, user_text, image_data_url, **kwargs):
        seen_extra.append(list(kwargs.get("extra_image_urls") or []))
        assert "Image 2 is the original reference photo" in system_prompt
        return '{"ok": true}'

    monkeypatch.setattr(kie_mod.KieClient, "complete_with_image", _fake_vision_two_frames)
    ok2, _ = writer.inspect_story_image(
        sample_png,
        expected_desc="adult woman near oak tree",
        ref_photo_path=ref_file,
        chapter_text="Солнце улыбнулась и подошла к дубу.",
    )
    assert ok2 is True
    assert len(seen_extra) == 1 and len(seen_extra[0]) == 1 and seen_extra[0][0].startswith("data:image/jpeg;base64,")

    # Проверяем story_needs_critic и фильтр без pуppets в felt
    from backend.services.story_writer import story_needs_critic
    assert "puppets" not in get_style("felt").prompt_rule.lower()
    good_plan = StoryPlan(
        title="Ариша и Лес",
        moral="Добрая улыбка согревает лучше любых сокровищ.",
        hero_visual="girl in red coat",
        cover_scene_prompt="girl in pine forest",
        pages=[
            {"scene_title": f"Глава {i}", "text": " ".join(["слово"] * 65), "illustration_prompt": "scene"}
            for i in range(1, 11)
        ],
    )
    assert story_needs_critic(good_plan, age_id="4_6", gender="girl", hero_name="Ариша") is False
    short_plan = StoryPlan(
        title="Ариша и Лес",
        moral="Добрая улыбка.",
        hero_visual="girl",
        cover_scene_prompt="forest",
        pages=[{"scene_title": "Глава 1", "text": "Короткий текст.", "illustration_prompt": "s"}] * 10,
    )
    assert story_needs_critic(short_plan, age_id="4_6", gender="girl", hero_name="Ариша") is True

    # 3. StoryService.generate_all_pages и create_free_cover: перерисовка корректора строго на gpt-image-2.5 (без переключения на nano-banana-2.1)
    init_db()
    monkeypatch.setattr(ss_mod, "STORY_STORAGE_DIR", tmp_path / "storybooks")
    monkeypatch.setattr(settings, "STORY_VISION_QA_ENABLED", True)

    class _QaImages:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        def generate_image(self, *, prompt: str, reference_paths=None, aspect_ratio="1:1", resolution="1K", idempotency_prefix="story", prefer_backup=False):
            self.calls.append({"prefix": idempotency_prefix, "prefer_backup": prefer_backup, "prompt": prompt, "aspect_ratio": aspect_ratio})
            return sample_png, "souz:gpt-image-2.5"

    seen_cover_titles: list[str] = []

    class _QaWriter(StoryWriter):
        def draft_cover_outline(self, **kwargs):
            return StoryPlan(
                title="Ариша и Зеркало",
                moral="Доброта важнее всего.",
                hero_visual="blonde girl",
                cover_scene_prompt="cover",
                pages=[],
            )

        def inspect_story_image(self, image_bytes: bytes, *, expected_desc: str = "", ref_photo_path=None, chapter_text: str = "", expected_title: str = ""):
            if expected_title:
                seen_cover_titles.append(expected_title)
                if len(seen_cover_titles) == 1:
                    return False, "misspelled Russian title"
                return True, ""
            if expected_desc.startswith("Defect scene 2"):
                # Первый вариант и retry1 (оба gpt-image-2.5 синие) отклоняем -> остаётся на gpt-image-2.5+qa1? без вызова nano-banana-2.1
                from PIL import Image
                from io import BytesIO
                with Image.open(BytesIO(image_bytes)) as im:
                    if im.getpixel((10, 10))[:2] == (60, 130):
                        return False, "remove third arm"
            return True, ""

    qa_imgs = _QaImages()
    qa_writer = _QaWriter()
    svc = StoryService(writer=qa_writer, image_engine=qa_imgs)
    uid = 9900001234
    try:
        contact = svc.get_or_create_contact(max_user_id=uid, name="QA Tester")
        svc.grant_consent(contact["id"])
        svc.update_contact(
            contact["id"],
            draft_patch={
                "hero_name": "Ариша",
                "gender": "girl",
                "age_id": "4_6",
                "style_id": "paper_cut",
                "theme_id": "new_year",
                "plot_id": "ny_toys",
            },
        )
        book = svc.create_free_cover(contact=svc.get_contact_by_id(contact["id"]), photo_bytes=sample_png)
        book_id = book["id"]
        assert seen_cover_titles == ["Ариша и Зеркало", "Ариша и Зеркало"]
        cov_calls = [c for c in qa_imgs.calls if c["prefix"].startswith(f"cov-{book_id}")]
        assert len(cov_calls) == 2
        assert cov_calls[0]["aspect_ratio"] == "3:4" and cov_calls[1]["aspect_ratio"] == "3:4"
        assert all(not c["prefer_backup"] for c in cov_calls)
        assert "EXACT SPELLING" in cov_calls[0]["prompt"] and "misspelled Russian title" in cov_calls[1]["prompt"]

        with get_connection() as conn:
            plan_pages = [
                {
                    "scene_title": f"Глава {i}",
                    "text": f"Ариша идёт по сказке на шаге {i}.",
                    "illustration_prompt": ("Defect scene 2 at ice mirror" if i == 2 else f"Clean scene {i}"),
                }
                for i in range(1, 11)
            ]
            story_payload = {
                "pages": plan_pages,
                "critic_checked": True,
                "directed": True,
                "song_prompt": "Колыбельная для Ариши.",
                "cast_lock": "blonde girl",
            }
            conn.execute(
                "UPDATE story_books SET status='queued', story_json=?, pages_json='[]' WHERE id=?",
                (__import__("json").dumps(story_payload, ensure_ascii=False), book_id),
            )
        qa_imgs.calls.clear()
        done = svc.generate_all_pages(svc.get_book(book_id))
        qa1_calls = [c for c in qa_imgs.calls if c["prefix"] == f"pg-{book_id}-2-qa"]
        assert len(qa1_calls) == 1 and qa1_calls[0]["prefer_backup"] is False
        assert qa1_calls[0]["aspect_ratio"] == "3:2"
        assert "CRITICAL VISUAL FIX: remove third arm" in qa1_calls[0]["prompt"]
        assert all(not c["prefer_backup"] for c in qa_imgs.calls)
        pages_res = __import__("json").loads(done["pages_json"])
        assert pages_res[1]["provider"] == "souz:gpt-image-2.5+qa1?"
        assert str(pages_res[1].get("qa_note") or "").startswith("warn1:")

        # Проверяем ветку успеха после 1-го автоисправления на gpt-image-2.5
        class _FixOnPrimaryImgs:
            def __init__(self) -> None:
                self.calls: list[dict] = []

            def generate_image(self, *, prompt: str, reference_paths=None, aspect_ratio="1:1", resolution="1K", idempotency_prefix="story", prefer_backup=False):
                self.calls.append({"prefix": idempotency_prefix, "prefer_backup": prefer_backup, "aspect_ratio": aspect_ratio})
                if idempotency_prefix.endswith("-qa"):
                    return _make_sample_png(512, 512, (20, 180, 90)), "souz:gpt-image-2.5"
                return sample_png, "souz:gpt-image-2.5"

        fix_imgs = _FixOnPrimaryImgs()
        svc_fix = StoryService(writer=qa_writer, image_engine=fix_imgs)
        _, prov_fixed, note_fixed = svc_fix._generate_verified_page_image(
            book_id=book_id,
            page_idx=2,
            full_prompt="Scene 2 prompt",
            scene_prompt="Defect scene 2 at oak",
            refs=[],
            idempotency_prefix=f"pg-{book_id}-fix1",
        )
        assert prov_fixed == "souz:gpt-image-2.5+qa1"
        assert note_fixed.startswith("fixed1:")
        assert all(not c["prefer_backup"] for c in fix_imgs.calls)
        assert all(c["aspect_ratio"] == "3:2" for c in fix_imgs.calls)
    finally:
        with get_connection() as conn:
            c = conn.execute("SELECT id FROM story_contacts WHERE max_user_id = ?", (str(uid),)).fetchone()
            if c:
                conn.execute("DELETE FROM story_books WHERE contact_id = ?", (c["id"],))
                conn.execute("DELETE FROM story_contacts WHERE id = ?", (c["id"],))


def test_adaptive_book_decor_and_mirror_spreads(tmp_path: Path, monkeypatch) -> None:
    from backend.database.db import get_connection, init_db
    from backend.services import story_service as ss_mod
    from backend.services.story_pdf_builder import (
        _render_story_page,
        _resolve_book_decor,
        build_book_pdf,
    )
    from backend.services.story_service import StoryService
    from backend.services.story_writer import StoryPlan, StoryWriter

    d_space_felt = _resolve_book_decor(theme_id="space", style_id="felt", age_id="4_6")
    assert d_space_felt.motifs == "cosmic"
    assert d_space_felt.stitch_border is True
    assert d_space_felt.mature is False

    d_adult = _resolve_book_decor(theme_id="princess", style_id="watercolor", age_id="adult")
    assert d_adult.mature is True
    assert d_adult.motifs == "craft_clean"
    assert d_adult.clean_modern_frame is True

    d_cars = _resolve_book_decor(theme_id="cars", style_id="adventure_comic", age_id="1_3")
    assert d_cars.motifs == "dynamic"
    assert d_cars.toddler is True

    # Проверяем зеркальные развороты в квадрате 21×21 (нечётные vs чётные главы)
    from PIL import Image
    from backend.services.story_catalog import get_pdf_format

    fmt_sq = get_pdf_format("square_21")
    dark_art = Image.new("RGB", (600, 600), (20, 30, 70))
    odd_im = _render_story_page(
        fmt=fmt_sq,
        page_num=1,
        scene_title="Глава 1",
        text="Космическая сказка начинается смелым шагом вперёд среди далёких созвездий.",
        art_img=dark_art,
        target_w=1000,
        target_h=1000,
        decor=d_space_felt,
    )
    even_im = _render_story_page(
        fmt=fmt_sq,
        page_num=2,
        scene_title="Глава 2",
        text="А на следующей орбите корабль мягко обогнул планету с синими кольцами.",
        art_img=dark_art,
        target_w=1000,
        target_h=1000,
        decor=d_space_felt,
    )
    # На нечётной главе арт слева (пиксель [180, 180] тёмный), на чётной — арт справа (пиксель [820, 180] тёмный)
    assert sum(odd_im.getpixel((180, 180))) < sum(odd_im.getpixel((820, 180)))
    assert sum(even_im.getpixel((820, 180))) < sum(even_im.getpixel((180, 180)))

    # ensure_pdf_for_format прокидывает theme_id, style_id, age_id в build_book_pdf
    init_db()
    monkeypatch.setattr(ss_mod, "STORY_STORAGE_DIR", tmp_path / "storybooks")
    seen_meta: list[tuple[str, str, str]] = []
    orig_build = build_book_pdf

    def _spy_build(**kwargs):
        seen_meta.append((kwargs.get("theme_id", ""), kwargs.get("style_id", ""), kwargs.get("age_id", "")))
        return orig_build(**kwargs)

    monkeypatch.setattr(ss_mod, "build_book_pdf", _spy_build)
    sample_png = _make_sample_png(512, 512, (40, 100, 180))

    class _FastImgs:
        def generate_image(self, **kwargs):
            return sample_png, "souz:gpt-image-2.5"

    class _FastWriter(StoryWriter):
        def draft_cover_outline(self, **kwargs):
            return StoryPlan(title="Тим и Звезда", moral="Смелость ведёт вперёд.", hero_visual="boy", cover_scene_prompt="stars", pages=[])

    svc = StoryService(writer=_FastWriter(), image_engine=_FastImgs())
    uid = 9900005678
    try:
        contact = svc.get_or_create_contact(max_user_id=uid, name="Parent")
        svc.grant_consent(contact["id"])
        svc.update_contact(
            contact["id"],
            draft_patch={
                "hero_name": "Тим",
                "gender": "boy",
                "age_id": "1_3",
                "style_id": "felt",
                "theme_id": "space",
                "plot_id": "sp_star",
            },
        )
        book = svc.create_free_cover(contact=svc.get_contact_by_id(contact["id"]), photo_bytes=sample_png)
        book_id = book["id"]
        with get_connection() as conn:
            plan_pages = [{"scene_title": f"Глава {i}", "text": f"Тим летит на ракете шаг {i}.", "illustration_prompt": f"s{i}"} for i in range(1, 11)]
            payload = {"pages": plan_pages, "critic_checked": True, "directed": True, "song_prompt": "Песня", "cast_lock": "boy"}
            conn.execute("UPDATE story_books SET status='queued', story_json=?, pages_json='[]' WHERE id=?", (__import__("json").dumps(payload), book_id))
        svc.generate_all_pages(svc.get_book(book_id))
        pdf_path, _ = svc.ensure_pdf_for_format(book_id=book_id, format_id="a4_landscape")
        assert pdf_path.is_file()
        assert seen_meta == [("space", "felt", "1_3")]

        # Проверяем уникальные мотивы и подбор шрифтов обложки (Вариант Б)
        from backend.services.story_pdf_builder import stamp_cover_title
        d_wizard = _resolve_book_decor(theme_id="magic_school", style_id="pixar_3d", age_id="4_6")
        d_pet = _resolve_book_decor(theme_id="pet", style_id="felt", age_id="4_6")
        d_toys = _resolve_book_decor(theme_id="toys", style_id="watercolor", age_id="4_6")
        assert d_wizard.motifs == "wizard" and d_wizard.cover_font == "lobster"
        assert d_pet.motifs == "paw" and d_pet.cover_font == "balsamiq" and d_pet.stitch_border is True
        assert d_toys.motifs == "playful" and d_toys.cover_font == "balsamiq"
        assert stamp_cover_title(sample_png, "Ариша и Тайна Книги", theme_id="magic_school", style_id="pixar_3d")[:2] == b"\xff\xd8"
    finally:
        with get_connection() as conn:
            c = conn.execute("SELECT id FROM story_contacts WHERE max_user_id = ?", (str(uid),)).fetchone()
            if c:
                conn.execute("DELETE FROM story_books WHERE contact_id = ?", (c["id"],))
                conn.execute("DELETE FROM story_contacts WHERE id = ?", (c["id"],))


def test_v241_cover_title_freeze_moral_trim_unified_cast_and_page_reroll(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """v2.11.241: заморозка title после обложки, умная обрезка морали, единый каст и точечный reroll до 2 раз."""
    from backend.services import story_service as ss_mod
    from backend.services.story_service import StoryService
    from backend.services.story_writer import StoryPlan, _trim_sentence

    init_db()
    monkeypatch.setattr(ss_mod, "STORY_STORAGE_DIR", tmp_path / "storybooks")

    # 1. _trim_sentence не обрезает середину слова и сохраняет фразу до 240 символов
    long_moral = (
        "Настоящая дружба не знает преград, когда рядом смелое сердце, верные друзья "
        "и готовность прийти на помощь даже в самую тёмную грозу, не отступая ни на шаг."
    )
    assert 150 < len(long_moral) <= 240
    assert _trim_sentence(long_moral, 240) == long_moral
    too_long = long_moral + " И ещё одна длинная вторая часть предложения, которая явно выходит за лимит двести сорок символов и должна обрезаться по границе."
    trimmed = _trim_sentence(too_long, 240)
    assert len(trimmed) <= 240 and trimmed.endswith(".")

    # 2. single_cover_ref=True исключает ссылку на несуществующий Reference image 2
    p_single = build_page_illustration_prompt(
        scene_prompt="girl looking at glowing lantern",
        hero_visual="girl in red coat",
        style_id="watercolor",
        age_label="4–6 лет",
        page_num=3,
        cast_lock="girl in red coat and tabby cat",
        has_cover_ref=True,
        single_cover_ref=True,
    )
    assert "Reference image 2" not in p_single
    assert "ANTI-TEXT REFERENCE LOCK" in p_single
    assert "Reference image 1 is ONLY for keeping the hero's recognizable face" in p_single
    assert "cover companions" in p_single

    # 3. Проверка заморозки title обложки, прокидывания cover_scene_prompt и reroll_page_illustration
    sample_png = _make_sample_png(512, 512, (60, 110, 175))
    img_calls: list[dict] = []
    draft_kwargs_seen: list[dict] = []

    class _Imgs:
        def generate_image(self, **kwargs):
            img_calls.append(kwargs)
            return _make_sample_png(512, 512, (40 + len(img_calls) * 7, 90, 170)), "souz:gpt-image-2.5"

    class _Writer(StoryWriter):
        def draft_cover_outline(self, **kwargs):
            return StoryPlan(
                title="Ариша и Тайна Озера",
                moral=long_moral,
                hero_visual="girl in blue coat with tabby cat",
                cover_scene_prompt="girl hugging tabby cat beside winter pine",
                pages=[],
            )

        def draft_story(self, **kwargs):
            draft_kwargs_seen.append(kwargs)
            return StoryPlan(
                title="Совершенно Другой Заголовок",
                moral=long_moral,
                hero_visual="girl in blue coat with tabby cat",
                cover_scene_prompt=kwargs.get("cover_scene_prompt", ""),
                pages=[
                    {
                        "scene_title": f"Глава {i}",
                        "text": f"Ариша и кот Мурзик идут вперёд на шаге {i}.",
                        "illustration_prompt": f"ONLY Arisha and tabby cat at snowy pine step {i}. DO NOT include any extra animals.",
                    }
                    for i in range(1, 11)
                ],
            )

        def polish_story(self, plan, **kwargs):
            return plan

        def critique_and_fix_story(self, plan, **kwargs):
            plan.title = "Критик Попытался Сломать Название"
            return plan

        def direct_illustrations(self, plan, **kwargs):
            return plan

        def build_song_brief(self, plan, **kwargs):
            return "Песня про Аришу и кота Мурзика"

        def inspect_story_image(self, img_bytes, *, expected_desc=""):
            return True, ""

    svc = StoryService(writer=_Writer(), image_engine=_Imgs())
    uid = 9900005777
    try:
        contact = svc.get_or_create_contact(max_user_id=uid, name="Мама Ариши")
        svc.grant_consent(contact["id"])
        svc.update_contact(
            contact["id"],
            draft_patch={
                "hero_name": "Ариша",
                "gender": "girl",
                "age_id": "4_6",
                "style_id": "watercolor",
                "theme_id": "new_year",
                "plot_id": "ny_toys",
                "facts": "есть рыжий кот Мурзик",
            },
        )
        book = svc.create_free_cover(contact=svc.get_contact_by_id(contact["id"]), photo_bytes=sample_png)
        book_id = book["id"]
        assert book["title"] == "Ариша и Тайна Озера"

        with get_connection() as conn:
            conn.execute("UPDATE story_books SET status = 'queued' WHERE id = ?", (book_id,))
        done_book = svc.generate_all_pages(svc.get_book(book_id))

        # Заголовок заморожен под одобренную обложку, 152-ФЗ оригинал удалён, cover_scene_prompt дошёл до автора
        assert done_book["title"] == "Ариша и Тайна Озера"
        assert done_book["photo_path"] == ""
        assert draft_kwargs_seen and "tabby cat" in draft_kwargs_seen[0].get("cover_scene_prompt", "")

        # Собираем PDF и убеждаемся, что он закэширован
        pdf_before, _ = svc.ensure_pdf_for_format(book_id=book_id, format_id="a4_portrait")
        assert pdf_before.is_file()

        # Точечная замена №1 без оригинального фото (используется cover.jpg на основной gpt-image-2.5 в 3:2)
        img_calls.clear()
        b1, out1, left1 = svc.reroll_page_illustration(contact_id=contact["id"], book_id=book_id, page_index=3)
        assert left1 == 1
        assert b1["page_rerolls_used"] == 1
        assert out1.is_file()
        assert b1["pdf_paths_json"] == "{}"
        assert not pdf_before.exists()
        assert img_calls[0].get("prefer_backup") is False
        assert img_calls[0].get("aspect_ratio") == "3:2"
        assert any("cover.jpg" in str(p) for p in (img_calls[0].get("reference_paths") or []))

        # Точечная замена №2 + пересборка PDF
        b2, out2, left2 = svc.reroll_page_illustration(contact_id=contact["id"], book_id=book_id, page_index=7)
        assert left2 == 0
        assert b2["page_rerolls_used"] == 2
        assert out2.is_file()
        pdf_after, _ = svc.ensure_pdf_for_format(book_id=book_id, format_id="a4_portrait")
        assert pdf_after.is_file()

        # Попытка №3 отклоняется лимитом
        with pytest.raises(ValueError, match="использованы все"):
            svc.reroll_page_illustration(contact_id=contact["id"], book_id=book_id, page_index=1)
    finally:
        with get_connection() as conn:
            c = conn.execute("SELECT id FROM story_contacts WHERE max_user_id = ?", (str(uid),)).fetchone()
            if c:
                conn.execute("DELETE FROM story_books WHERE contact_id = ?", (c["id"],))
                conn.execute("DELETE FROM story_contacts WHERE id = ?", (c["id"],))


def test_v249_archetypes_plot_exclusion_and_name_typo_critic(monkeypatch) -> None:
    import json
    from backend import settings
    from backend.services import kie_client as kie_mod
    from backend.services.story_catalog import get_plot
    from backend.services.story_writer import (
        _STORY_ARCHETYPES,
        StoryPlan,
        StoryWriter,
        _find_suspected_name_typos,
        pick_story_archetype,
        story_needs_critic,
    )

    # 1. 7 distinct story archetypes & rotation via exclude_archetypes
    all_keys = list(_STORY_ARCHETYPES.keys())
    assert len(all_keys) == 7
    picked_id, desc, beats = pick_story_archetype(
        plot_id="ny_lights",
        age_id="4_6",
        theme_id="new_year",
        exclude_archetypes=all_keys[:-1],
    )
    assert picked_id == all_keys[-1]
    assert len(beats) == 10 and desc

    # 2. get_plot(..., exclude_plot_ids=...) avoids prior plots for surprise
    seen_ids: list[str] = []
    for _ in range(4):
        p = get_plot("new_year", "surprise", exclude_plot_ids=seen_ids)
        if p.id not in seen_ids:
            seen_ids.append(p.id)
    assert len(seen_ids) == 4
    fallback_p = get_plot(
        "new_year",
        "surprise",
        exclude_plot_ids=seen_ids + [f"ny_extra_{i}" for i in range(1, 15)],
    )
    assert fallback_p.id

    # 3. _find_suspected_name_typos catches vowel typos like "Ареше" without false positives on valid declensions
    clean_pages = [
        "Ариша надела тёплый шарфик и улыбнулась пушистому лисёнку.",
        "Снег мягко лёг на варежку Ариши, а фонарик засветился у Ариши в ладонях.",
        "Для Ариши и с Аришей тропинка вела прямо к огоньку; подруга помахала Арише.",
    ]
    assert _find_suspected_name_typos(clean_pages, "Ариша") == []

    typo_pages = clean_pages + ["Стоило Ареше коснуться хрустального мостика, как зажглись звёзды."]
    typos = _find_suspected_name_typos(typo_pages, "Ариша")
    assert "Ареше" in typos
    assert _find_suspected_name_typos(typo_pages, "Ариша", ignore_text="Подруга Ареша") == []

    typo_story = StoryPlan(
        title="Ариша и Мост",
        moral="Настоящее чудо рождается из доброго сердца.",
        hero_visual="girl in red coat with snow fox",
        cover_scene_prompt="girl with snow fox",
        pages=[
            {
                "scene_title": f"Глава {i}",
                "text": (
                    "Стоило Ареше шагнуть вперёд, как свет задрожал. " + " ".join(["слово"] * 55)
                    if i == 5
                    else "Ариша шла по тихой зимней тропинке рядом с лисёнком. " + " ".join(["слово"] * 55)
                ),
                "illustration_prompt": "winter path",
            }
            for i in range(1, 11)
        ],
    )
    assert story_needs_critic(typo_story, age_id="4_6", gender="girl", hero_name="Ариша") is True

    # critique_and_fix_story forwards detected typo hint into critic LLM prompt
    seen_prompts: list[str] = []

    class _FakeCriticLlm:
        def complete(self, system_prompt, user_text, **kwargs):
            seen_prompts.append(user_text)
            fixed_pages = [
                {
                    "scene_title": p["scene_title"],
                    "text": p["text"].replace("Ареше", "Арише"),
                }
                for p in typo_story.pages
            ]
            return json.dumps(
                {
                    "title": typo_story.title,
                    "moral": typo_story.moral,
                    "hero_visual": typo_story.hero_visual,
                    "pages": fixed_pages,
                },
                ensure_ascii=False,
            )

    writer = StoryWriter(llm=_FakeCriticLlm())
    fixed = writer.critique_and_fix_story(
        typo_story,
        hero_name="Ариша",
        age_id="4_6",
        theme_id="new_year",
        gender="girl",
    )
    assert seen_prompts and "Ареше" in seen_prompts[0]
    assert all("Ареше" not in p["text"] for p in fixed.pages)


def test_v249_pre_cover_outline_vision_lock_continuity_variant_a_and_medallion(tmp_path: Path, monkeypatch) -> None:
    import pymupdf
    from PIL import Image
    from io import BytesIO
    from backend import settings
    from backend.database.db import get_connection, init_db
    from backend.services import kie_client as kie_mod
    from backend.services import story_service as ss_mod
    from backend.services.story_image_engine import StoryImageError
    from backend.services.story_pdf_builder import build_book_pdf
    from backend.services.story_service import StoryService
    from backend.services.story_writer import StoryPlan, StoryWriter

    # 1. inspect_story_image forwards >260 chars chapter_text (Rule 6: old woman vs old man)
    sample_png = _make_sample_png(600, 400, (55, 115, 180))
    seen_user_msgs: list[str] = []
    seen_sys_msgs: list[str] = []
    monkeypatch.setattr(settings, "KIE_API_KEY", "test-key")
    monkeypatch.setattr(settings, "STORY_VISION_MODELS", ("gpt-5-2",))

    def _capture_vision(self, system_prompt, user_text, image_data_url, **kwargs):
        seen_sys_msgs.append(system_prompt)
        seen_user_msgs.append(user_text)
        if "exact animal/companion" in system_prompt:
            return '{"ok": true, "hero_outfit": "teal wool coat and cream scarf", "main_companion": "snowy white owl"}'
        return '{"ok": true}'

    monkeypatch.setattr(kie_mod.KieClient, "complete_with_image", _capture_vision)
    real_writer = StoryWriter()
    long_chapter = ("Пушистый снег тихо падал на ели и освещённую тропинку у леса. " * 7) + "Навстречу вышла добрая старушка с корзинкой."
    assert len(long_chapter) > 320
    ok_pg, _ = real_writer.inspect_story_image(
        sample_png,
        expected_desc="girl meeting old woman",
        chapter_text=long_chapter,
    )
    assert ok_pg is True
    assert "старушка" in seen_user_msgs[0]
    assert "Supporting cast & scene accuracy" in seen_sys_msgs[0]

    # inspect_cover_and_extract_lock extracts hero_outfit + main_companion in same QA call
    ok_cov, defect_cov, passport = real_writer.inspect_cover_and_extract_lock(
        sample_png,
        expected_desc="cover scene",
        expected_title="Ариша и Тайна Озера",
    )
    assert ok_cov is True and defect_cov == ""
    assert passport["hero_outfit"] == "teal wool coat and cream scarf"
    assert passport["main_companion"] == "snowy white owl"

    # 2. StoryService end-to-end: pre-cover outline -> cover Vision lock -> draft_story continuity + avoid_books + Variant A
    init_db()
    monkeypatch.setattr(ss_mod, "STORY_STORAGE_DIR", tmp_path / "storybooks")
    monkeypatch.setattr(settings, "STORY_VISION_QA_ENABLED", True)

    recorded_outline_calls: list[dict] = []
    recorded_draft_calls: list[dict] = []

    class _ContinuityWriter(StoryWriter):
        def draft_cover_outline(self, **kwargs):
            recorded_outline_calls.append(dict(kwargs))
            return StoryPlan(
                title="Ариша и Хрустальный Маяк",
                moral="Чуткое сердце освещает самую тёмную ночь.",
                hero_visual="girl in teal coat with snowy owl",
                cover_scene_prompt="girl in teal coat and snowy owl before glowing lighthouse",
                pages=[],
                archetype_id="mystery_clues",
                hero_outfit="navy star cloak",
                main_companion="snowy owl",
                plot_outline=[f"Событие главы {i} с белой совой у маяка" for i in range(1, 11)],
            )

        def inspect_cover_and_extract_lock(self, image_bytes: bytes, *, expected_desc: str = "", ref_photo_path=None, expected_title: str = ""):
            return True, "", {
                "hero_outfit": "emerald velvet coat and knitted hat",
                "main_companion": "tiny silver Arctic fox",
            }

        def inspect_story_image(self, image_bytes: bytes, *, expected_desc: str = "", ref_photo_path=None, chapter_text: str = "", expected_title: str = ""):
            return True, ""

        def draft_story(self, **kwargs):
            recorded_draft_calls.append(dict(kwargs))
            return StoryPlan(
                title=kwargs.get("seed_title") or "Ариша и Хрустальный Маяк",
                moral="Чуткое сердце освещает самую тёмную ночь.",
                hero_visual=kwargs.get("hero_visual") or "girl in emerald velvet coat with tiny silver Arctic fox",
                cover_scene_prompt=kwargs.get("cover_scene_prompt") or "girl at lighthouse",
                pages=[
                    {
                        "scene_title": f"Глава {i}",
                        "text": "Ариша и её серебристый лисёнок бежали к маяку под мягким снегом. " + " ".join(["свет"] * 50),
                        "illustration_prompt": f"Scene {i} with girl and silver Arctic fox at lighthouse",
                    }
                    for i in range(1, 11)
                ],
                archetype_id=kwargs.get("archetype_id") or "mystery_clues",
                hero_outfit=kwargs.get("hero_outfit") or "",
                main_companion=kwargs.get("main_companion") or "",
                plot_outline=list(kwargs.get("plot_outline") or []),
            )

        def polish_story(self, plan, **kwargs):
            return plan

        def critique_and_fix_story(self, plan, **kwargs):
            return plan

        def build_song_brief(self, plan, **kwargs):
            return "Нежная сказочная колыбельная для Ариши и её серебристого лисёнка."

    img_calls: list[dict] = []
    fail_on_format_adapt = {"active": False}

    class _VarAImages:
        def generate_image(self, *, prompt: str, reference_paths=None, aspect_ratio="1:1", resolution="1K", idempotency_prefix="story", prefer_backup=False):
            img_calls.append({
                "prefix": idempotency_prefix,
                "aspect_ratio": aspect_ratio,
                "refs": [Path(r).name for r in (reference_paths or ())],
            })
            if fail_on_format_adapt["active"] and idempotency_prefix.startswith("covfmt-"):
                raise StoryImageError("temporary API timeout")
            if aspect_ratio == "3:2":
                return _make_sample_png(900, 600, (40, 120, 190)), "souz:gpt-image-2.5"
            if aspect_ratio == "1:1":
                return _make_sample_png(800, 800, (50, 135, 165)), "souz:gpt-image-2.5"
            return _make_sample_png(750, 1000, (45, 95, 175)), "souz:gpt-image-2.5"

    svc = StoryService(writer=_ContinuityWriter(), image_engine=_VarAImages())
    uid = 9900002490
    try:
        contact = svc.get_or_create_contact(max_user_id=uid, name="Variant A Tester")
        svc.grant_consent(contact["id"])
        svc.update_contact(
            contact["id"],
            draft_patch={
                "hero_name": "Ариша",
                "gender": "girl",
                "age_id": "4_6",
                "style_id": "paper_cut",
                "theme_id": "new_year",
                "plot_id": "ny_lights",
            },
        )
        # Seed a finished prior book so avoid_books + _get_user_story_history kick in
        prior_book = svc.create_free_cover(contact=svc.get_contact_by_id(contact["id"]), photo_bytes=sample_png)
        with get_connection() as conn:
            conn.execute("UPDATE story_books SET status = 'done' WHERE id = ?", (prior_book["id"],))

        book2 = svc.create_free_cover(contact=svc.get_contact_by_id(contact["id"]), photo_bytes=sample_png)
        assert recorded_outline_calls[-1].get("avoid_books")
        assert "emerald velvet coat" in book2["hero_visual"]
        assert "tiny silver Arctic fox" in book2["hero_visual"]

        svc.generate_all_pages(book2)
        assert len(recorded_draft_calls) == 1
        dcall = recorded_draft_calls[0]
        assert dcall["archetype_id"] == "mystery_clues"
        assert dcall["hero_outfit"] == "emerald velvet coat and knitted hat"
        assert dcall["main_companion"] == "tiny silver Arctic fox"
        assert len(dcall["plot_outline"]) == 10
        assert dcall["avoid_books"]

        # Фоновая подготовка Варианта А внутри generate_all_pages: 3:2 и 1:1 обложки уже сгенерированы и закэшированы
        prebuilt_adapt = [c for c in img_calls if c["prefix"].startswith("covfmt-")]
        assert {c["aspect_ratio"] for c in prebuilt_adapt} == {"3:2", "1:1"}
        assert all(c["refs"] == ["cover.jpg"] for c in prebuilt_adapt)
        assert svc.needs_format_cover_generation(book_id=book2["id"], format_id="a4_portrait") is False
        assert svc.needs_format_cover_generation(book_id=book2["id"], format_id="a4_landscape") is False
        assert svc.needs_format_cover_generation(book_id=book2["id"], format_id="square_21") is False

        calls_before = len(img_calls)
        p_port, _ = svc.ensure_pdf_for_format(book_id=book2["id"], format_id="a4_portrait")
        p_land, _ = svc.ensure_pdf_for_format(book_id=book2["id"], format_id="a4_landscape")
        p_sq, _ = svc.ensure_pdf_for_format(book_id=book2["id"], format_id="square_21")
        assert p_port.read_bytes()[:4] == b"%PDF"
        assert p_land.read_bytes()[:4] == b"%PDF"
        assert p_sq.read_bytes()[:4] == b"%PDF"
        assert len(img_calls) == calls_before

        # Обратная совместимость для старых книг (без cover_a4_landscape.jpg): ленивая адаптация по клику + кэш
        cov_land = ss_mod._story_dir(book2["id"]) / "cover_a4_landscape.jpg"
        cov_land.unlink()
        p_land.unlink()
        with get_connection() as conn:
            conn.execute("UPDATE story_books SET pdf_paths_json = '{}' WHERE id = ?", (book2["id"],))
        assert svc.needs_format_cover_generation(book_id=book2["id"], format_id="a4_landscape") is True
        p_land2, _ = svc.ensure_pdf_for_format(book_id=book2["id"], format_id="a4_landscape")
        assert p_land2.is_file()
        assert svc.needs_format_cover_generation(book_id=book2["id"], format_id="a4_landscape") is False
        lazy_adapt = [c for c in img_calls[calls_before:] if c["prefix"].startswith("covfmt-")]
        assert len(lazy_adapt) == 1 and lazy_adapt[0]["aspect_ratio"] == "3:2"

        # Fail-open fallback: remove cover_a4_landscape.jpg + pdf cache and fail cover adaptation -> still builds valid PDF
        cov_land.unlink()
        p_land2.unlink()
        with get_connection() as conn:
            conn.execute("UPDATE story_books SET pdf_paths_json = '{}' WHERE id = ?", (book2["id"],))
        fail_on_format_adapt["active"] = True
        p_land_fb, _ = svc.ensure_pdf_for_format(book_id=book2["id"], format_id="a4_landscape")
        assert p_land_fb.read_bytes()[:4] == b"%PDF"

        # 3. Visual pixel verification: full-bleed landscape cover + zero red title spill in Page 12 medallion
        red_header_cover = tmp_path / "cover_red_top.jpg"
        im_cov = Image.new("RGB", (900, 600), (25, 110, 190))
        for y in range(0, 200):  # top ~33% header band ("Ариша") in unmistakable red
            for x in range(900):
                im_cov.putpixel((x, y), (240, 20, 20))
        im_cov.save(red_header_cover, format="JPEG", quality=92)

        green_scene = tmp_path / "scene_1.png"
        Image.new("RGB", (900, 600), (40, 165, 95)).save(green_scene, format="PNG")

        out_vis_pdf = tmp_path / "visual_check.pdf"
        build_book_pdf(
            output_path=out_vis_pdf,
            format_id="a4_landscape",
            title="Ариша и Хрустальный Маяк",
            hero_name="Ариша",
            moral="Чуткое сердце освещает самую тёмную ночь.",
            cover_path=red_header_cover,
            gender="girl",
            theme_id="new_year",
            style_id="paper_cut",
            age_id="4_6",
            pages=[
                {"scene_title": f"Глава {i}", "text": "Ариша и лисёнок шли вперёд. " * 6, "image_path": str(green_scene)}
                for i in range(1, 11)
            ],
            qr_url="https://sozdaipesnu.ru/?story_id=test",
            native_format_cover=True,
        )
        doc = pymupdf.open(out_vis_pdf)
        try:
            assert len(doc) == 12
            p0_pix = doc[0].get_pixmap(dpi=72)
            p0_im = Image.open(BytesIO(p0_pix.tobytes("png"))).convert("RGB")
            # Left & right edges must be red/blue illustration, NOT cream margins
            assert p0_im.getpixel((5, 20))[0] > 180 and p0_im.getpixel((p0_im.width - 5, 20))[0] > 180

            p11_pix = doc[11].get_pixmap(dpi=72)
            p11_im = Image.open(BytesIO(p11_pix.tobytes("png"))).convert("RGB")
            # Page 12 medallion uses clean Page 1 illustration, never the red cover header
            for yy in range(0, p11_im.height, 8):
                for xx in range(0, p11_im.width, 8):
                    r, g, b = p11_im.getpixel((xx, yy))
                    assert not (r > 200 and g < 60 and b < 60)

            # Even WITHOUT valid Page 1 image (fallback to cover_path), Page 12 medallion crops lower portion (0.36h..0.94h), skipping red top!
            out_fb_pdf = tmp_path / "visual_fallback.pdf"
            build_book_pdf(
                output_path=out_fb_pdf,
                format_id="a4_landscape",
                title="Ариша и Хрустальный Маяк",
                hero_name="Ариша",
                moral="Чуткое сердце освещает самую тёмную ночь.",
                cover_path=red_header_cover,
                gender="girl",
                theme_id="new_year",
                style_id="paper_cut",
                age_id="4_6",
                pages=[
                    {"scene_title": f"Глава {i}", "text": "Ариша и лисёнок шли вперёд. " * 6, "image_path": ""}
                    for i in range(1, 11)
                ],
                qr_url="https://sozdaipesnu.ru/?story_id=test",
                native_format_cover=True,
            )
            doc_fb = pymupdf.open(out_fb_pdf)
            try:
                p11_fb = Image.open(BytesIO(doc_fb[11].get_pixmap(dpi=72).tobytes("png"))).convert("RGB")
                for yy in range(0, p11_fb.height, 8):
                    for xx in range(0, p11_fb.width, 8):
                        r, g, b = p11_fb.getpixel((xx, yy))
                        assert not (r > 200 and g < 60 and b < 60)
            finally:
                doc_fb.close()
        finally:
            doc.close()
    finally:
        with get_connection() as conn:
            c = conn.execute("SELECT id FROM story_contacts WHERE max_user_id = ?", (str(uid),)).fetchone()
            if c:
                conn.execute("DELETE FROM story_books WHERE contact_id = ?", (c["id"],))
                conn.execute("DELETE FROM story_contacts WHERE id = ?", (c["id"],))


def test_v250_no_duplicate_pet_victim_gadgets_allowed_and_scene_first_prompts() -> None:
    import json
    from backend.services.story_writer import (
        StoryPlan,
        StoryWriter,
        _pet_exclusion_rule,
        build_cover_prompt,
        build_page_illustration_prompt,
        story_needs_critic,
    )

    facts_with_phone_and_pets = "Любит зависать в телефоне, есть кошка Буся и хаски Буран"
    rule = _pet_exclusion_rule(facts_with_phone_and_pets)
    assert "кошки/котята" in rule and "собаки/щенки" in rule

    # 1. Гаджет из брифа (телефон) разрешён и НЕ вызывает лишнего критика
    clean_phone_plan = StoryPlan(
        title="Ариша и Небесный Дирижабль",
        moral="Живой рисунок объединяет сердца быстрее любых чудес.",
        hero_visual="girl in lavender cloak with tabby cat and husky",
        cover_scene_prompt="girl holding glowing smartphone sketch near airship tower",
        pages=[
            {
                "scene_title": f"Глава {i}",
                "text": (
                    "Ариша достала любимый телефон, нарисовала светящуюся карту на экране, а кошка Буся и пёс Буран помогли открыть башню. "
                    + " ".join(["слово"] * 50)
                ),
                "illustration_prompt": "scene",
            }
            for i in range(1, 11)
        ],
    )
    assert story_needs_critic(clean_phone_plan, age_id="4_6", gender="girl", hero_name="Ариша", facts=facts_with_phone_and_pets) is False

    # 2. Но появление чужого котёнка при наличии кошки в брифе запускает критика (защита от второй кошки в кадре)
    dup_pet_plan = StoryPlan(
        title=clean_phone_plan.title,
        moral=clean_phone_plan.moral,
        hero_visual=clean_phone_plan.hero_visual,
        cover_scene_prompt=clean_phone_plan.cover_scene_prompt,
        pages=[
            {
                "scene_title": "Глава 2",
                "text": "В башне сидел испуганный серый котёнок, и Ариша с Бусей побежали его спасать. " + " ".join(["слово"] * 50),
                "illustration_prompt": "scene",
            }
            for _ in range(10)
        ],
    )
    assert story_needs_critic(dup_pet_plan, age_id="4_6", gender="girl", hero_name="Ариша", facts=facts_with_phone_and_pets) is True

    # 3. Обложка не хардкодит лишний фонарь и выводит сюжетный scene_hint в главный постер-фокус
    cov_prompt = build_cover_prompt(
        hero_name="Ариша",
        age_label="4-6 лет",
        style_id="fantasy_oil",
        theme_id="superhero",
        plot_title="Зов башни",
        facts=facts_with_phone_and_pets,
        variation_seed=0,
        scene_hint="girl holding glowing star sketchbook tablet, airship tower gleaming behind clouds",
        title="Ариша и Храброе Сердце",
    )
    assert "holding a warm glowing lantern" not in cov_prompt
    assert "MAIN POSTER STORY SCENE & KEY ARTIFACT" in cov_prompt
    assert "glowing star sketchbook tablet" in cov_prompt

    # 4. Внутренняя иллюстрация идёт в порядке Scene-First: сначала детальная сцена главы, затем сжатый Reference Lock
    pg_prompt = build_page_illustration_prompt(
        scene_prompt="Wide distant establishing shot inside dark echo alley between towers, girl shining glowing screen upward, husky sniffing steps",
        hero_visual="girl in purple cloak, cat, husky",
        style_id="fantasy_oil",
        age_label="4-6 лет",
        page_num=5,
        cast_lock="girl in purple star cloak, brown tabby cat, husky in blue bandana",
        has_cover_ref=True,
    )
    assert pg_prompt.index("SCENE TO ILLUSTRATE") < pg_prompt.index("REFERENCE LOCK:")

    # 5. direct_illustrations передаёт 10-шаговую режиссёрскую раскадровку и key_artifact в LLM
    seen_director_user: list[str] = []

    class _FakeDirLlm:
        def complete(self, system_prompt, user_text, **kwargs):
            seen_director_user.append(user_text)
            return json.dumps(
                {
                    "cast_lock": "girl in purple star cloak, brown tabby cat, husky in blue bandana",
                    "song_prompt": "Светлая сказочная песня о смелой Арише, Бусе и Буране у дирижабля.",
                    "pages": [
                        {"page": i, "illustration_prompt": f"Distinct shot {i} matching chapter event and light"}
                        for i in range(1, 11)
                    ],
                },
                ensure_ascii=False,
            )

    clean_phone_plan.key_artifact = "Светящийся скетчбук с экраном"
    clean_phone_plan.world_landmark = "Серебряный маяк с дирижаблем"
    clean_phone_plan.supporting_character = "Старый мастер-часовщик в зелёном переднике"
    dir_writer = StoryWriter(llm=_FakeDirLlm())
    directed = dir_writer.direct_illustrations(
        clean_phone_plan,
        hero_name="Ариша",
        age_id="4_6",
        theme_id="superhero",
        style_id="fantasy_oil",
        gender="girl",
        facts=facts_with_phone_and_pets,
    )
    assert seen_director_user and "MANDATORY 10-SHOT CAMERA & LIGHTING BLUEPRINT" in seen_director_user[0]
    assert "Светящийся скетчбук с экраном" in seen_director_user[0]
    assert "Серебряный маяк с дирижаблем" in seen_director_user[0]
    assert "Старый мастер-часовщик" in seen_director_user[0]
    assert directed.key_artifact == "Светящийся скетчбук с экраном"
    assert len(directed.pages) == 10 and "Distinct shot 5" in directed.pages[4]["illustration_prompt"]


def test_v251_cover_reroll_variations_and_variant_restore(tmp_path: Path, monkeypatch) -> None:
    import json
    from backend import settings
    from backend.database.db import get_connection, init_db
    from backend.services import story_service as ss_mod
    from backend.services.story_service import StoryService
    from backend.services.story_writer import StoryPlan, StoryWriter, build_cover_prompt

    # 1. Разные variation_seed дают заметно отличающиеся позы/ракурсы и явную директиву отличий
    p0 = build_cover_prompt(hero_name="Ариша", age_label="4-6 лет", style_id="fantasy_oil", theme_id="new_year", plot_title="Тайна", facts="", variation_seed=0)
    p1 = build_cover_prompt(hero_name="Ариша", age_label="4-6 лет", style_id="fantasy_oil", theme_id="new_year", plot_title="Тайна", facts="", variation_seed=1)
    p2 = build_cover_prompt(hero_name="Ариша", age_label="4-6 лет", style_id="fantasy_oil", theme_id="new_year", plot_title="Тайна", facts="", variation_seed=2)
    assert "FRESH COVER ALTERNATIVE" not in p0
    assert "FRESH COVER ALTERNATIVE #2" in p1 and "DYNAMIC ACTION ALTERNATIVE" in p1
    assert "FRESH COVER ALTERNATIVE #3" in p2 and "CINEMATIC FRAMED ARCH ALTERNATIVE" in p2

    # 2. StoryService: 3 разные обложки сохраняются в cover_v0/v1/v2, select_cover_variant возвращает №1 без траты токенов
    init_db()
    monkeypatch.setattr(ss_mod, "STORY_STORAGE_DIR", tmp_path / "storybooks")
    monkeypatch.setattr(settings, "STORY_VISION_QA_ENABLED", True)

    bytes_by_idx = {
        0: _make_sample_png(600, 800, (35, 85, 195)),
        1: _make_sample_png(600, 800, (195, 45, 55)),
        2: _make_sample_png(600, 800, (210, 165, 45)),
    }
    passports = [
        {"hero_outfit": "blue velvet coat", "main_companion": "snowy white owl"},
        {"hero_outfit": "scarlet wool poncho", "main_companion": "ginger fox"},
        {"hero_outfit": "gold star cape", "main_companion": "little glowing dragon"},
    ]
    img_calls: list[str] = []

    class _VarWriter(StoryWriter):
        def draft_cover_outline(self, **kwargs):
            return StoryPlan(
                title="Ариша и Тайна Маяка",
                moral="Светлое сердце находит путь даже сквозь метель.",
                hero_visual="blue velvet coat",
                cover_scene_prompt="girl in enchanted winter city",
                pages=[],
                hero_outfit="blue velvet coat",
                main_companion="snowy white owl",
            )

        def inspect_cover_and_extract_lock(self, image_bytes: bytes, *, expected_desc: str = "", ref_photo_path=None, expected_title: str = ""):
            from PIL import Image
            from io import BytesIO
            with Image.open(BytesIO(image_bytes)) as im:
                px = im.getpixel((10, 10))
            if px[0] > 180 and px[1] > 140:
                return True, "", dict(passports[2])
            if px[0] > 170:
                return True, "", dict(passports[1])
            return True, "", dict(passports[0])

    class _VarImages:
        def generate_image(self, *, prompt: str, reference_paths=None, aspect_ratio="1:1", resolution="1K", idempotency_prefix="story", prefer_backup=False):
            img_calls.append(idempotency_prefix)
            if idempotency_prefix.startswith("cov-"):
                return bytes_by_idx[0], "souz:gpt-image-2.5"
            if idempotency_prefix.endswith("-1"):
                return bytes_by_idx[1], "souz:gpt-image-2.5"
            return bytes_by_idx[2], "souz:gpt-image-2.5"

    svc = StoryService(writer=_VarWriter(), image_engine=_VarImages())
    uid = 9900002510
    try:
        contact = svc.get_or_create_contact(max_user_id=uid, name="Cover Switch Tester")
        svc.grant_consent(contact["id"])
        svc.update_contact(
            contact["id"],
            draft_patch={"hero_name": "Ариша", "gender": "girl", "age_id": "4_6", "style_id": "fantasy_oil", "theme_id": "new_year", "plot_id": "ny_lights"},
        )
        b0 = svc.create_free_cover(contact=svc.get_contact_by_id(contact["id"]), photo_bytes=bytes_by_idx[0])
        book_id = b0["id"]
        assert Path(b0["cover_path"]).read_bytes() == bytes_by_idx[0]
        assert (ss_mod._story_dir(book_id) / "cover_v0.jpg").read_bytes() == bytes_by_idx[0]

        b1 = svc.reroll_cover(contact_id=contact["id"], book_id=book_id)
        assert Path(b1["cover_path"]).read_bytes() == bytes_by_idx[1]
        assert "scarlet wool poncho" in b1["hero_visual"]

        b2 = svc.reroll_cover(contact_id=contact["id"], book_id=book_id)
        assert Path(b2["cover_path"]).read_bytes() == bytes_by_idx[2]
        assert "gold star cape" in b2["hero_visual"]

        # Возвращаемся к 1-й обложке с 0 вызовами генератора картинок!
        calls_before = len(img_calls)
        b_restored = svc.select_cover_variant(contact_id=contact["id"], book_id=book_id, variant_idx=0)
        assert len(img_calls) == calls_before
        assert Path(b_restored["cover_path"]).read_bytes() == bytes_by_idx[0]
        assert "blue velvet coat" in b_restored["hero_visual"]
        assert "snowy white owl" in b_restored["hero_visual"]
        sdata = json.loads(b_restored["story_json"])
        assert sdata["active_cover_idx"] == 0
        assert len(sdata["cover_variants"]) == 3

        with pytest.raises(ValueError, match="не найден"):
            svc.select_cover_variant(contact_id=contact["id"], book_id=book_id, variant_idx=9)
        with get_connection() as conn:
            conn.execute("UPDATE story_books SET status = 'done' WHERE id = ?", (book_id,))
        with pytest.raises(ValueError, match="до оплаты"):
            svc.select_cover_variant(contact_id=contact["id"], book_id=book_id, variant_idx=1)
    finally:
        with get_connection() as conn:
            c = conn.execute("SELECT id FROM story_contacts WHERE max_user_id = ?", (str(uid),)).fetchone()
            if c:
                conn.execute("DELETE FROM story_books WHERE contact_id = ?", (c["id"],))
                conn.execute("DELETE FROM story_contacts WHERE id = ?", (c["id"],))


def test_v252_supporting_character_consistency_and_diversity(tmp_path: Path, monkeypatch) -> None:
    import json
    from backend import settings
    from backend.database.db import get_connection, init_db
    from backend.services import kie_client as kie_mod
    from backend.services import story_service as ss_mod
    from backend.services.story_service import StoryService
    from backend.services.story_writer import StoryPlan, StoryWriter, _reinforce_supporting_prompt

    sup_ru = "Мирон, пожилой библиотекарь-реставратор с лавандовыми усами, в чернильном жилете"
    sup_en = "elderly white-haired librarian Miron with lavender mustache in dark ink waistcoat and round glasses"

    # 1. Голое имя в дальней сцене (гл. 7 / гл. 10) автоматически получает жёсткий возрастной паспорт
    bare_distant = _reinforce_supporting_prompt(
        "Wide lantern garden path where Miron watches from afar beneath purple twilight.",
        supporting_character=sup_ru,
        supporting_visual=sup_en,
        hero_name="Ариша",
    )
    assert "FIXED SUPPORTING CHARACTER LOCK" in bare_distant
    assert "lavender mustache" in bare_distant
    assert "NEVER draw as a child, boy, girl, or teen" in bare_distant

    # 2. Если возраст и приметы уже явно описаны в сцене — лишний хвост не дублируется
    already_rich = _reinforce_supporting_prompt(
        "Elderly white-haired librarian Miron with lavender mustache and round glasses leans beside the glass flask.",
        supporting_character=sup_ru,
        supporting_visual=sup_en,
        hero_name="Ариша",
    )
    assert "FIXED SUPPORTING CHARACTER LOCK" not in already_rich

    # 3. Если персонаж в сцене вообще не упоминается — его паспорт туда не влезает
    solo_scene = _reinforce_supporting_prompt(
        "Wide shot of Arisha kneeling on spiral stone stairs with her turquoise mechanical beetle.",
        supporting_character=sup_ru,
        supporting_visual=sup_en,
        hero_name="Ариша",
    )
    assert "Miron" not in solo_scene and "FIXED SUPPORTING CHARACTER LOCK" not in solo_scene

    # 4. direct_illustrations сохраняет supporting_visual, усиливает слабые сцены и ограничивает планы у стола
    seen_dir_sys: list[str] = []

    class _DirLlm:
        def complete(self, system_prompt, user_text, **kwargs):
            seen_dir_sys.append(system_prompt)
            pages = [
                {
                    "page": i,
                    "illustration_prompt": (
                        "Hero Arisha at wooden window while Miron closes the glass sash outside."
                        if i in (7, 10)
                        else f"Unique wide vista {i} for Arisha and beetle"
                    ),
                }
                for i in range(1, 11)
            ]
            return json.dumps(
                {
                    "cast_lock": "girl Arisha in purple velvet dress, turquoise beetle",
                    "supporting_visual": sup_en,
                    "song_prompt": "Добрая сказочная песня про Аришу и волшебного жучка в звёздной башне.",
                    "pages": pages,
                },
                ensure_ascii=False,
            )

    base_plan = StoryPlan(
        title="Ариша и Шёпот Страниц",
        moral="Внимание открывает скрытые смыслы.",
        hero_visual="girl in purple velvet dress",
        cover_scene_prompt="Arisha holding glowing silver pencil and starry book",
        supporting_character=sup_ru,
        pages=[
            {"scene_title": f"Глава {i}", "text": "Ариша шла вперёд. Мирон помог ей."}
            for i in range(1, 11)
        ],
    )
    directed = StoryWriter(llm=_DirLlm()).direct_illustrations(
        base_plan,
        hero_name="Ариша",
        age_id="7_9",
        theme_id="magic_school",
        style_id="fantasy_oil",
        gender="girl",
        facts="",
    )
    assert seen_dir_sys and "AT MOST 2 out of 10 chapters" in seen_dir_sys[0]
    assert directed.supporting_visual == sup_en
    assert "FIXED SUPPORTING CHARACTER LOCK" in directed.pages[6]["illustration_prompt"]
    assert "FIXED SUPPORTING CHARACTER LOCK" in directed.pages[9]["illustration_prompt"]
    assert "FIXED SUPPORTING CHARACTER LOCK" not in directed.pages[0]["illustration_prompt"]

    # 5. Vision QA + StoryService: передают supporting_character & supporting_visual при проверке внутренних глав
    sample_png = _make_sample_png(600, 400, (40, 70, 140))
    seen_qa_user: list[str] = []
    seen_qa_sys: list[str] = []
    monkeypatch.setattr(settings, "KIE_API_KEY", "test-key")
    monkeypatch.setattr(settings, "STORY_VISION_MODELS", ("gpt-5-2",))

    def _capture_qa(self, system_prompt, user_text, image_data_url, **kwargs):
        seen_qa_sys.append(system_prompt)
        seen_qa_user.append(user_text)
        return '{"ok": true}'

    monkeypatch.setattr(kie_mod.KieClient, "complete_with_image", _capture_qa)

    init_db()
    monkeypatch.setattr(ss_mod, "STORY_STORAGE_DIR", tmp_path / "storybooks")
    monkeypatch.setattr(settings, "STORY_VISION_QA_ENABLED", True)

    class _FullSupportWriter(StoryWriter):
        def draft_cover_outline(self, **kwargs):
            return StoryPlan(
                title="Ариша и Шёпот Страниц",
                moral="Настоящие знания открываются тем, кто умеет слышать.",
                hero_visual="purple velvet dress",
                cover_scene_prompt="Arisha with silver pencil and beetle",
                pages=[],
                supporting_character=sup_ru,
            )

        def inspect_cover_and_extract_lock(self, image_bytes: bytes, *, expected_desc: str = "", ref_photo_path=None, expected_title: str = ""):
            return True, "", {"hero_outfit": "purple velvet dress", "main_companion": "turquoise beetle"}

        def draft_story(self, **kwargs):
            return StoryPlan(
                title="Ариша и Шёпот Страниц",
                moral="Настоящие знания открываются тем, кто умеет слышать.",
                hero_visual="purple velvet dress",
                cover_scene_prompt="Arisha in tower",
                supporting_character=sup_ru,
                pages=[
                    {
                        "scene_title": f"Глава {i}",
                        "text": "Ариша осторожно открыла светлую страницу. Мирон улыбнулся у окна. " + " ".join(["свет"] * 45),
                    }
                    for i in range(1, 11)
                ],
            )

        def direct_illustrations(self, plan, **kwargs):
            return directed

    class _StaticImg:
        def generate_image(self, *, prompt: str, reference_paths=None, aspect_ratio="1:1", resolution="1K", idempotency_prefix="story", prefer_backup=False):
            return _make_sample_png(600, 800 if aspect_ratio == "3:4" else 400, (50, 90, 150)), "souz:gpt-image-2.5"

    svc = StoryService(writer=_FullSupportWriter(), image_engine=_StaticImg())
    uid = 9900002520
    try:
        contact = svc.get_or_create_contact(max_user_id=uid, name="Support QA Tester")
        svc.grant_consent(contact["id"])
        svc.update_contact(
            contact["id"],
            draft_patch={"hero_name": "Ариша", "gender": "girl", "age_id": "7_9", "style_id": "fantasy_oil", "theme_id": "magic_school", "plot_id": "magic_secret"},
        )
        b = svc.create_free_cover(contact=svc.get_contact_by_id(contact["id"]), photo_bytes=sample_png)
        svc.generate_all_pages(b)
        done = svc.get_book(b["id"])
        assert done is not None
        sdata = json.loads(done["story_json"])
        assert sdata.get("supporting_visual") == sup_en
        assert seen_qa_user and any("elderly white-haired librarian Miron" in msg for msg in seen_qa_user)
        assert seen_qa_sys and any("FAIL IMMEDIATELY if an elderly/adult supporting character" in sys_p for sys_p in seen_qa_sys)
    finally:
        with get_connection() as conn:
            c = conn.execute("SELECT id FROM story_contacts WHERE max_user_id = ?", (str(uid),)).fetchone()
            if c:
                conn.execute("DELETE FROM story_books WHERE contact_id = ?", (c["id"],))
                conn.execute("DELETE FROM story_contacts WHERE id = ?", (c["id"],))


def test_v253_cover_no_leaked_creatures_season_and_clone_rules(monkeypatch) -> None:
    from backend import settings
    from backend.services import kie_client as kie_mod
    from backend.services.story_catalog import get_theme
    from backend.services.story_writer import (
        StoryPlan,
        StoryWriter,
        build_adapted_cover_prompt,
        build_cover_prompt,
    )

    # 1. Темы не навязывают лишних существ (жар-птица, филин, единорог, мишка, попугай и т.д.) через world_hint
    assert "жар-птиц" not in get_theme("ru_folk").world_hint.lower()
    assert "филин" not in get_theme("magic_school").world_hint.lower()
    assert "единорог" not in get_theme("fairies").world_hint.lower()
    assert "попуга" not in get_theme("pirates").world_hint.lower()
    assert "мишк" not in get_theme("toys").world_hint.lower()

    # 2. build_cover_prompt при scene_hint ставит сюжетную сцену во главу угла и запрещает случайных птиц/животных
    cov_prompt = build_cover_prompt(
        hero_name="Мариша",
        age_label="4-6 лет",
        style_id="clay",
        theme_id="ru_folk",
        plot_title="Секрет зеркального озера",
        facts="ёжик Пушок",
        scene_hint="smiling little girl in turquoise coat holding glowing shell beside small silver-tipped hedgehog and golden fish leaping in lake",
        title="Мариша и Смех Золотой Рыбки",
    )
    assert "golden fish" in cov_prompt
    assert "MAIN POSTER STORY SCENE" in cov_prompt
    assert "NEVER inject unrelated stock birds" in cov_prompt
    assert "жар-птиц" not in cov_prompt.lower()
    assert cov_prompt.index("MAIN POSTER STORY SCENE") < cov_prompt.index("Story world flavor:")

    adapted = build_adapted_cover_prompt(
        title="Мариша и Смех Золотой Рыбки",
        hero_name="Мариша",
        style_id="clay",
        theme_id="ru_folk",
        target_aspect="3:2",
    )
    assert "жар-птиц" not in adapted.lower()
    assert "world atmosphere" in adapted

    # 3. draft_story, direct_illustrations и Vision QA несут правила про сезон/окна, запрет клонов и анти-спойлер Гл. 1
    seen_draft_user: list[str] = []
    seen_dir_sys: list[str] = []

    class _RuleProbeLlm:
        def complete(self, system_prompt, user_text, **kwargs):
            if "MANDATORY 10-SHOT CAMERA" in user_text:
                seen_dir_sys.append(system_prompt)
                return json.dumps(
                    {
                        "cast_lock": "girl Marisha in turquoise coat",
                        "supporting_visual": "",
                        "song_prompt": "Добрая летняя сказка.",
                        "pages": [{"page": i, "illustration_prompt": f"Summer scene {i}"} for i in range(1, 11)],
                    },
                    ensure_ascii=False,
                )
            seen_draft_user.append(user_text)
            return json.dumps(
                {
                    "title": "Мариша и Смех Золотой Рыбки",
                    "moral": "Цени друзей рядом.",
                    "hero_visual": "turquoise coat",
                    "cover_scene_prompt": "girl at lake",
                    "pages": [{"scene_title": f"Глава {i}", "text": " ".join(["лето"] * 45)} for i in range(1, 11)],
                },
                ensure_ascii=False,
            )

    w = StoryWriter(llm=_RuleProbeLlm())
    plan = w.draft_story(
        hero_name="Мариша",
        age_id="4_6",
        theme_id="ru_folk",
        plot_id="rf_pike",
        style_id="clay",
        gender="girl",
    )
    assert seen_draft_user and "тысячу зеркальных копий или двойников" in seen_draft_user[0]
    w.direct_illustrations(plan, hero_name="Мариша", age_id="4_6", theme_id="ru_folk", style_id="clay", gender="girl")
    assert seen_dir_sys and "EXACT SETTING, WEATHER, SEASON & LIGHTING" in seen_dir_sys[0]
    assert "summer home scene NEVER accidentally draws snowdrifts" in seen_dir_sys[0]
    assert "NEVER inside opening Chapter 1" in seen_dir_sys[0]

    seen_qa_sys: list[str] = []
    monkeypatch.setattr(settings, "KIE_API_KEY", "test-key")
    monkeypatch.setattr(settings, "STORY_VISION_MODELS", ("gpt-5-2",))
    monkeypatch.setattr(
        kie_mod.KieClient,
        "complete_with_image",
        lambda self, sys_p, u_msg, img, **kw: seen_qa_sys.append(sys_p) or '{"ok": true}',
    )
    sample_png = _make_sample_png(400, 300, (40, 110, 140))
    ok, _ = StoryWriter().inspect_story_image(sample_png, expected_desc="palace hall", chapter_text="Глава")
    assert ok is True
    assert seen_qa_sys and "foreground, middle-ground crowd, or background" in seen_qa_sys[0]


def test_v258_pdf_clickable_uri_links_all_formats(tmp_path) -> None:
    import pymupdf
    from backend.services.story_catalog import PDF_FORMATS
    from backend.services.story_pdf_builder import build_book_pdf

    cov_path = tmp_path / "cov.png"
    page_img_path = tmp_path / "p1.png"
    cov_path.write_bytes(_make_sample_png(600, 800, (55, 95, 145)))
    page_img_path.write_bytes(_make_sample_png(800, 600, (75, 130, 115)))
    target_uri = "https://sozdaipesnu.ru/?story_id=giftbook123&utm_source=story_pdf&utm_medium=qr&utm_campaign=book"

    for fmt in PDF_FORMATS:
        out_pdf = tmp_path / f"book_{fmt.id}.pdf"
        build_book_pdf(
            output_path=out_pdf,
            format_id=fmt.id,
            title="Ариша и Поющий Ветер",
            hero_name="Ариша",
            moral="Доброе слово согревает любой путь.",
            cover_path=cov_path,
            cover_clean_path=cov_path,
            theme_id="forest",
            style_id="watercolor",
            age_id="4_6",
            pages=[
                {
                    "scene_title": f"Глава {i}",
                    "text": "Ариша шагала по мягкой тропинке сквозь лес. " * 6,
                    "image_path": str(page_img_path),
                }
                for i in range(1, 11)
            ],
            qr_url=target_uri,
            native_format_cover=True,
        )
        doc = pymupdf.open(out_pdf)
        try:
            assert len(doc) == 12
            last_page = doc[11]
            links = last_page.get_links()
            uri_links = [lk for lk in links if lk.get("uri") == target_uri]
            assert len(uri_links) == 2, f"expected QR + button URI links for {fmt.id}, got {links}"
            pw, ph = last_page.rect.width, last_page.rect.height
            for lk in uri_links:
                r = lk["from"]
                assert 0 <= r.x0 < r.x1 <= pw + 0.5
                assert 0 <= r.y0 < r.y1 <= ph + 0.5
        finally:
            doc.close()


def test_v258_paid_story_free_song_gift_end_to_end_and_refund(monkeypatch) -> None:
    import uuid
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    import backend.app as app_mod
    from backend.database.db import get_connection, init_db, utc_now
    from backend.models import ProduceResponse, ProductionPlan
    from backend.services.music_poll_service import MusicPollService
    from backend.services.story_service import StoryService

    init_db()
    uid = str(uuid.uuid4())
    contact_id = f"sc_{uuid.uuid4().hex[:12]}"
    unpaid_book_id = f"sb_unp_{uuid.uuid4().hex[:10]}"
    paid_book_id = f"sb_paid_{uuid.uuid4().hex[:10]}"
    paid_book2_id = f"sb_fail_{uuid.uuid4().hex[:10]}"
    now = utc_now()

    try:
        with get_connection() as conn:
            # Пользователь без нот И с уже потраченной пробной попыткой
            conn.execute(
                """
                INSERT INTO users (id, email, display_name, balance, trial_generations_used, created_at)
                VALUES (?, ?, ?, 0, 1, ?)
                """,
                (uid, f"gift_{uid[:8]}@example.com", f"Читатель_{uid[:8]}", now),
            )
            conn.execute(
                """
                INSERT INTO story_contacts (id, max_user_id, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (contact_id, f"max_{uid[:8]}", now, now),
            )
            for bid, status, paid_at in (
                (unpaid_book_id, "done", ""),
                (paid_book_id, "done", now),
                (paid_book2_id, "done", now),
            ):
                conn.execute(
                    """
                    INSERT INTO story_books (
                        id, contact_id, max_user_id, status, hero_name, age_id, theme_id,
                        title, moral, story_json, pages_json, pdf_paths_json,
                        paid_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 'Алиса', '4_6', 'forest', 'Алиса в лесу', 'Добро побеждает', ?, '[]', '{}', ?, ?, ?)
                    """,
                    (
                        bid,
                        contact_id,
                        f"max_{uid[:8]}",
                        status,
                        '{"song_prompt": "Волшебная добрая песенка для Алисы"}',
                        paid_at,
                        now,
                        now,
                    ),
                )

        client = TestClient(app_mod.app)
        tok = app_mod.auth_service.create_session(uid)
        client.cookies.set(app_mod.auth_service.COOKIE_NAME, tok)

        # 1. Публичный пресет показывает gift_eligible=True только для оплаченной книги
        r_pre = client.get(f"/api/story-song-preset/{paid_book_id}")
        assert r_pre.status_code == 200
        assert r_pre.json()["gift_eligible"] is True
        assert r_pre.json()["gift_used"] is False

        r_unp = client.get(f"/api/story-song-preset/{unpaid_book_id}")
        assert r_unp.status_code == 200
        assert r_unp.json()["gift_eligible"] is False

        # 2. Без подарка и с 0 нот / 0 триала — 403
        r_no = client.post("/api/produce", json={"idea": "Обычная песня"})
        assert r_no.status_code == 403

        # 3. Для неоплаченной книги подарок недоступен — 403
        r_bad = client.post(
            "/api/produce",
            json={"idea": "Песня", "story_book_id": unpaid_book_id},
        )
        assert r_bad.status_code == 403

        # 4. Через paid_book_id /api/produce проходит даже при 0 нот и 0 триала!
        fake_prod_id = str(uuid.uuid4())
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO generations (
                    id, task_id, created_at, status, progress_hint,
                    idea, title, lyrics, style, plan_json, user_id
                ) VALUES (?, '', ?, 'planned', '', 'Песня', 'Песня Алисы', 'Слова песни', 'pop', '{}', ?)
                """,
                (fake_prod_id, now, uid),
            )

        monkeypatch.setattr(
            app_mod.producer,
            "produce",
            lambda *a, **kw: ProduceResponse(
                success=True,
                production_id=fake_prod_id,
                plan=ProductionPlan(),
                title="Песня Алисы",
                lyrics="Слова песни",
                style="pop",
                message="ok",
                reused=False,
            ),
        )
        r_ok_prod = client.post(
            "/api/produce",
            json={"idea": "Песня для Алисы", "story_book_id": paid_book_id},
        )
        assert r_ok_prod.status_code == 200

        # 5. Запуск музыки с story_book_id списывает подарок, НЕ трогает баланс, открывает оба трека целиком
        fake_task_id = f"task_{uuid.uuid4().hex[:10]}"

        def _fake_start_music(**kwargs):
            with get_connection() as conn:
                conn.execute(
                    "UPDATE generations SET task_id = ?, status = 'generating' WHERE id = ?",
                    (fake_task_id, fake_prod_id),
                )
            return fake_task_id

        monkeypatch.setattr(app_mod.producer, "start_music", _fake_start_music)
        monkeypatch.setattr(app_mod.job_queue, "enqueue_poll", lambda **kw: None)

        r_start = client.post(
            "/api/music/start",
            json={
                "production_id": fake_prod_id,
                "lyrics": "Слова песни для Алисы длинные",
                "style": "acoustic children pop",
                "title": "Песня Алисы",
                "idea": "Песня по сказке",
                "story_book_id": paid_book_id,
            },
        )
        assert r_start.status_code == 200
        s_body = r_start.json()
        assert s_body["generation_mode"] == "story_gift"
        assert s_body["balance"] == 0

        # Подарок сразу помечен использованным — второй запуск по этой же сказке запрещён (403)
        r_pre2 = client.get(f"/api/story-song-preset/{paid_book_id}")
        assert r_pre2.json()["gift_eligible"] is False
        assert r_pre2.json()["gift_used"] is True
        r_dup = client.post(
            "/api/create-song",
            json={"idea": "Вторая песня к той же сказке", "story_book_id": paid_book_id},
        )
        assert r_dup.status_code == 403

        # 6. Завершение задачи переносит оба трека прямо в фонотеку с purchased=1 и note_charged=0
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE generations
                SET status = 'success',
                    music_url_a = 'https://cdn.example/a.mp3',
                    music_url_b = 'https://cdn.example/b.mp3',
                    duration_a = 190,
                    duration_b = 185
                WHERE id = ?
                """,
                (fake_prod_id,),
            )
        r_stat = client.get(f"/api/music/status/{fake_task_id}")
        assert r_stat.status_code == 200
        st_json = r_stat.json()
        assert st_json["purchased"] is True
        assert st_json["prepaid"] is True

        with get_connection() as conn:
            u_row = conn.execute("SELECT balance, trial_generations_used FROM users WHERE id = ?", (uid,)).fetchone()
            lib_cnt = conn.execute("SELECT COUNT(*) AS c FROM user_library WHERE generation_id = ?", (fake_prod_id,)).fetchone()["c"]
        assert int(u_row["balance"]) == 0
        assert int(u_row["trial_generations_used"]) == 1
        assert int(lib_cnt) == 2

        # 7. Если подарочная генерация падает на этапе поллинга — подарок сказке возвращается, а фейковая нота НЕ начисляется
        fail_prod_id = str(uuid.uuid4())
        fail_task_id = f"task_{uuid.uuid4().hex[:10]}"
        tok2 = StoryService().claim_song_gift(paid_book2_id)
        assert tok2
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO generations (
                    id, task_id, created_at, status, progress_hint,
                    idea, title, lyrics, style, plan_json, user_id, story_book_id
                ) VALUES (?, ?, ?, 'generating', '', 'Сказка 2', 'Песня 2', 'Текст 2', 'pop', '{}', ?, ?)
                """,
                (fail_prod_id, fail_task_id, now, uid, paid_book2_id),
            )
        StoryService().bind_song_gift_generation(
            paid_book2_id, generation_id=fail_prod_id, claim_token=tok2
        )
        assert StoryService().is_song_gift_available(paid_book2_id) is False

        poller = MusicPollService()
        monkeypatch.setattr(poller, "_handoff_to_apipass", lambda *a, **kw: False)
        monkeypatch.setattr(poller._queue, "remove_poll", lambda **kw: None)
        monkeypatch.setattr(
            poller._history,
            "get_by_task",
            lambda t: {"id": fail_prod_id, "user_id": uid, "music_provider": "sunoapi", "progress_hint": ""},
        )
        monkeypatch.setattr(
            poller._music,
            "get_status",
            lambda *a, **kw: {"state": "failed", "fail_msg": "boom"},
        )
        assert poller.process_task(fail_task_id) == "failed"

        assert StoryService().is_song_gift_available(paid_book2_id) is True
        with get_connection() as conn:
            u_row2 = conn.execute("SELECT balance FROM users WHERE id = ?", (uid,)).fetchone()
        assert int(u_row2["balance"]) == 0
    finally:
        with get_connection() as conn:
            conn.execute("DELETE FROM user_library WHERE user_id = ?", (uid,))
            conn.execute("DELETE FROM generations WHERE user_id = ?", (uid,))
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
            conn.execute("DELETE FROM story_books WHERE contact_id = ?", (contact_id,))
            conn.execute("DELETE FROM story_contacts WHERE id = ?", (contact_id,))
            conn.execute("DELETE FROM users WHERE id = ?", (uid,))

