"""Отдельные HTML-страницы юрдокументов для /legal/* (анкета GetPlatinum)."""

from __future__ import annotations

from pathlib import Path

from backend.settings import MAX_BOT_USERNAME, STORY_MAX_BOT_USERNAME

ROOT_DIR = Path(__file__).resolve().parent.parent
LEGAL_HTML_DIR = ROOT_DIR / "scripts" / "legal_html"

_PAGES = {
    "terms": {
        "title": "Пользовательское соглашение",
        "subtitle": "Сервис «СоздайСвоюПесню» (sozdaipesnu.ru)",
        "description": "Пользовательское соглашение сервиса СоздайСвоюПесню (sozdaipesnu.ru): правила использования студии.",
        "updated": "27 декабря 2026 г.",
        "file": "agreement.html",
    },
    "privacy": {
        "title": "Политика конфиденциальности",
        "subtitle": "В соответствии с Федеральным законом №152-ФЗ «О персональных данных»",
        "description": "Политика конфиденциальности сервиса СоздайСвоюПесню: какие данные обрабатывает ИП Мошкин М.А. и зачем.",
        "updated": "27 декабря 2026 г.",
        "file": "privacy.html",
    },
    "offer": {
        "title": "Публичная оферта",
        "subtitle": "на оказание услуг посредством сервиса «СоздайСвоюПесню»",
        "description": "Публичная оферта сервиса СоздайСвоюПесню: условия оплаты нот и оказания услуг.",
        "updated": "27 декабря 2026 г.",
        "file": "offer.html",
    },
    "consent": {
        "title": "Согласие на обработку персональных данных",
        "subtitle": "Сервис «СоздайСвоюПесню» (sozdaipesnu.ru)",
        "description": "Согласие на обработку персональных данных сервиса СоздайСвоюПесню (152-ФЗ).",
        "updated": "27 декабря 2026 г.",
        "file": "consent.html",
    },
}


def _back_target(bot: str) -> tuple[str, str, str]:
    kind = (bot or "").strip().lower()
    if kind == "story":
        handle = (STORY_MAX_BOT_USERNAME or "id720401732483_1_bot").lstrip("@")
        return f"https://max.ru/{handle}", "← Вернуться в бота сказок", '<a href="/" class="legal-site-link">На сайт</a>'
    if kind == "song":
        handle = (MAX_BOT_USERNAME or "id720401732483_bot").lstrip("@")
        return f"https://max.ru/{handle}", "← Вернуться в бота песен", '<a href="/" class="legal-site-link">На сайт</a>'
    return "/", "← На главную", ""


def render_legal_page(slug: str, *, bot: str = "") -> str:
    meta = _PAGES.get(slug)
    if not meta:
        raise KeyError(slug)
    body_path = LEGAL_HTML_DIR / meta["file"]
    if not body_path.is_file():
        raise FileNotFoundError(str(body_path))
    body = body_path.read_text(encoding="utf-8")
    back_href, back_label, secondary_site = _back_target(bot)
    bottom_back = (
        f'<div class="legal-bottom-back"><a href="{back_href}" class="legal-btn">{back_label}</a></div>'
        if secondary_site
        else ""
    )
    canonical = f"https://sozdaipesnu.ru/legal/{slug}"
    description = meta["description"]
    title = meta["title"]
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{title} — СоздайСвоюПесню</title>
  <meta name="description" content="{description}">
  <meta name="robots" content="index,follow">
  <link rel="canonical" href="{canonical}">
  <link rel="stylesheet" href="/assets/vendor/fonts/fonts.css">
  <style>
    *, *::before, *::after {{ box-sizing: border-box; }}
    body {{ margin: 0; min-height: 100vh; font-family: Inter, system-ui, sans-serif; background: #09090b; color: #e4e4e7; }}
    a {{ color: #facc15; text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    .legal-head {{ border-bottom: 1px solid rgba(255,255,255,.1); background: rgba(9,9,11,.9); }}
    .legal-head-inner {{ max-width: 48rem; margin: 0 auto; padding: 1rem; display: flex; align-items: center; justify-content: space-between; gap: 1rem; flex-wrap: wrap; }}
    .legal-nav-left {{ display: flex; align-items: center; gap: .9rem; flex-wrap: wrap; }}
    .legal-back {{ color: #facc15; font-weight: 600; }}
    .legal-back:hover {{ color: #fde047; text-decoration: none; }}
    .legal-site-link {{ font-size: .82rem; color: #a1a1aa; }}
    .legal-site-link:hover {{ color: #e4e4e7; }}
    .legal-domain {{ font-size: .75rem; color: #71717a; }}
    .legal-main {{ max-width: 48rem; margin: 0 auto; padding: 2.5rem 1rem; }}
    .legal-date {{ font-size: .75rem; color: #71717a; margin-bottom: .5rem; }}
    .legal-title {{ font-size: 1.875rem; line-height: 2.25rem; font-weight: 700; color: #facc15; margin: 0 0 .5rem; }}
    .legal-sub {{ color: #a1a1aa; margin: 0 0 2rem; }}
    .legal-bottom-back {{ margin-top: 2rem; padding-top: 1.25rem; border-top: 1px solid rgba(255,255,255,.1); }}
    .legal-btn {{ display: inline-flex; align-items: center; gap: .45rem; padding: .75rem 1.25rem; border-radius: .85rem; background: #facc15; color: #09090b; font-weight: 700; font-size: .92rem; text-decoration: none; }}
    .legal-btn:hover {{ background: #fde047; text-decoration: none; }}
    .prose h2 {{ color: #facc15; font-size: 1.25rem; font-weight: 700; margin: 1.5rem 0 .75rem; }}
    .prose h3 {{ color: #f4f4f5; font-size: 1.05rem; font-weight: 600; margin: 1rem 0 .5rem; }}
    .prose p, .prose li {{ color: #a1a1aa; line-height: 1.7; margin-bottom: .75rem; }}
    .prose ul {{ list-style: disc; padding-left: 1.25rem; margin-bottom: 1rem; }}
    .prose strong {{ color: #e4e4e7; }}
  </style>
</head>
<body>
  <header class="legal-head">
    <div class="legal-head-inner">
      <div class="legal-nav-left"><a href="{back_href}" class="legal-back">{back_label}</a>{secondary_site}</div>
      <span class="legal-domain">sozdaipesnu.ru</span>
    </div>
  </header>
  <main class="legal-main">
    <div class="legal-date">Последнее обновление: {meta["updated"]}</div>
    <h1 class="legal-title">{meta["title"]}</h1>
    <p class="legal-sub">{meta["subtitle"]}</p>
    <div class="prose">{body}</div>
    {bottom_back}
  </main>
</body>
</html>"""