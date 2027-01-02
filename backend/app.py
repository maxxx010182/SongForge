import hmac
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path

import requests
from fastapi import Cookie, Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from backend.database.db import get_connection
from backend.logger import log
from backend.models import (
    ConsultantRequest,
    ConsultantResponse,
    HelperThreadResponse,
    CreatePaymentOrderRequest,
    CreateSongRequest,
    CreateSongResponse,
    EmailAuthRequest,
    EmailVerifyRequest,
    FullAudioResponse,
    HistoryItem,
    ExploreItem,
    LikeResponse,
    HistoryPreviewResponse,
    LibraryItem,
    PublishResponse,
    LyricsRequest,
    MeResponse,
    MusicRequest,
    MusicStartRequest,
    MusicStatusResponse,
    PaymentOrderResponse,
    PaymentOrderStatusResponse,
    PaymentPackage,
    ProduceRequest,
    ProduceResponse,
    SavedTextRequest,
    SavedTextResponse,
    PurchaseResponse,
    ProfileUpdateRequest,
    ProfileUpdateResponse,
    PublicTrackResponse,
    StyleRequest,
    AdminBalanceAdjustRequest,
    AdminArtStudioRequest,
    ApplyCoverRequest,
    ArtStudioModeResponse,
    HolidayThemeResponse,
    AdminHolidayThemeRequest,
    ExchangeBrushesRequest,
    PostcardDrawRequest,
    AdminDashboardResponse,
    AdminGrantRequest,
    AdminCreatePersonasRequest,
    AdminSeedLikesRequest,
    AdminSeedCommentRequest,
    AdminUpdateTrackTitleRequest,
    AdminUpdateAuthorNameRequest,
    AdminBoostTrackRequest,
    AdminPublishUnclaimedRequest,
    ArtExhibitionAdminUpdateRequest,
    ArtExhibitionBoostLikesRequest,
    ArtExhibitionItem,
    ArtExhibitionLikeResponse,
    ArtExhibitionModerateRequest,
    ArtExhibitionPublishRequest,
    ArtExhibitionReportRequest,
    AdminSiteNoticeRequest,
    AdminMeResponse,
    GiftLinkRequest,
    GiftLinkResponse,
    SiteNoticeResponse,
    AuthProvidersResponse,
    TelegramAuthRequest,
    TrackCommentCreateRequest,
    TrackCommentsResponse,
    TrackCommentItem,
    TrackVariant,
    UserInfo,
    AttributionRequest,
)
from backend.services.admin_service import AdminService
from backend.services.attribution_service import (
    export_yandex_offline_conversions_csv,
    list_attribution_summary,
    record_conversion,
    save_user_attribution,
)
from backend.services.image_card_service import ImageCardError, ImageCardService
from backend.services.studio_image_service import StudioImageError, StudioImageService
from backend.services.art_exhibition_service import ArtExhibitionService, ExhibitionError
from backend.services.gift_service import GiftService, OCCASION_DEFAULTS
from backend.services import art_studio_gate, holiday_theme_gate
from backend.services import site_notice as site_notice_service
from backend.services.demo_claim import UNCLAIMED_HOURS
from backend.services.showcase_admin_service import ShowcaseAdminService
from backend.services.ai_producer import AiProducer
from backend.services.music_provider_service import MusicProviderService
from backend.services.audio_access_service import AudioAccessService
from backend.services.auth_service import AuthService
from backend.services.email_service import EmailService
from backend.services.telegram_auth import verify_telegram_login
from backend.services.vk_auth import VkAuthService
from backend.services.cabinet_service import CabinetService
from backend.services.consultant import ConsultantService
from backend.services import helper_desk
from backend.services.max_bot import MaxBot
from backend.services.messenger_service import MessengerService, webhook_secret
from backend.services.story_image_engine import resolve_temp_ref
from backend.services.story_max_bot import StoryMaxBot, story_webhook_secret
from backend.services.telegram_bot import TelegramBot, telegram_webhook_secret
from backend.services.story_service import verify_story_pdf_sig
from backend.services.beta_guards import BetaGuards
from backend.services.generation_quota_service import GenerationQuotaService
from backend.services.guest_service import GuestService
from backend.services.job_queue import JobQueue
from backend.services.history import HistoryService
from backend.services.music_poll_service import MusicPollService
from backend.services.rate_limit import limiter
from backend.services.storage_service import StorageService
from backend.services.voice_service import VoiceService
from backend.services.payment_service import PaymentService
from backend.services.profile_service import DisplayNameTakenError, ProfileService
from backend.services.prompt_builder import PromptBuilder
from backend.services.llm_factory import get_llm_client
from backend.settings import (
    AUTH_DEV_CODE_ENABLED,
    SMTP_HOST,
    GUEST_GENERATION_LIMIT,
    LEGACY_API_ENABLED,
    LLM_PROVIDER,
    MAX_BOT_TOKEN,
    PAYMENT_PROVIDER,
    RATE_AUTH_IP_LIMIT,
    RATE_AUTH_IP_WINDOW_SEC,
    RATE_AUTH_VERIFY_EMAIL_LIMIT,
    RATE_AUTH_VERIFY_EMAIL_WINDOW_SEC,
    RATE_AUTH_VERIFY_IP_LIMIT,
    RATE_AUTH_VERIFY_IP_WINDOW_SEC,
    RATE_GEN_IP_LIMIT,
    RATE_GEN_IP_WINDOW_SEC,
    RATE_MUSIC_IP_LIMIT,
    RATE_MUSIC_IP_WINDOW_SEC,
    ROOT_DIR,
    MUSIC_PROVIDER,
    SITE_URL,
    STORY_MAX_BOT_TOKEN,
    STORY_MAX_BOT_USERNAME,
    TELEGRAM_AUTH_ENABLED,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_BOT_USERNAME,
    UPLOADS_DIR,
    VK_APP_ID,
    VK_AUTH_ENABLED,
    YANDEX_METRIKA_ID,
)
from backend.seo_pages import SEO_PAGES, build_sitemap_xml, render_seo_page
from backend.utils.text import clean_text, truncate

producer = AiProducer()
music_provider = MusicProviderService()
history = HistoryService()
consultant = ConsultantService()
llm = get_llm_client()
prompt_builder = PromptBuilder(llm)
guest_service = GuestService()
auth_service = AuthService()
email_service = EmailService()
vk_auth_service = VkAuthService()
cabinet = CabinetService()
gift_service = GiftService()
profile_service = ProfileService()
generation_quota = GenerationQuotaService()
voice_service = VoiceService()
beta_guards = BetaGuards()
audio_access = AudioAccessService()
payment_service = PaymentService()
admin_service = AdminService()
image_cards = ImageCardService()
studio_images = StudioImageService()
art_exhibition = ArtExhibitionService()
showcase_admin = ShowcaseAdminService()
job_queue = JobQueue()
music_poll_service = MusicPollService()
messenger_service = MessengerService()
max_bot = MaxBot(auth=auth_service, messenger=messenger_service)
telegram_bot = TelegramBot(auth=auth_service, messenger=messenger_service)
story_max_bot = StoryMaxBot()
_STORY_WEBHOOK_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="story-wh")


def _subscribe_webhooks_bg() -> None:
    for label, fn in (
        ("MAX webhook", max_bot.subscribe_webhook),
        ("Telegram webhook", telegram_bot.subscribe_webhook),
        ("Story MAX webhook", story_max_bot.subscribe_webhook),
    ):
        try:
            fn()
        except Exception:
            log.exception("%s subscribe failed", label)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if not os.getenv("PYTEST_CURRENT_TEST"):
        threading.Thread(target=_subscribe_webhooks_bg, daemon=True, name="wh-sub").start()
    yield


app = FastAPI(title="SongForge", version="2.11.258", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[SITE_URL],
    allow_methods=["*"],
    allow_headers=["*"],
    allow_credentials=True,
)


def _public_hostname(request: Request) -> str:
    raw = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "")
    host = raw.split(",")[0].strip().lower()
    return host.split(":")[0]


def _www_redirect(request: Request) -> RedirectResponse | None:
    """https://www.sozdaipesnu.ru → https://sozdaipesnu.ru. Другие имена не трогаем."""
    if _public_hostname(request) != "www.sozdaipesnu.ru":
        return None
    path = request.url.path or "/"
    if not path.startswith("/"):
        path = "/" + path
    target = "https://sozdaipesnu.ru" + path
    if request.url.query:
        target += "?" + request.url.query
    code = 301 if request.method in {"GET", "HEAD"} else 308
    return RedirectResponse(url=target, status_code=code)


@app.middleware("http")
async def redirect_www_host(request: Request, call_next):
    redirected = _www_redirect(request)
    if redirected is not None:
        return redirected
    return await call_next(request)

UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
ASSETS_DIR = ROOT_DIR / "assets"
ASSETS_DIR.mkdir(parents=True, exist_ok=True)
LANDING_DIR = ROOT_DIR / "landing"
app.mount("/uploads", StaticFiles(directory=str(UPLOADS_DIR)), name="uploads")
app.mount("/assets", StaticFiles(directory=str(ASSETS_DIR)), name="assets")
if LANDING_DIR.is_dir():
    app.mount("/podarok-static", StaticFiles(directory=str(LANDING_DIR)), name="podarok_static")


def _session_cookie_kwargs() -> dict:
    secure = SITE_URL.lower().startswith("https://")
    return {
        "httponly": True,
        "samesite": "lax",
        "max_age": 60 * 60 * 24 * 30,
        "path": "/",
        "secure": secure,
    }


def _guest_cookie_kwargs() -> dict:
    return {
        "httponly": True,
        "samesite": "lax",
        "max_age": 60 * 60 * 24 * 365,
        "path": "/",
    }


def get_guest_id(
    response: Response,
    sf_guest_id: str | None = Cookie(default=None),
) -> str:
    guest_id = sf_guest_id or guest_service.new_guest_id()
    if not sf_guest_id:
        response.set_cookie(GuestService.COOKIE_NAME, guest_id, **_guest_cookie_kwargs())
    guest_service.touch(guest_id)
    return guest_id


def _music_provider_for_poll(*, task_id: str, production_id: str = "") -> str:
    if production_id:
        row = history.get_by_id(production_id)
        if row and row.get("music_provider"):
            return str(row["music_provider"])
    if task_id:
        row = history.get_by_task(task_id)
        if row and row.get("music_provider"):
            return str(row["music_provider"])
    return "apipass"


def get_optional_user(
    sf_session: str | None = Cookie(default=None),
) -> dict | None:
    return auth_service.get_user_by_session(sf_session)


def _client_ip(request: Request) -> str:
    """IP клиента: X-Real-IP только от localhost nginx (без spoof XFF снаружи)."""
    peer = request.client.host if request.client else ""
    real_ip = (request.headers.get("x-real-ip") or "").strip()
    if peer in {"127.0.0.1", "::1", "localhost"} and real_ip:
        return real_ip
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded and peer in {"127.0.0.1", "::1", "localhost"}:
        return forwarded.split(",")[0].strip()
    return peer or ""


def _rate_or_429(key: str, *, limit: int, window_sec: int, detail: str) -> None:
    if not limiter.allow(key, limit=limit, window_sec=float(window_sec)):
        raise HTTPException(status_code=429, detail=detail)


def _assert_generation_capacity(*, user: dict | None) -> None:
    user_id = user["id"] if user else ""
    beta_guards.assert_slot_available(
        count_generating=history.count_generating(),
        count_user_generating=history.count_generating_for_user(user_id)
        if user_id
        else 0,
    )


def _assert_own_voice_request(req, user: dict | None) -> None:
    """Запись своего голоса выключена. Песня идёт обычным путём."""
    return


def _assert_gen_rate(request: Request, bucket: str = "gen") -> None:
    ip = _client_ip(request) or "unknown"
    if bucket == "music":
        _rate_or_429(
            f"music:{ip}",
            limit=RATE_MUSIC_IP_LIMIT,
            window_sec=RATE_MUSIC_IP_WINDOW_SEC,
            detail="Слишком много запусков песен. Подождите минуту.",
        )
    else:
        _rate_or_429(
            f"gen:{ip}",
            limit=RATE_GEN_IP_LIMIT,
            window_sec=RATE_GEN_IP_WINDOW_SEC,
            detail="Слишком много запросов. Подождите немного.",
        )


async def require_admin_user(
    request: Request,
    user: dict | None = Depends(get_optional_user),
) -> dict:
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт на сайте")
    ip = _client_ip(request)
    try:
        admin = admin_service.resolve_admin(user, ip=ip)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not admin:
        from backend.settings import ADMIN_BOOTSTRAP_EMAILS

        email = (user.get("email") or "").strip().lower()
        if not ADMIN_BOOTSTRAP_EMAILS:
            detail = (
                "Нет прав администратора: на сервере пустой ADMIN_BOOTSTRAP_EMAILS "
                f"в ~/SongForge/.env (вы вошли как {email}). "
                "Добавьте email в .env и выполните: pm2 restart songforge"
            )
        elif email not in ADMIN_BOOTSTRAP_EMAILS:
            detail = (
                f"Нет прав администратора: вы вошли как {email}, "
                "но этого адреса нет в ADMIN_BOOTSTRAP_EMAILS на сервере. "
                "Исправьте .env и: pm2 restart songforge"
            )
        else:
            detail = (
                f"Нет прав администратора (вход: {email}). "
                "Email в .env указан — перезапустите приложение: pm2 restart songforge"
            )
        raise HTTPException(status_code=403, detail=detail)
    return {
        **user,
        "admin_id": admin["id"],
        "admin_role": admin["role"],
    }


def _user_info(user: dict) -> UserInfo:
    from backend.services.profile_service import DEFAULT_THEME, VALID_THEMES

    theme = (user.get("theme") or DEFAULT_THEME).strip().lower()
    if theme not in VALID_THEMES:
        theme = DEFAULT_THEME
    return UserInfo(
        id=user["id"],
        email=user.get("email"),
        display_name=user.get("display_name") or "",
        balance=int(user.get("balance") or 0),
        brushes=int(user.get("brushes") or 0),
        avatar_url=user.get("avatar_url"),
        nickname_confirmed=bool(int(user.get("nickname_confirmed") or 0)),
        theme=theme,
    )


def _public_track_payload(library_id: str, row) -> PublicTrackResponse:
    author = cabinet.resolve_public_author_name(row)
    title = (row["title"] or "").strip() or "Без названия"
    return PublicTrackResponse(
        id=library_id,
        title=title,
        author_name=author,
        image_url=row["image_url"] or "",
        listen_url=f"/api/explore/{library_id}/listen",
        likes=int(row["likes"] or 0),
        share_url=f"{SITE_URL}/t/{library_id}",
    )


def _assert_can_generate(
    *,
    user: dict | None,
    guest_id: str,
    story_book_id: str = "",
) -> None:
    """Проверка права на генерацию без списания нот (текст / produce)."""
    bid = (story_book_id or "").strip()
    if bid:
        if not user:
            raise ValueError(
                "Войдите в аккаунт, чтобы создать бесплатную песню к вашей сказке."
            )
        if story_max_bot.story.is_song_gift_available(bid):
            return
        raise ValueError(
            "Подарочная песня для этой сказки уже использована (1 на сказку). "
            "Обновите страницу, чтобы продолжить по обычным правилам студии."
        )
    generation_quota.resolve_mode(user=user, guest_id=guest_id)


def _begin_generation(
    *,
    user: dict | None,
    guest_id: str,
    production_id: str | None = None,
    story_book_id: str = "",
) -> tuple[str, int | None, str]:
    bid = (story_book_id or "").strip()
    if bid:
        if not user:
            raise ValueError(
                "Войдите в аккаунт, чтобы создать бесплатную песню к вашей сказке."
            )
        claim_tok = story_max_bot.story.claim_song_gift(bid)
        if not claim_tok:
            raise ValueError(
                "Подарочная песня для этой сказки уже использована или сказка не оплачена."
            )
        return "story_gift", int(user.get("balance") or 0), claim_tok
    mode = generation_quota.resolve_mode(user=user, guest_id=guest_id)
    balance = generation_quota.consume_on_start(
        mode=mode,
        user=user,
        guest_id=guest_id,
        production_id=production_id,
    )
    return mode, balance, ""


def _generation_error_message(exc: Exception) -> str:
    text = str(exc)
    if "написать текст песни" in text:
        return text
    if isinstance(exc, requests.exceptions.Timeout):
        return (
            "Студия не дождалась ответа от сервиса создания музыки. "
            "Попробуйте ещё раз через минуту."
        )
    if isinstance(exc, requests.exceptions.ConnectionError):
        return "Нет связи с сервисом создания музыки. Попробуйте позже."
    return "Не удалось создать песню. Попробуйте ещё раз."


def _refund_generation_start(
    *,
    mode: str,
    user: dict | None,
    guest_id: str,
    paid_user_id: str | None,
    story_book_id: str = "",
    story_claim_token: str = "",
) -> None:
    if mode == "story_gift" and story_book_id:
        story_max_bot.story.release_song_gift(
            story_book_id, claim_token=story_claim_token
        )
    elif mode == "trial":
        generation_quota.refund_trial_start(user=user, guest_id=guest_id)
    elif paid_user_id:
        generation_quota.refund_paid_start(user_id=paid_user_id)


def _generation_flags(production_id: str) -> tuple[bool, bool]:
    row = history.get_by_id(production_id) if production_id else None
    if not row:
        return False, False
    prepaid = bool(row.get("note_charged")) or bool(
        (row.get("story_book_id") or "").strip()
    )
    return bool(row.get("purchased")), prepaid


def _generation_flags_after_success(production_id: str) -> tuple[bool, bool]:
    """После успешной музыки: prepaid → фонотека без повторного списания."""
    if production_id:
        cabinet.complete_prepaid_generation(production_id)
    return _generation_flags(production_id)


@app.get("/robots.txt", response_class=PlainTextResponse)
async def robots_txt():
    base = SITE_URL.rstrip("/")
    return PlainTextResponse(
        "\n".join(
            [
                "User-agent: *",
                "Allow: /",
                "Disallow: /admin",
                "Disallow: /api/",
                f"Sitemap: {base}/sitemap.xml",
                "",
            ]
        )
    )


@app.api_route("/sitemap.xml", methods=["GET", "HEAD"])
async def sitemap_xml():
    body = await run_in_threadpool(build_sitemap_xml, SITE_URL)
    return Response(content=body, media_type="application/xml")


async def _render_seo_occasion(request: Request):
    slug = request.url.path.strip("/")
    if slug not in SEO_PAGES:
        raise HTTPException(status_code=404, detail="Страница не найдена")
    html = await run_in_threadpool(
        render_seo_page,
        slug,
        site_url=SITE_URL,
        yandex_metrika_id=YANDEX_METRIKA_ID,
    )
    headers = {"Cache-Control": "public, max-age=300"}
    if request.method == "HEAD":
        return Response(
            content=b"",
            media_type="text/html; charset=utf-8",
            headers={**headers, "Content-Length": str(len(html.encode("utf-8")))},
        )
    return HTMLResponse(content=html, headers=headers)


for _seo_slug in SEO_PAGES:
    app.add_api_route(
        f"/{_seo_slug}",
        _render_seo_occasion,
        methods=["GET", "HEAD"],
        response_class=HTMLResponse,
        include_in_schema=False,
    )


@app.get("/googleb1701eb0e8593baa.html", response_class=PlainTextResponse)
async def google_site_verification():
    path = ROOT_DIR / "googleb1701eb0e8593baa.html"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return PlainTextResponse(path.read_text(encoding="utf-8"))


@app.get("/yandex_1c8e66e473ae4245.html")
async def yandex_site_verification():
    path = ROOT_DIR / "yandex_1c8e66e473ae4245.html"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(path, media_type="text/html; charset=utf-8")


@app.api_route("/", methods=["GET", "HEAD"])
async def get_index():
    return FileResponse(ROOT_DIR / "index.html")


@app.api_route("/podarok", methods=["GET", "HEAD"])
@app.api_route("/podarok/", methods=["GET", "HEAD"])
async def get_podarok_mirror(request: Request):
    """Зеркало промо-лендинга на основном домене 2-го уровня для рекламных систем."""
    path = LANDING_DIR / "index.html"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Landing not found")
    raw = path.read_text(encoding="utf-8")
    html = raw.replace("<head>", '<head>\n<base href="/podarok-static/">', 1)
    headers = {"Cache-Control": "no-store, no-cache, must-revalidate"}
    if request.method == "HEAD":
        return Response(
            content=b"",
            media_type="text/html; charset=utf-8",
            headers={**headers, "Content-Length": str(len(html.encode("utf-8")))},
        )
    return HTMLResponse(content=html, headers=headers)


@app.get("/admin")
async def get_admin_page():
    """Отдельная админ-панель. Не ссылаемся с главной — URL только для команды."""
    path = ROOT_DIR / "admin.html"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(path)


@app.get("/legal/terms", response_class=HTMLResponse)
async def legal_terms(bot: str = ""):
    from backend.legal_pages import render_legal_page

    return HTMLResponse(render_legal_page("terms", bot=bot))


@app.get("/legal/privacy", response_class=HTMLResponse)
async def legal_privacy(bot: str = ""):
    from backend.legal_pages import render_legal_page

    return HTMLResponse(render_legal_page("privacy", bot=bot))


@app.get("/legal/offer", response_class=HTMLResponse)
async def legal_offer(bot: str = ""):
    from backend.legal_pages import render_legal_page

    return HTMLResponse(render_legal_page("offer", bot=bot))


@app.get("/legal/consent", response_class=HTMLResponse)
async def legal_consent(bot: str = ""):
    from backend.legal_pages import render_legal_page

    return HTMLResponse(render_legal_page("consent", bot=bot))


@app.api_route("/otkrytka", methods=["GET", "HEAD"])
async def otkrytka_page():
    """Своя страница открытки. В студии на неё ссылки нет."""
    path = ROOT_DIR / "otkrytka.html"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(path)


@app.get("/api/otkrytka")
def otkrytka_status(user: dict | None = Depends(get_optional_user)):
    return image_cards.status_for(user)


@app.post("/api/otkrytka")
def otkrytka_create(
    req: PostcardDrawRequest,
    request: Request,
    user: dict | None = Depends(get_optional_user),
):
    who = user["id"] if user else (_client_ip(request) or "unknown")
    _rate_or_429(
        f"card:{who}",
        limit=6,
        window_sec=60,
        detail="Слишком часто. Подождите минуту.",
    )
    try:
        return image_cards.draw(user=user, prompt=req.prompt)
    except ImageCardError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


def _parse_bool_form(value: str) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on", "да"}


def _user_art_enabled(user: dict | None) -> bool:
    is_admin = admin_service.is_admin_account(user) if user else False
    return art_studio_gate.can_access_art(is_admin=is_admin)


def _assert_art_access(user: dict | None) -> None:
    if not _user_art_enabled(user):
        raise HTTPException(
            status_code=403,
            detail="Арт-студия сейчас в закрытом режиме тестирования.",
        )


@app.get("/api/images/config")
def studio_images_config(
    generation_id: str = "",
    user: dict | None = Depends(get_optional_user),
):
    enabled = _user_art_enabled(user)
    data = studio_images.config_for(user)
    data["enabled"] = enabled
    data["free_cover_eligible"] = (
        studio_images.free_cover_eligible(str(user["id"]), generation_id)
        if enabled and user and generation_id.strip()
        else False
    )
    return data


@app.get("/api/images")
def studio_images_list(user: dict | None = Depends(get_optional_user)):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    _assert_art_access(user)
    return {"items": studio_images.list_images(str(user["id"]))}


@app.post("/api/images/exchange")
def studio_images_exchange(
    req: ExchangeBrushesRequest,
    request: Request,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    _assert_art_access(user)
    _rate_or_429(
        f"brushes-exchange:{user['id']}",
        limit=12,
        window_sec=60,
        detail="Слишком много обменов подряд. Подождите минуту.",
    )
    try:
        return studio_images.exchange_notes_to_brushes(
            user_id=str(user["id"]), notes=req.notes
        )
    except StudioImageError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


@app.post("/api/images/generate")
async def studio_images_generate(
    request: Request,
    prompt: str = Form(""),
    kind: str = Form("general"),
    tier_id: str = Form("standard_1k"),
    aspect_ratio: str = Form("1:1"),
    output_format: str = Form("original"),
    template_id: str = Form(""),
    card_text: str = Form(""),
    generation_id: str = Form(""),
    apply_to_track: str = Form("true"),
    reference_consent: str = Form("false"),
    enhance: str = Form("true"),
    references: list[UploadFile] = File(default=[]),
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    _assert_art_access(user)
    _rate_or_429(
        f"studio-image:{user['id']}",
        limit=10,
        window_sec=60,
        detail="Слишком много запросов на генерацию изображений. Подождите минуту.",
    )
    if len(references) > 5:
        raise HTTPException(status_code=400, detail="Можно приложить не более 5 фото")

    ref_payloads: list[tuple[str, bytes]] = []
    max_ref = 5 * 1024 * 1024
    max_total_ref = 15 * 1024 * 1024
    total_ref_bytes = 0
    for upload in references:
        chunk = await upload.read(max_ref + 1)
        if len(chunk) > max_ref:
            raise HTTPException(
                status_code=400,
                detail="Размер каждого фото-референса — не более 5 МБ",
            )
        if chunk:
            total_ref_bytes += len(chunk)
            if total_ref_bytes > max_total_ref:
                raise HTTPException(
                    status_code=400,
                    detail="Суммарный размер приложенных фото — не более 15 МБ",
                )
            ref_payloads.append((upload.filename or "reference.png", chunk))

    try:
        return await run_in_threadpool(
            studio_images.generate,
            user_id=str(user["id"]),
            prompt=prompt,
            kind=kind,
            tier_id=tier_id,
            aspect_ratio=aspect_ratio,
            output_format=output_format,
            template_id=template_id,
            card_text=card_text,
            generation_id=generation_id,
            apply_to_track=_parse_bool_form(apply_to_track),
            reference_files=ref_payloads,
            reference_consent=_parse_bool_form(reference_consent),
            enhance=_parse_bool_form(enhance),
        )
    except StudioImageError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


@app.get("/api/images/{image_id}")
def studio_images_get(
    image_id: str,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    _assert_art_access(user)
    try:
        return {
            "image": studio_images.get_image(
                user_id=str(user["id"]), image_id=image_id
            )
        }
    except StudioImageError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


@app.get("/api/images/{image_id}/download")
def studio_images_download(
    image_id: str,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    _assert_art_access(user)
    try:
        data, ctype, fname = studio_images.download_payload(
            user_id=str(user["id"]), image_id=image_id
        )
    except StudioImageError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    return Response(
        content=data,
        media_type=ctype,
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "private, max-age=3600",
        },
    )


@app.post("/api/images/{image_id}/apply-cover")
def studio_images_apply_cover(
    image_id: str,
    req: ApplyCoverRequest,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    _assert_art_access(user)
    try:
        return studio_images.apply_cover_to_track(
            user_id=str(user["id"]),
            image_id=image_id,
            generation_id=req.generation_id,
            variant=req.variant,
        )
    except StudioImageError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


@app.delete("/api/images/{image_id}")
def studio_images_delete(
    image_id: str,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    _assert_art_access(user)
    try:
        return studio_images.delete_image(
            user_id=str(user["id"]), image_id=image_id
        )
    except StudioImageError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


@app.get("/api/art-exhibition", response_model=list[ArtExhibitionItem])
async def get_art_exhibition(
    category: str = "all",
    sort: str = "featured",
    limit: int = 180,
    user: dict | None = Depends(get_optional_user),
):
    user_id = str(user["id"]) if user else None
    return await run_in_threadpool(
        art_exhibition.list_public,
        category=category,
        sort=sort,
        limit=limit,
        user_id=user_id,
    )


@app.post("/api/images/{image_id}/publish-exhibition")
async def publish_image_to_exhibition(
    image_id: str,
    req: ArtExhibitionPublishRequest,
    request: Request,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    _assert_art_access(user)
    _rate_or_429(
        f"exhibition-pub:{user['id']}",
        limit=10,
        window_sec=60,
        detail="Слишком много публикаций на выставку. Подождите минуту.",
    )
    try:
        return await run_in_threadpool(
            art_exhibition.publish_user_image,
            user_id=str(user["id"]),
            image_id=image_id,
            title=req.title,
            author_name=req.author_name,
            consent_accepted=bool(req.consent_accepted),
            client_ip=_client_ip(request),
        )
    except ExhibitionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


@app.delete("/api/images/{image_id}/unpublish-exhibition")
def unpublish_image_from_exhibition(
    image_id: str,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    _assert_art_access(user)
    try:
        return art_exhibition.unpublish_user_image(
            user_id=str(user["id"]),
            image_id=image_id,
        )
    except ExhibitionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


@app.post("/api/art-exhibition/{item_id}/like", response_model=ArtExhibitionLikeResponse)
def like_art_exhibition_item(
    item_id: str,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Лайки могут ставить только зарегистрированные пользователи",
        )
    try:
        return art_exhibition.like_item(user_id=str(user["id"]), item_id=item_id)
    except ExhibitionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


@app.delete("/api/art-exhibition/{item_id}/like", response_model=ArtExhibitionLikeResponse)
def unlike_art_exhibition_item(
    item_id: str,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Лайки могут ставить только зарегистрированные пользователи",
        )
    try:
        return art_exhibition.unlike_item(user_id=str(user["id"]), item_id=item_id)
    except ExhibitionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


@app.post("/api/art-exhibition/{item_id}/report")
def report_art_exhibition_item(
    item_id: str,
    req: ArtExhibitionReportRequest,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт, чтобы отправить жалобу")
    _rate_or_429(
        f"exhibition-rep:{user['id']}",
        limit=10,
        window_sec=300,
        detail="Слишком много жалоб за короткое время.",
    )
    try:
        return art_exhibition.report_item(
            user_id=str(user["id"]),
            item_id=item_id,
            reason=req.reason,
        )
    except ExhibitionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


def _public_site_base(request: Request) -> str:
    """Домен из запроса (https://sozdaipesnu.ru), иначе SITE_URL из .env."""
    try:
        host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").strip()
        proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
        if host and "localhost" not in host and not host.startswith("127."):
            # не светим внутренний :8000 в OG, если снаружи https-домен
            if host.endswith(":8000") and "sozdaipesnu" not in host:
                pass
            else:
                if "sozdaipesnu.ru" in host or host.replace(".", "").replace(":", "").isalnum():
                    # предпочитаем https для публичного домена
                    if "sozdaipesnu.ru" in host:
                        return f"https://{host.split(':')[0]}"
                    return f"{proto}://{host}".rstrip("/")
    except Exception:
        pass
    return (SITE_URL or "").rstrip("/") or str(request.base_url).rstrip("/")


@app.api_route("/t/{library_id}", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def track_share_page(library_id: str, request: Request):
    """Публичная карточка трека: обложка, плеер, OG-превью. Без скачивания."""
    from backend.share_page import (
        is_link_preview_bot,
        render_share_bot_page,
        render_share_track_page,
    )

    row = cabinet.get_published_library_item(library_id)
    if not row:
        raise HTTPException(status_code=404, detail="Трек не найден или снят с публикации")
    author = cabinet.resolve_public_author_name(row)
    title = (row["title"] or "").strip() or "Без названия"
    base = _public_site_base(request)
    cover = (row["image_url"] or "").strip()
    bot = is_link_preview_bot(request.headers.get("user-agent"))

    # Прогрев og.jpg на диск (только GET) — бот Telegram часто ходит сразу за картинкой.
    if request.method == "GET":
        try:
            from backend.og_image import ensure_og_jpeg_file

            fallback = ROOT_DIR / "assets" / "logo_new.png"
            if not fallback.is_file():
                fallback = ROOT_DIR / "assets" / "apple-touch-icon.png"
            og_dir = UPLOADS_DIR / "og"
            await run_in_threadpool(
                ensure_og_jpeg_file,
                library_id=library_id,
                cover_url=cover,
                cache_dir=og_dir,
                fallback_path=fallback if fallback.is_file() else None,
            )
        except Exception as exc:
            log.warning("og warm-up failed for %s: %s", library_id, exc)

    if bot:
        html = render_share_bot_page(
            site_url=base,
            library_id=library_id,
            title=title,
            author_name=author,
            image_url=cover,
        )
    else:
        html = render_share_track_page(
            site_url=base,
            library_id=library_id,
            title=title,
            author_name=author,
            image_url=cover,
            likes=int(row["likes"] or 0),
        )
    headers = {
        "Cache-Control": "public, max-age=60" if bot else "public, max-age=300",
        "X-Content-Type-Options": "nosniff",
    }
    if request.method == "HEAD":
        raw = html.encode("utf-8")
        return Response(
            content=b"",
            media_type="text/html; charset=utf-8",
            headers={**headers, "Content-Length": str(len(raw))},
        )
    return HTMLResponse(content=html, headers=headers)


def _gift_track_or_404(gift_id: str):
    gift = gift_service.get_by_id(gift_id)
    if not gift:
        raise HTTPException(status_code=404, detail="Подарок не найден")
    row = cabinet.get_library_item_by_id(gift["library_id"])
    if not row:
        raise HTTPException(status_code=404, detail="Песня больше недоступна")
    return gift, row


@app.api_route("/g/{gift_id}", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def gift_share_page(gift_id: str, request: Request):
    from backend.gift_page import render_gift_bot_page, render_gift_page
    from backend.share_page import is_link_preview_bot

    gift, row = _gift_track_or_404(gift_id)
    title = (row["title"] or "").strip() or "Песня"
    cover = (row["image_url"] or "").strip()
    base = _public_site_base(request)
    bot = is_link_preview_bot(request.headers.get("user-agent"))
    from backend.og_image import gift_og_version

    og_v = gift_og_version(
        occasion=gift["occasion"],
        to_line=gift["to_line"],
        from_line=gift["from_line"],
        title=title,
    )
    og_image = f"{base}/g/{gift_id}/og.jpg?v={og_v}"
    if request.method == "GET":
        try:
            from backend.og_image import ensure_gift_og_jpeg_file

            fallback = ROOT_DIR / "assets" / "logo_new.png"
            if not fallback.is_file():
                fallback = ROOT_DIR / "assets" / "apple-touch-icon.png"
            await run_in_threadpool(
                ensure_gift_og_jpeg_file,
                gift_id=gift_id,
                occasion=gift["occasion"],
                to_line=gift["to_line"],
                from_line=gift["from_line"],
                title=title,
                cover_url=cover,
                cache_dir=UPLOADS_DIR / "og",
                fallback_path=fallback if fallback.is_file() else None,
            )
        except Exception as exc:
            log.warning("gift og warm-up failed for %s: %s", gift_id, exc)
    if bot:
        html = render_gift_bot_page(
            site_url=base,
            gift_id=gift_id,
            title=title,
            to_line=gift["to_line"],
            dedication=gift["dedication"],
            image_url=cover,
            og_image=og_image,
        )
    else:
        html = render_gift_page(
            site_url=base,
            gift_id=gift_id,
            title=title,
            to_line=gift["to_line"],
            from_line=gift["from_line"],
            dedication=gift["dedication"],
            occasion=gift["occasion"],
            image_url=cover,
            og_image=og_image,
        )
    headers = {
        "Cache-Control": "public, max-age=60" if bot else "public, max-age=120",
        "X-Content-Type-Options": "nosniff",
    }
    if request.method == "HEAD":
        raw = html.encode("utf-8")
        return Response(
            content=b"",
            media_type="text/html; charset=utf-8",
            headers={**headers, "Content-Length": str(len(raw))},
        )
    return HTMLResponse(content=html, headers=headers)


@app.api_route("/g/{gift_id}/og.jpg", methods=["GET", "HEAD"])
async def gift_og_jpeg(gift_id: str):
    from backend.og_image import ensure_gift_og_jpeg_file

    gift, row = _gift_track_or_404(gift_id)
    fallback = ROOT_DIR / "assets" / "logo_new.png"
    if not fallback.is_file():
        fallback = ROOT_DIR / "assets" / "apple-touch-icon.png"
    path = await run_in_threadpool(
        ensure_gift_og_jpeg_file,
        gift_id=gift_id,
        occasion=gift["occasion"],
        to_line=gift["to_line"],
        from_line=gift["from_line"],
        title=(row["title"] or "").strip() or "Песня",
        cover_url=(row["image_url"] or "").strip(),
        cache_dir=UPLOADS_DIR / "og",
        fallback_path=fallback if fallback.is_file() else None,
    )
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="Нет обложки")
    return FileResponse(path, media_type="image/jpeg")


@app.get("/api/gift/{gift_id}/listen")
async def listen_gift_track(gift_id: str, request: Request):
    gift, row = _gift_track_or_404(gift_id)
    if not row["audio_url"]:
        raise HTTPException(status_code=404, detail="Аудио не найдено")
    await run_in_threadpool(_pull_song_copy, row["generation_id"] or "")
    row = cabinet.get_library_item_by_id(gift["library_id"])
    if not row or not row["audio_url"]:
        raise HTTPException(status_code=404, detail="Аудио не найдено")
    return audio_access.stream_playback(
        row["audio_url"],
        range_header=request.headers.get("range"),
    )


@app.get("/api/gift/occasions")
async def gift_occasions():
    return [
        {"id": key, "to": val["to"]}
        for key, val in OCCASION_DEFAULTS.items()
    ]


@app.get("/api/library/{library_id}/gift", response_model=GiftLinkResponse)
async def get_library_gift(
    library_id: str,
    request: Request,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    row = cabinet.get_library_item(user_id=user["id"], library_id=library_id)
    if not row:
        raise HTTPException(status_code=404, detail="Трек не найден в фонотеке")
    gift = gift_service.get_for_library(user_id=user["id"], library_id=library_id)
    if not gift:
        raise HTTPException(status_code=404, detail="Ссылки ещё нет")
    base = _public_site_base(request)
    return GiftLinkResponse(
        id=gift["id"],
        url=f"{base}/g/{gift['id']}",
        occasion=gift["occasion"],
        to_line=gift["to_line"],
        from_line=gift["from_line"],
        dedication=gift["dedication"],
    )


@app.post("/api/library/{library_id}/gift", response_model=GiftLinkResponse)
async def save_library_gift(
    library_id: str,
    req: GiftLinkRequest,
    request: Request,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    row = cabinet.get_library_item(user_id=user["id"], library_id=library_id)
    if not row:
        raise HTTPException(status_code=404, detail="Трек не найден в фонотеке")
    gift = gift_service.upsert(
        user_id=user["id"],
        library_id=library_id,
        occasion=req.occasion,
        to_line=req.to_line,
        from_line=req.from_line or (user.get("display_name") or ""),
    )
    base = _public_site_base(request)
    return GiftLinkResponse(
        id=gift["id"],
        url=f"{base}/g/{gift['id']}",
        occasion=gift["occasion"],
        to_line=gift["to_line"],
        from_line=gift["from_line"],
        dedication=gift["dedication"],
    )


@app.get("/api/explore/{library_id}/cover")
async def explore_track_cover(library_id: str):
    """Сырая обложка (прокси). Для превью TG предпочтительнее /t/{id}/og.jpg."""
    row = cabinet.get_published_library_item(library_id)
    fallback = ROOT_DIR / "assets" / "apple-touch-icon.png"
    if not fallback.is_file():
        fallback = ROOT_DIR / "SongForgeLogo.png"

    def _fallback() -> FileResponse:
        if fallback.is_file():
            return FileResponse(fallback, media_type="image/png")
        raise HTTPException(status_code=404, detail="Нет обложки")

    if not row:
        return _fallback()
    src = (row["image_url"] or "").strip()
    if not src:
        return _fallback()

    def _fetch():
        try:
            resp = requests.get(
                src,
                timeout=20,
                headers={
                    "User-Agent": "SongForgeCoverBot/1.0",
                    "Accept": "image/*,*/*",
                },
            )
            if resp.status_code >= 400 or not resp.content:
                return None
            ctype = (resp.headers.get("content-type") or "image/jpeg").split(";")[0].strip()
            if not ctype.startswith("image/"):
                ctype = "image/jpeg"
            body = resp.content
            if len(body) > 4_500_000:
                return None
            return body, ctype
        except requests.RequestException:
            return None

    result = await run_in_threadpool(_fetch)
    if not result:
        return _fallback()
    body, ctype = result
    return Response(
        content=body,
        media_type=ctype,
        headers={
            "Cache-Control": "public, max-age=86400",
            "Content-Disposition": "inline",
        },
    )


@app.api_route("/t/{library_id}/og.jpg", methods=["GET", "HEAD"])
async def track_share_og_image(library_id: str):
    """Карточка 1200×630 JPEG для Telegram/WhatsApp (URL с .jpg).

    FileResponse + кэш на диске: корректный HEAD (боты) и быстрый повторный GET.
    """
    from backend.og_image import ensure_og_jpeg_file

    row = cabinet.get_published_library_item(library_id)
    if not row:
        raise HTTPException(status_code=404, detail="Трек не найден или снят с публикации")
    fallback = ROOT_DIR / "assets" / "logo_new.png"
    if not fallback.is_file():
        fallback = ROOT_DIR / "assets" / "apple-touch-icon.png"
    og_dir = UPLOADS_DIR / "og"

    def _ensure() -> Path:
        return ensure_og_jpeg_file(
            library_id=library_id,
            cover_url=(row["image_url"] or "").strip(),
            cache_dir=og_dir,
            fallback_path=fallback if fallback.is_file() else None,
        )

    try:
        path = await run_in_threadpool(_ensure)
    except Exception as exc:
        log.warning("og.jpg build failed for %s: %s", library_id, exc)
        raise HTTPException(status_code=500, detail="Не удалось собрать превью") from exc
    # Без filename/Content-Disposition: TG иногда не строит карточку, если
    # картинка отдаётся «как вложение».
    return FileResponse(
        path,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "public, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.api_route("/SongForgeLogo.png", methods=["GET", "HEAD"])
async def get_logo():
    path = ROOT_DIR / "SongForgeLogo.png"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Logo not found")
    return FileResponse(path, media_type="image/png")


@app.get("/api/health")
async def health():
    return {
        "ok": True,
        "service": "SongForge",
        "version": app.version,
        "max_bot": bool(MAX_BOT_TOKEN),
        "telegram_bot": bool(TELEGRAM_BOT_TOKEN),
        "redis": job_queue.ping(),
        "s3": StorageService().enabled(),
        "generating": history.count_generating(),
        "music_provider": MUSIC_PROVIDER,
        "music_providers": music_provider.configured_providers(),
        "llm_provider": LLM_PROVIDER,
    }


@app.get("/api/site-notice", response_model=SiteNoticeResponse)
async def public_site_notice():
    return SiteNoticeResponse(**site_notice_service.get_notice())


@app.post("/api/webhooks/sunoapi")
async def sunoapi_webhook(_payload: dict | None = None):
    """Заглушка для callBackUrl sunoapi.org — статус опрашиваем через poll."""
    return {"ok": True}


@app.post("/api/webhooks/max")
async def max_webhook(request: Request):
    if not MAX_BOT_TOKEN:
        raise HTTPException(status_code=503, detail="MAX bot is not configured")
    secret = webhook_secret()
    incoming = (request.headers.get("x-max-bot-api-secret") or "").strip()
    if not secret or not incoming or not hmac.compare_digest(incoming, secret):
        raise HTTPException(status_code=403, detail="Forbidden")
    try:
        payload = await request.json()
    except Exception:
        payload = None
    try:
        await run_in_threadpool(max_bot.handle_payload, payload)
    except Exception:
        log.exception("MAX webhook handler failed")
    return {"ok": True}


@app.post("/api/webhooks/telegram")
async def telegram_webhook(request: Request):
    if not TELEGRAM_BOT_TOKEN:
        raise HTTPException(status_code=503, detail="Telegram bot is not configured")
    secret = telegram_webhook_secret()
    incoming = (request.headers.get("x-telegram-bot-api-secret-token") or "").strip()
    if not secret or not incoming or not hmac.compare_digest(incoming, secret):
        raise HTTPException(status_code=403, detail="Forbidden")
    try:
        payload = await request.json()
    except Exception:
        payload = None
    try:
        await run_in_threadpool(telegram_bot.handle_payload, payload)
    except Exception:
        log.exception("Telegram webhook handler failed")
    return {"ok": True}


def _dispatch_story_webhook(payload: dict | list | None) -> None:
    try:
        story_max_bot.handle_payload(payload)
    except Exception:
        log.exception("Story MAX webhook handler failed")


@app.post("/api/webhooks/max-story")
async def max_story_webhook(request: Request):
    if not STORY_MAX_BOT_TOKEN:
        raise HTTPException(status_code=503, detail="Story MAX bot is not configured")
    secret = story_webhook_secret()
    incoming = (request.headers.get("x-max-bot-api-secret") or "").strip()
    if not secret or not incoming or not hmac.compare_digest(incoming, secret):
        raise HTTPException(status_code=403, detail="Forbidden")
    try:
        payload = await request.json()
    except Exception:
        payload = None
    if os.getenv("PYTEST_CURRENT_TEST"):
        await run_in_threadpool(_dispatch_story_webhook, payload)
    else:
        _STORY_WEBHOOK_POOL.submit(_dispatch_story_webhook, payload)
    return {"ok": True}


@app.get("/api/story-ref/{token}")
async def get_story_temp_ref(token: str):
    path = resolve_temp_ref(token)
    if not path:
        raise HTTPException(status_code=404, detail="Reference expired")
    ext = path.suffix.lower()
    media = "image/png" if ext == ".png" else "image/jpeg"
    return FileResponse(
        path,
        media_type=media,
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/story-pdf/{book_id}/{format_id}")
async def download_story_pdf(book_id: str, format_id: str, sig: str = ""):
    if not verify_story_pdf_sig(book_id, format_id, sig):
        raise HTTPException(status_code=403, detail="Invalid signature")
    book = story_max_bot.story.get_book(book_id)
    if not book or str(book.get("status") or "") != "done":
        raise HTTPException(status_code=404, detail="Book not found")
    try:
        pdf_path, filename = await run_in_threadpool(
            story_max_bot.story.ensure_pdf_for_format,
            book_id=book_id,
            format_id=format_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return FileResponse(
        pdf_path,
        media_type="application/pdf",
        filename=filename,
        headers={"Cache-Control": "private, no-store"},
    )


@app.get("/api/story-song-preset/{story_id}")
async def get_story_song_preset(story_id: str):
    preset = story_max_bot.story.get_public_song_preset(story_id)
    if not preset:
        raise HTTPException(status_code=404, detail="Story preset not found")
    return preset


@app.get("/story-paid", response_class=HTMLResponse)
async def story_paid_page(status: str = "success"):
    bot_handle = (STORY_MAX_BOT_USERNAME or "id720401732483_1_bot").lstrip("@")
    bot_url = f"https://max.ru/{bot_handle}"
    is_fail = (status or "").strip().lower() == "failed"
    heading = "Оплата не завершена" if is_fail else "Сказка уже рисуется!"
    note = (
        "Платёж не был завершён. Вы можете вернуться в чат бота и попробовать оплату ещё раз."
        if is_fail
        else "Оплата прошла успешно. Вернитесь в чат «Сказка по фото | Создай Свою Сказку» — все 10 иллюстраций и 3 формата PDF придут прямо туда через пару минут."
    )
    return HTMLResponse(
        f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{heading} — СоздайСвоюСказку</title>
<style>body{{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#0e0c18;color:#f5f2ff;font-family:system-ui,-apple-system,sans-serif;padding:24px}}
.card{{max-width:460px;background:#191529;border:1px solid rgba(250,204,21,.28);border-radius:20px;padding:28px;text-align:center;box-shadow:0 20px 50px rgba(0,0,0,.45)}}
h1{{margin:0 0 12px;font-size:24px;color:#facc15}}p{{margin:0 0 22px;line-height:1.55;color:#d8d2ea;font-size:15px}}
a.btn{{display:inline-block;padding:13px 24px;border-radius:12px;background:linear-gradient(135deg,#f59e0b,#facc15);color:#14101f;font-weight:700;text-decoration:none;font-size:15px}}</style></head>
<body><main class="card"><h1>{heading}</h1><p>{note}</p>
<a class="btn" href="{bot_url}">Вернуться в чат бота</a></main></body></html>"""
    )


@app.get("/api/admin/me", response_model=AdminMeResponse)
async def admin_me(admin_user: dict = Depends(require_admin_user)):
    role = admin_user["admin_role"]
    return AdminMeResponse(
        role=role,
        permissions=admin_service.list_permissions(role),
        email=admin_user.get("email"),
        display_name=admin_user.get("display_name") or "",
    )


@app.get("/api/admin/dashboard", response_model=AdminDashboardResponse)
async def admin_dashboard(admin_user: dict = Depends(require_admin_user)):
    try:
        admin_service.assert_permission(admin_user["admin_role"], "dashboard:read")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return AdminDashboardResponse(**admin_service.get_dashboard())


@app.get("/api/admin/site-notice", response_model=SiteNoticeResponse)
async def admin_get_site_notice(admin_user: dict = Depends(require_admin_user)):
    try:
        admin_service.assert_permission(admin_user["admin_role"], "dashboard:read")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return SiteNoticeResponse(**site_notice_service.get_notice())


@app.post("/api/admin/site-notice", response_model=SiteNoticeResponse)
async def admin_set_site_notice(
    req: AdminSiteNoticeRequest,
    admin_user: dict = Depends(require_admin_user),
):
    role = admin_user.get("admin_role") or ""
    if role not in {"super_admin", "admin"}:
        raise HTTPException(status_code=403, detail="Недостаточно прав")
    notice = site_notice_service.set_notice(
        on=req.on,
        title=req.title,
        text=req.text,
    )
    log.info("Site notice %s by %s", "on" if notice["on"] else "off", role)
    return SiteNoticeResponse(**notice)


@app.get("/api/admin/art-studio", response_model=ArtStudioModeResponse)
async def admin_get_art_studio(admin_user: dict = Depends(require_admin_user)):
    try:
        admin_service.assert_permission(admin_user["admin_role"], "dashboard:read")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return ArtStudioModeResponse(mode=art_studio_gate.get_art_mode())


@app.post("/api/admin/art-studio", response_model=ArtStudioModeResponse)
async def admin_set_art_studio(
    req: AdminArtStudioRequest,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    role = admin_user.get("admin_role") or ""
    if role not in {"super_admin", "admin"}:
        raise HTTPException(status_code=403, detail="Недостаточно прав")
    try:
        mode = art_studio_gate.set_art_mode(req.mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    log.info("Art studio mode=%s by %s", mode, role)
    return ArtStudioModeResponse(mode=mode)


@app.get("/api/admin/art-exhibition")
async def admin_list_art_exhibition(
    status: str = "all",
    limit: int = 100,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        admin_service.assert_permission(admin_user["admin_role"], "moderation:write")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    items = await run_in_threadpool(
        art_exhibition.admin_list, status_filter=status, limit=limit
    )
    return {"items": items}


@app.post("/api/admin/art-exhibition/{item_id}/moderate")
async def admin_moderate_art_exhibition(
    item_id: str,
    req: ArtExhibitionModerateRequest,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        admin_service.assert_permission(admin_user["admin_role"], "moderation:write")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    try:
        result = art_exhibition.admin_moderate(
            item_id=item_id, action=req.action, reason=req.reason
        )
    except ExhibitionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    _log_showcase_action(
        admin_user=admin_user,
        request=request,
        action=f"art_exhibition.{req.action}",
        target_type="art_exhibition",
        target_id=item_id,
        details={"reason": req.reason or ""},
    )
    return result


@app.patch("/api/admin/art-exhibition/{item_id}")
async def admin_update_art_exhibition(
    item_id: str,
    req: ArtExhibitionAdminUpdateRequest,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        admin_service.assert_permission(admin_user["admin_role"], "moderation:write")
        result = art_exhibition.admin_update_item(
            item_id=item_id, title=req.title, author_name=req.author_name
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ExhibitionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    _log_showcase_action(
        admin_user=admin_user,
        request=request,
        action="art_exhibition.update",
        target_type="art_exhibition",
        target_id=item_id,
        details={"title": result["title"], "author_name": result["author_name"]},
    )
    return result


@app.post("/api/admin/art-exhibition/{item_id}/likes")
async def admin_boost_art_exhibition_likes(
    item_id: str,
    req: ArtExhibitionBoostLikesRequest,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        admin_service.assert_permission(admin_user["admin_role"], "showcase:write")
        result = art_exhibition.admin_boost_likes(item_id=item_id, count=req.count)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ExhibitionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    _log_showcase_action(
        admin_user=admin_user,
        request=request,
        action="art_exhibition.likes",
        target_type="art_exhibition",
        target_id=item_id,
        details={"likes": result["likes"]},
    )
    return result


@app.post("/api/admin/art-exhibition/create")
async def admin_create_art_exhibition(
    request: Request,
    title: str = Form(""),
    author_name: str = Form("Мастерская"),
    kind: str = Form("gift_card"),
    template_id: str = Form("card_new_year"),
    aspect_ratio: str = Form("3:4"),
    prompt: str = Form(""),
    card_text: str = Form(""),
    suggest_photo: str = Form("false"),
    generate_via_souz: str = Form("false"),
    file: UploadFile | None = File(default=None),
    admin_user: dict = Depends(require_admin_user),
):
    try:
        admin_service.assert_permission(admin_user["admin_role"], "showcase:write")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    file_bytes: bytes | None = None
    if file is not None:
        chunk = await file.read(12 * 1024 * 1024)
        if chunk:
            file_bytes = chunk
    try:
        item = await run_in_threadpool(
            art_exhibition.admin_create_item,
            title=title,
            author_name=author_name,
            kind=kind,
            template_id=template_id,
            aspect_ratio=aspect_ratio,
            prompt=prompt,
            card_text=card_text,
            suggest_photo=_parse_bool_form(suggest_photo),
            file_bytes=file_bytes,
            generate_via_souz=_parse_bool_form(generate_via_souz),
        )
    except ExhibitionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    _log_showcase_action(
        admin_user=admin_user,
        request=request,
        action="art_exhibition.create",
        target_type="art_exhibition",
        target_id=item["id"],
        details={"title": item["title"]},
    )
    return {"success": True, "item": item}


@app.post("/api/admin/art-exhibition/seed-masterpieces")
async def admin_seed_art_exhibition_masterpieces(
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        admin_service.assert_permission(admin_user["admin_role"], "showcase:write")
        res = await run_in_threadpool(art_exhibition.seed_masterpieces_via_souz)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ExhibitionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    _log_showcase_action(
        admin_user=admin_user,
        request=request,
        action="art_exhibition.seed_masterpieces",
        target_type="art_exhibition",
        details={"generated": len(res.get("generated") or [])},
    )
    return res


@app.get("/api/admin/holiday-theme", response_model=HolidayThemeResponse)
async def admin_get_holiday_theme(admin_user: dict = Depends(require_admin_user)):
    try:
        admin_service.assert_permission(admin_user["admin_role"], "dashboard:read")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return HolidayThemeResponse(theme=holiday_theme_gate.get_holiday_theme())


@app.post("/api/admin/holiday-theme", response_model=HolidayThemeResponse)
async def admin_set_holiday_theme(
    req: AdminHolidayThemeRequest,
    admin_user: dict = Depends(require_admin_user),
):
    role = admin_user.get("admin_role") or ""
    if role not in {"super_admin", "admin"}:
        raise HTTPException(status_code=403, detail="Недостаточно прав")
    try:
        theme = holiday_theme_gate.set_holiday_theme(req.theme)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    log.info("Holiday theme=%s by %s", theme, role)
    return HolidayThemeResponse(theme=theme)


@app.get("/api/admin/provider-balances")
async def admin_provider_balances(admin_user: dict = Depends(require_admin_user)):
    """Актуальные кредиты Kie + sunoapi.org (для админки)."""
    try:
        admin_service.assert_permission(admin_user["admin_role"], "dashboard:read")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    from backend.services.provider_balance_service import get_provider_balances

    return await run_in_threadpool(get_provider_balances)


@app.get("/api/admin/log-tail")
async def admin_log_tail(admin_user: dict = Depends(require_admin_user)):
    """Короткие строки сбоев из журнала. Только admin. Ключи вырезаются."""
    try:
        admin_service.assert_permission(admin_user["admin_role"], "system:read")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    _rate_or_429(
        f"admin-log:{admin_user.get('id') or 'admin'}",
        limit=20,
        window_sec=60,
        detail="Слишком часто. Подождите минуту.",
    )
    from backend.services.admin_log_tail import recent_failures

    return await run_in_threadpool(recent_failures)


@app.get("/api/admin/generations")
async def admin_list_generations(
    status: str | None = None,
    limit: int = 50,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        admin_service.assert_permission(admin_user["admin_role"], "generations:read")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return admin_service.list_generations(status=status, limit=limit)


@app.get("/api/admin/attempts")
async def admin_list_attempts(
    limit: int = 80,
    admin_user: dict = Depends(require_admin_user),
):
    """Короткий след попыток. Только admin. Без текста песни и без ключей."""
    try:
        admin_service.assert_permission(admin_user["admin_role"], "generations:read")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    _rate_or_429(
        f"admin-attempts:{admin_user.get('id') or 'admin'}",
        limit=60,
        window_sec=60,
        detail="Слишком часто. Подождите минуту.",
    )
    from backend.services.attempt_log import list_attempts

    return await run_in_threadpool(lambda: list_attempts(limit))


@app.get("/api/admin/chains")
async def admin_list_chains(
    limit: int = 40,
    admin_user: dict = Depends(require_admin_user),
):
    """Список цепочек без полного текста. Только admin."""
    try:
        admin_service.assert_permission(admin_user["admin_role"], "generations:read")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    _rate_or_429(
        f"admin-chains:{admin_user.get('id') or 'admin'}",
        limit=60,
        window_sec=60,
        detail="Слишком часто. Подождите минуту.",
    )
    from backend.services.chain_log import list_chains

    return await run_in_threadpool(lambda: list_chains(limit))


@app.get("/api/admin/chains/{chain_id}")
async def admin_chain_steps(
    chain_id: str,
    admin_user: dict = Depends(require_admin_user),
):
    """Текст одной цепочки. Только admin."""
    try:
        admin_service.assert_permission(admin_user["admin_role"], "generations:read")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    _rate_or_429(
        f"admin-chain:{admin_user.get('id') or 'admin'}",
        limit=60,
        window_sec=60,
        detail="Слишком часто. Подождите минуту.",
    )
    from backend.services.chain_log import chain_steps

    rows = await run_in_threadpool(lambda: chain_steps(chain_id))
    if rows is None:
        raise HTTPException(status_code=404, detail="Цепочка не найдена")
    return rows


def _need_broadcast(admin_user: dict) -> None:
    try:
        admin_service.assert_permission(admin_user["admin_role"], "broadcast:write")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@app.get("/api/admin/broadcasts/audience")
async def admin_broadcast_audience(admin_user: dict = Depends(require_admin_user)):
    """Сколько людей сейчас могут получить пост. Без текста."""
    _need_broadcast(admin_user)
    _rate_or_429(
        f"admin-broadcast:{admin_user.get('id') or 'admin'}",
        limit=60,
        window_sec=60,
        detail="Слишком часто. Подождите минуту.",
    )
    from backend.services.broadcast_service import audience_count

    count = await run_in_threadpool(audience_count)
    return {"count": count}


@app.get("/api/admin/broadcasts")
async def admin_list_broadcasts(admin_user: dict = Depends(require_admin_user)):
    _need_broadcast(admin_user)
    _rate_or_429(
        f"admin-broadcast:{admin_user.get('id') or 'admin'}",
        limit=60,
        window_sec=60,
        detail="Слишком часто. Подождите минуту.",
    )
    from backend.services.broadcast_service import list_posts

    return await run_in_threadpool(list_posts)


@app.post("/api/admin/broadcasts")
async def admin_create_broadcast(
    request: Request,
    text: str = Form(""),
    image: UploadFile | None = File(None),
    admin_user: dict = Depends(require_admin_user),
):
    """Черновик. Сам никому не отправляется."""
    _need_broadcast(admin_user)
    _rate_or_429(
        f"admin-broadcast-draft:{admin_user.get('id') or 'admin'}",
        limit=10,
        window_sec=60,
        detail="Слишком часто. Подождите минуту.",
    )
    raw = b""
    if image is not None and (image.filename or ""):
        raw = await image.read(5 * 1024 * 1024 + 1)
        if len(raw) > 5 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="Картинка больше 5 МБ")
    from backend.services.broadcast_service import BroadcastError, create_draft

    try:
        row = await run_in_threadpool(
            lambda: create_draft(
                text=text,
                image=raw or None,
                admin_id=str(admin_user.get("admin_id") or ""),
            )
        )
    except BroadcastError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    admin_service.log_action(
        admin_id=str(admin_user.get("admin_id") or ""),
        action="broadcast.draft",
        target_type="broadcast",
        target_id=row["id"],
        details={"audience": row["audience"], "has_image": row["has_image"]},
        ip=_client_ip(request),
    )
    return row


@app.get("/api/admin/broadcasts/{broadcast_id}/image")
async def admin_broadcast_image(
    broadcast_id: str,
    admin_user: dict = Depends(require_admin_user),
):
    _need_broadcast(admin_user)
    _rate_or_429(
        f"admin-broadcast:{admin_user.get('id') or 'admin'}",
        limit=60,
        window_sec=60,
        detail="Слишком часто. Подождите минуту.",
    )
    from backend.services.broadcast_service import BroadcastError, image_file

    try:
        path = await run_in_threadpool(lambda: image_file(broadcast_id))
    except BroadcastError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    if path is None:
        raise HTTPException(status_code=404, detail="Картинки нет")
    return FileResponse(path, media_type="image/jpeg")


@app.post("/api/admin/broadcasts/{broadcast_id}/send")
async def admin_send_broadcast(
    broadcast_id: str,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    """Ставит пост в очередь. Число confirm должно совпасть с живым списком."""
    _need_broadcast(admin_user)
    _rate_or_429(
        f"admin-broadcast-send:{admin_user.get('id') or 'admin'}",
        limit=20,
        window_sec=3600,
        detail="Слишком часто. Подождите и отправьте ещё раз.",
    )
    try:
        payload = await request.json()
    except Exception:
        payload = None
    confirm = payload.get("confirm") if isinstance(payload, dict) else None
    if type(confirm) is not int:
        raise HTTPException(status_code=400, detail="Нужно число получателей")
    from backend.services.broadcast_service import BroadcastError, queue_send

    try:
        row = await run_in_threadpool(
            lambda: queue_send(broadcast_id=broadcast_id, confirm=confirm)
        )
    except BroadcastError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    admin_service.log_action(
        admin_id=str(admin_user.get("admin_id") or ""),
        action="broadcast.send",
        target_type="broadcast",
        target_id=row["id"],
        details={"audience": row["audience"]},
        ip=_client_ip(request),
    )
    return row


@app.post("/api/admin/broadcasts/{broadcast_id}/cancel")
async def admin_cancel_broadcast(
    broadcast_id: str,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    _need_broadcast(admin_user)
    _rate_or_429(
        f"admin-broadcast:{admin_user.get('id') or 'admin'}",
        limit=20,
        window_sec=60,
        detail="Слишком часто. Подождите минуту.",
    )
    from backend.services.broadcast_service import BroadcastError, cancel

    try:
        row = await run_in_threadpool(lambda: cancel(broadcast_id=broadcast_id))
    except BroadcastError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    admin_service.log_action(
        admin_id=str(admin_user.get("admin_id") or ""),
        action="broadcast.stop",
        target_type="broadcast",
        target_id=row["id"],
        details={"sent": row["sent"]},
        ip=_client_ip(request),
    )
    return row


@app.get("/api/admin/payments")
async def admin_list_payments(
    limit: int = 40,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        admin_service.assert_permission(admin_user["admin_role"], "payments:read")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return admin_service.list_payments(limit=limit)


@app.get("/api/admin/users/search")
async def admin_search_users(
    q: str,
    limit: int = 30,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        admin_service.assert_permission(admin_user["admin_role"], "users:read")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return admin_service.search_users(q=q, limit=limit)


@app.get("/api/admin/consents")
async def admin_list_consents(
    q: str = "",
    limit: int = 300,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        admin_service.assert_permission(admin_user["admin_role"], "users:read")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return {"items": admin_service.list_consents(q=q, limit=limit)}


@app.get("/api/admin/consents.csv")
async def admin_export_consents_csv(
    q: str = "",
    admin_user: dict = Depends(require_admin_user),
):
    import csv
    import io

    try:
        admin_service.assert_permission(admin_user["admin_role"], "users:read")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    rows = admin_service.list_consents(q=q, limit=2000)
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")
    writer.writerow(["Источник", "Контакт / ID", "Имя", "Дата согласия (UTC)", "Детали"])
    for item in rows:
        writer.writerow([
            item.get("source", ""),
            item.get("contact", ""),
            item.get("name", ""),
            item.get("consent_at", ""),
            item.get("details", ""),
        ])
    csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="consents-152fz.csv"'},
    )


@app.get("/api/admin/attribution")
async def admin_attribution_summary(
    limit: int = 40,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        admin_service.assert_permission(admin_user["admin_role"], "users:read")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return list_attribution_summary(limit=limit)


@app.get("/api/admin/offline-conversions.csv")
async def admin_offline_conversions_csv(
    admin_user: dict = Depends(require_admin_user),
):
    try:
        admin_service.assert_permission(admin_user["admin_role"], "users:read")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    csv_bytes = export_yandex_offline_conversions_csv()
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="yandex-metrika-offline-conversions.csv"'
        },
    )


@app.post("/api/admin/users/{user_id}/balance")
async def admin_adjust_balance(
    user_id: str,
    req: AdminBalanceAdjustRequest,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        result = admin_service.adjust_balance(
            admin_id=admin_user["admin_id"],
            admin_role=admin_user["admin_role"],
            target_user_id=user_id,
            delta=int(req.delta),
            reason=req.reason,
            ip=_client_ip(request),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, **result}


@app.post("/api/admin/users/{user_id}/image-credits")
def admin_adjust_image_credits(
    user_id: str,
    req: AdminBalanceAdjustRequest,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        result = admin_service.adjust_image_credits(
            admin_id=admin_user["admin_id"],
            admin_role=admin_user["admin_role"],
            target_user_id=user_id,
            delta=int(req.delta),
            reason=req.reason,
            ip=_client_ip(request),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, **result}


@app.post("/api/admin/users/{user_id}/brushes")
def admin_adjust_brushes(
    user_id: str,
    req: AdminBalanceAdjustRequest,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        result = admin_service.adjust_brushes(
            admin_id=admin_user["admin_id"],
            admin_role=admin_user["admin_role"],
            target_user_id=user_id,
            delta=int(req.delta),
            reason=req.reason,
            ip=_client_ip(request),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, **result}


@app.get("/api/admin/admins")
async def admin_list_admins(admin_user: dict = Depends(require_admin_user)):
    try:
        return admin_service.list_admins(admin_role=admin_user["admin_role"])
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@app.post("/api/admin/admins/grant")
async def admin_grant_role(
    req: AdminGrantRequest,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        return admin_service.grant_admin(
            admin_id=admin_user["admin_id"],
            admin_role=admin_user["admin_role"],
            target_email=req.email,
            role=req.role,
            ip=_client_ip(request),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/admin/audit")
async def admin_audit_log(
    limit: int = 100,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        return admin_service.list_audit(admin_role=admin_user["admin_role"], limit=limit)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


def _assert_showcase_permission(admin_user: dict) -> None:
    admin_service.assert_permission(admin_user["admin_role"], "showcase:write")


def _log_showcase_action(
    *,
    admin_user: dict,
    request: Request,
    action: str,
    target_id: str | None = None,
    target_type: str = "library",
    details: dict | None = None,
) -> None:
    admin_service.log_action(
        admin_id=admin_user["admin_id"],
        action=action,
        target_type=target_type,
        target_id=target_id,
        details=details,
        ip=_client_ip(request),
    )


@app.get("/api/admin/showcase/personas")
async def admin_list_personas(
    limit: int = 100,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        _assert_showcase_permission(admin_user)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    personas = showcase_admin.list_personas(limit=limit)
    return {"items": personas, "total": showcase_admin.persona_count()}


@app.post("/api/admin/showcase/personas")
async def admin_create_personas(
    req: AdminCreatePersonasRequest,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        _assert_showcase_permission(admin_user)
        created = showcase_admin.create_personas(names=req.names, count=req.count)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _log_showcase_action(
        admin_user=admin_user,
        request=request,
        action="showcase.personas_create",
        target_type="showcase",
        details={"created": len(created), "total": showcase_admin.persona_count()},
    )
    return {"success": True, "created": created, "total": showcase_admin.persona_count()}


@app.get("/api/admin/showcase/tracks")
async def admin_list_showcase_tracks(
    limit: int = 500,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        _assert_showcase_permission(admin_user)
        items = showcase_admin.list_showcase_tracks(
            admin_user_id=admin_user["id"],
            admin_role=admin_user["admin_role"],
            limit=limit,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return {"items": items}


@app.post("/api/admin/showcase/tracks/{library_id}/boost")
async def admin_boost_track(
    library_id: str,
    req: AdminBoostTrackRequest,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        _assert_showcase_permission(admin_user)
        result = showcase_admin.boost_track(
            admin_user_id=admin_user["id"],
            admin_role=admin_user["admin_role"],
            library_id=library_id,
            likes=req.likes,
            comments=req.comments,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _log_showcase_action(
        admin_user=admin_user,
        request=request,
        action="showcase.boost",
        target_id=library_id,
        details={
            "likes_added": result["likes_added"],
            "comments_added": result["comments_added"],
        },
    )
    return result


@app.post("/api/admin/showcase/tracks/{library_id}/likes")
async def admin_seed_likes(
    library_id: str,
    req: AdminSeedLikesRequest,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        _assert_showcase_permission(admin_user)
        result = showcase_admin.add_seed_likes(
            admin_user_id=admin_user["id"],
            admin_role=admin_user["admin_role"],
            library_id=library_id,
            count=req.count,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _log_showcase_action(
        admin_user=admin_user,
        request=request,
        action="showcase.likes",
        target_id=library_id,
        details={"added": result["added"], "likes": result["likes"]},
    )
    return result


@app.post("/api/admin/showcase/tracks/{library_id}/comments")
async def admin_seed_comment(
    library_id: str,
    req: AdminSeedCommentRequest,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        _assert_showcase_permission(admin_user)
        result = showcase_admin.add_seed_comment(
            admin_user_id=admin_user["id"],
            admin_role=admin_user["admin_role"],
            library_id=library_id,
            persona_id=req.persona_id,
            text=req.text,
            created_at=req.created_at or None,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _log_showcase_action(
        admin_user=admin_user,
        request=request,
        action="showcase.comment",
        target_id=library_id,
        details={"persona_id": req.persona_id, "text": req.text[:120]},
    )
    return result


@app.patch("/api/admin/showcase/tracks/{library_id}/title")
async def admin_update_track_title(
    library_id: str,
    req: AdminUpdateTrackTitleRequest,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        _assert_showcase_permission(admin_user)
        result = showcase_admin.update_track_title(
            admin_user_id=admin_user["id"],
            admin_role=admin_user["admin_role"],
            library_id=library_id,
            title=req.title,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _log_showcase_action(
        admin_user=admin_user,
        request=request,
        action="showcase.title",
        target_id=library_id,
        details={"title": result["title"]},
    )
    return result


@app.patch("/api/admin/showcase/tracks/{library_id}/author")
async def admin_update_track_author(
    library_id: str,
    req: AdminUpdateAuthorNameRequest,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        _assert_showcase_permission(admin_user)
        result = showcase_admin.update_author_display_name(
            admin_user_id=admin_user["id"],
            admin_role=admin_user["admin_role"],
            library_id=library_id,
            display_name=req.display_name,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _log_showcase_action(
        admin_user=admin_user,
        request=request,
        action="showcase.author",
        target_id=library_id,
        details={"display_name": result["display_name"]},
    )
    return result


@app.delete("/api/admin/showcase/tracks/{library_id}/seed")
async def admin_clear_seed_engagement(
    library_id: str,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        _assert_showcase_permission(admin_user)
        result = showcase_admin.clear_seed_engagement(
            admin_user_id=admin_user["id"],
            admin_role=admin_user["admin_role"],
            library_id=library_id,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _log_showcase_action(
        admin_user=admin_user,
        request=request,
        action="showcase.clear_seed",
        target_id=library_id,
        details={
            "likes_removed": result["likes_removed"],
            "comments_removed": result["comments_removed"],
        },
    )
    return result


@app.get("/api/admin/showcase/unclaimed")
async def admin_list_unclaimed_generations(
    hours: int = UNCLAIMED_HOURS,
    limit: int = 150,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        _assert_showcase_permission(admin_user)
        items = showcase_admin.list_unclaimed_generations(
            hours=hours,
            limit=limit,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return {"items": items}


@app.get("/api/admin/showcase/unclaimed/{generation_id}/preview/{variant}")
async def admin_preview_unclaimed_generation(
    generation_id: str,
    variant: int,
    admin_user: dict = Depends(require_admin_user),
):
    """60 секунд для вкладки «Демо 14 дней». Автору письмо о прослушивании не шлём."""
    try:
        _assert_showcase_permission(admin_user)
        source = showcase_admin.unclaimed_preview_source(generation_id, variant)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        missing = "не найдена" in str(exc)
        raise HTTPException(
            status_code=404 if missing else 400,
            detail=str(exc),
        ) from exc
    return audio_access.stream_preview(source)


@app.delete("/api/admin/showcase/unclaimed/{generation_id}")
async def admin_delete_unclaimed_generation(
    generation_id: str,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        _assert_showcase_permission(admin_user)
        result = showcase_admin.delete_unclaimed_generation(
            generation_id=generation_id,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _log_showcase_action(
        admin_user=admin_user,
        request=request,
        action="showcase.delete_unclaimed",
        target_id=generation_id,
        details={
            "title": result["title"],
            "removed_tracks": result["removed_tracks"],
            "storage_cleared": result["storage_cleared"],
        },
    )
    return result


@app.post("/api/admin/showcase/publish-unclaimed")
async def admin_publish_unclaimed_generation(
    req: AdminPublishUnclaimedRequest,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        _assert_showcase_permission(admin_user)
        result = await run_in_threadpool(
            lambda: showcase_admin.publish_unclaimed_generation(
                admin_user_id=admin_user["id"],
                admin_role=admin_user["admin_role"],
                generation_id=req.generation_id,
                variant=req.variant,
                author_name=req.author_name or None,
                persona_id=req.persona_id or None,
                title=req.title or None,
            )
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    _log_showcase_action(
        admin_user=admin_user,
        request=request,
        action="showcase.publish_unclaimed",
        target_id=result["library_id"],
        details={
            "generation_id": req.generation_id,
            "variant": result["variant"],
            "title": result["title"],
            "author_name": result["author_name"],
        },
    )
    return result


@app.post("/api/admin/showcase/tracks/{library_id}/cover")
async def admin_regenerate_showcase_cover(
    library_id: str,
    request: Request,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        _assert_showcase_permission(admin_user)
        result = await run_in_threadpool(
            lambda: showcase_admin.regenerate_track_cover(
                admin_user_id=admin_user["id"],
                admin_role=admin_user["admin_role"],
                library_id=library_id,
            )
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _log_showcase_action(
        admin_user=admin_user,
        request=request,
        action="showcase.cover",
        target_id=library_id,
        details={"image_url": result.get("image_url", "")},
    )
    return result


@app.post("/api/admin/showcase/fix-missing-covers")
async def admin_fix_missing_showcase_covers(
    request: Request,
    limit: int = 15,
    admin_user: dict = Depends(require_admin_user),
):
    try:
        _assert_showcase_permission(admin_user)
        result = await run_in_threadpool(
            lambda: showcase_admin.backfill_missing_covers(
                admin_user_id=admin_user["id"],
                admin_role=admin_user["admin_role"],
                limit=limit,
            )
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _log_showcase_action(
        admin_user=admin_user,
        request=request,
        action="showcase.fix_covers",
        target_id="showcase",
        details=result,
    )
    return result


@app.get("/api/me", response_model=MeResponse)
async def get_me(
    request: Request,
    guest_id: str = Depends(get_guest_id),
    user: dict | None = Depends(get_optional_user),
):
    if user:
        remaining = generation_quota.user_trial_remaining(user["id"])
        tz = (request.query_params.get("tz") or "").strip()
        try:
            messenger_service.touch_site(user["id"], tz_name=tz)
        except Exception:
            pass
        try:
            voice_service.note_visit(user["id"])
        except Exception:
            pass
    else:
        remaining = 0
    handoff = messenger_service.get_handoff_for_user(user["id"]) if user else {}
    return MeResponse(
        logged_in=bool(user),
        user=_user_info(user) if user else None,
        guest_remaining=remaining,
        guest_limit=GUEST_GENERATION_LIMIT,
        payment_provider=PAYMENT_PROVIDER,
        art_studio_enabled=_user_art_enabled(user),
        holiday_theme=holiday_theme_gate.get_holiday_theme(),
        messenger_brief=handoff.get("brief") or "",
        messenger_own_lyrics=handoff.get("own_lyrics") or "",
        messenger_genre=handoff.get("genre") or "",
        messenger_mood=handoff.get("mood") or "",
        messenger_voice=handoff.get("voice") or "",
        messenger_bridge_token=messenger_service.make_wait_token(user["id"]) if user else "",
        yandex_metrika_id=YANDEX_METRIKA_ID,
    )


@app.post("/api/attribution")
async def save_attribution(
    req: AttributionRequest,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    return save_user_attribution(
        user_id=user["id"],
        yclid=req.yclid,
        utm_source=req.utm_source,
        utm_medium=req.utm_medium,
        utm_campaign=req.utm_campaign,
        utm_content=req.utm_content,
        utm_term=req.utm_term,
        landing_path=req.landing_path,
    )


@app.get("/api/history", response_model=list[HistoryItem])
async def get_history(user: dict | None = Depends(get_optional_user)):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    return cabinet.list_history(user["id"])


@app.get("/api/history/{generation_id}/preview", response_model=HistoryPreviewResponse)
async def get_history_preview(
    generation_id: str,
    variant: str = "a",
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    try:
        result = cabinet.get_history_preview(
            user_id=user["id"],
            generation_id=generation_id,
            variant=variant,
        )
        try:
            messenger_service.on_preview_played(
                user_id=user["id"], generation_id=generation_id
            )
        except Exception:
            log.warning("MAX preview followup failed for %s", generation_id)
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/library", response_model=list[LibraryItem])
async def get_library(user: dict | None = Depends(get_optional_user)):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    return cabinet.list_library(user["id"])


@app.post("/api/library/{library_id}/publish", response_model=PublishResponse)
async def publish_library_track(
    library_id: str,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    try:
        return cabinet.publish_library_track(user_id=user["id"], library_id=library_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/library/{library_id}/unpublish", response_model=PublishResponse)
async def unpublish_library_track(
    library_id: str,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    try:
        return cabinet.unpublish_library_track(user_id=user["id"], library_id=library_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/library/{library_id}/listen")
async def listen_library_track(
    library_id: str,
    request: Request,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    row = cabinet.get_library_item(user_id=user["id"], library_id=library_id)
    if not row:
        raise HTTPException(status_code=404, detail="Трек не найден в фонотеке")
    if not row["audio_url"]:
        raise HTTPException(status_code=404, detail="Аудио не найдено")
    await run_in_threadpool(_pull_song_copy, row["generation_id"] or "")
    row = cabinet.get_library_item(user_id=user["id"], library_id=library_id)
    if not row or not row["audio_url"]:
        raise HTTPException(status_code=404, detail="Аудио не найдено")
    return audio_access.stream_playback(
        row["audio_url"],
        range_header=request.headers.get("range"),
    )


@app.delete("/api/library/{library_id}")
async def delete_library_track(
    library_id: str,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    try:
        cabinet.delete_library_track(user_id=user["id"], library_id=library_id)
        return {"success": True}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/explore", response_model=list[ExploreItem])
async def get_explore(
    limit: int = 180,
    user: dict | None = Depends(get_optional_user),
):
    user_id = user["id"] if user else None
    return cabinet.list_explore(limit=limit, user_id=user_id)


@app.post("/api/explore/{library_id}/like", response_model=LikeResponse)
async def like_explore_track(
    library_id: str,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Лайки могут ставить только зарегистрированные пользователи",
        )
    try:
        return cabinet.like_published_track(user_id=user["id"], library_id=library_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/explore/{library_id}/like", response_model=LikeResponse)
async def unlike_explore_track(
    library_id: str,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Лайки могут ставить только зарегистрированные пользователи",
        )
    try:
        return cabinet.unlike_published_track(user_id=user["id"], library_id=library_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/explore/{library_id}/comments", response_model=TrackCommentsResponse)
async def get_track_comments(library_id: str, limit: int = 50):
    try:
        return cabinet.list_track_comments(library_id=library_id, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/explore/{library_id}/comments", response_model=TrackCommentItem)
async def post_track_comment(
    library_id: str,
    req: TrackCommentCreateRequest,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Комментарии могут оставлять только зарегистрированные пользователи",
        )
    try:
        return cabinet.add_track_comment(
            user_id=user["id"],
            library_id=library_id,
            text=req.text,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/explore/{library_id}/public", response_model=PublicTrackResponse)
async def get_public_track(library_id: str):
    row = cabinet.get_published_library_item(library_id)
    if not row:
        raise HTTPException(status_code=404, detail="Трек не найден или снят с публикации")
    return _public_track_payload(library_id, row)


@app.get("/api/explore/{library_id}/listen")
async def listen_explore_track(library_id: str, request: Request):
    row = cabinet.get_published_library_item(library_id)
    if not row:
        raise HTTPException(status_code=404, detail="Публичный трек не найден")
    if not row["audio_url"]:
        raise HTTPException(status_code=404, detail="Аудио не найдено")
    await run_in_threadpool(_pull_song_copy, row["generation_id"] or "")
    row = cabinet.get_published_library_item(library_id)
    if not row or not row["audio_url"]:
        raise HTTPException(status_code=404, detail="Аудио не найдено")
    return audio_access.stream_playback(
        row["audio_url"],
        range_header=request.headers.get("range"),
    )


def _expose_email_auth_code() -> bool:
    """Пока SMTP не настроен — код только на экране, не в письме."""
    return AUTH_DEV_CODE_ENABLED or not email_service.is_configured()


def _telegram_auth_ready() -> bool:
    return TELEGRAM_AUTH_ENABLED and bool(TELEGRAM_BOT_TOKEN and TELEGRAM_BOT_USERNAME)


def _vk_auth_ready() -> bool:
    return VK_AUTH_ENABLED and vk_auth_service.is_configured()


def _complete_login(
    *,
    response: Response,
    guest_id: str,
    user: dict,
    token: str,
) -> dict:
    cabinet.link_guest_generations(guest_id=guest_id, user_id=user["id"])
    generation_quota.sync_guest_trial_on_login(guest_id=guest_id, user_id=user["id"])
    response.set_cookie(AuthService.COOKIE_NAME, token, **_session_cookie_kwargs())
    return {"success": True, "user": _user_info(user).model_dump()}


@app.get("/api/auth/providers", response_model=AuthProvidersResponse)
async def auth_providers():
    tg_handle = TELEGRAM_BOT_USERNAME.lstrip("@") if (TELEGRAM_BOT_TOKEN and TELEGRAM_BOT_USERNAME) else ""
    return AuthProvidersResponse(
        email_enabled=True,
        email_smtp=email_service.is_configured(),
        telegram_enabled=_telegram_auth_ready(),
        telegram_bot_username=tg_handle,
        vk_enabled=_vk_auth_ready(),
    )


@app.post("/api/auth/email/request")
async def auth_email_request(req: EmailAuthRequest, request: Request):
    ip = _client_ip(request) or "unknown"
    _rate_or_429(
        f"auth_ip:{ip}",
        limit=RATE_AUTH_IP_LIMIT,
        window_sec=RATE_AUTH_IP_WINDOW_SEC,
        detail="Слишком много запросов кода. Подождите 15 минут.",
    )
    email_key = (req.email or "").strip().lower()
    _rate_or_429(
        f"auth_email:{email_key}",
        limit=5,
        window_sec=3600,
        detail="На этот email уже отправляли код. Подождите час. Проверьте «Входящие» и «Спам».",
    )
    try:
        code = auth_service.request_email_code(req.email)
        expose_code = _expose_email_auth_code()
        if email_service.is_configured() and not AUTH_DEV_CODE_ENABLED:
            await run_in_threadpool(
                email_service.send_auth_code, to_email=req.email, code=code
            )
            expose_code = False
        elif expose_code:
            log.info("Email auth code for %s: %s", req.email, code)
        payload: dict = {"success": True}
        if expose_code:
            payload["dev_code"] = code
            payload["message"] = "Код показан на экране (почта пока не подключена)"
        else:
            payload["message"] = "Код отправлен на email"
        return payload
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        log.exception("auth_email_request failed for %s", req.email)
        raise HTTPException(
            status_code=503,
            detail="Не удалось отправить письмо. См. SMTP-DIAGNOSTIKA.txt на сервере.",
        ) from exc


@app.post("/api/auth/email/verify")
async def auth_email_verify(
    req: EmailVerifyRequest,
    response: Response,
    request: Request,
    guest_id: str = Depends(get_guest_id),
):
    ip = _client_ip(request) or "unknown"
    email_key = (req.email or "").strip().lower()
    # Защита от подбора 6-значного кода: лимит попыток и по email, и по IP.
    _rate_or_429(
        f"auth_verify_ip:{ip}",
        limit=RATE_AUTH_VERIFY_IP_LIMIT,
        window_sec=RATE_AUTH_VERIFY_IP_WINDOW_SEC,
        detail="Слишком много попыток входа. Подождите 15 минут.",
    )
    _rate_or_429(
        f"auth_verify_email:{email_key}",
        limit=RATE_AUTH_VERIFY_EMAIL_LIMIT,
        window_sec=RATE_AUTH_VERIFY_EMAIL_WINDOW_SEC,
        detail="Слишком много попыток для этого email. Запросите новый код через 15 минут.",
    )
    try:
        user, token = auth_service.verify_email_code(
            req.email, req.code, consent_accepted=req.consent_accepted
        )
        return _complete_login(
            response=response, guest_id=guest_id, user=user, token=token
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/auth/telegram")
async def auth_telegram(
    req: TelegramAuthRequest,
    response: Response,
    guest_id: str = Depends(get_guest_id),
):
    if not _telegram_auth_ready():
        raise HTTPException(
            status_code=503,
            detail="Вход через Telegram временно недоступен",
        )
    try:
        verified = verify_telegram_login(
            payload=req.model_dump(exclude_none=True),
            bot_token=TELEGRAM_BOT_TOKEN,
        )
        user, token = auth_service.login_telegram(
            **verified, consent_accepted=req.consent_accepted
        )
        return _complete_login(
            response=response, guest_id=guest_id, user=user, token=token
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/auth/vk/start")
async def vk_auth_start(response: Response, consent: int = 0):
    if not _vk_auth_ready():
        raise HTTPException(status_code=503, detail="Вход через VK временно недоступен")
    state = vk_auth_service.new_state()
    verifier = vk_auth_service.generate_code_verifier()
    challenge = vk_auth_service.generate_code_challenge(verifier)

    redirect = RedirectResponse(
        vk_auth_service.build_authorize_url(state=state, code_challenge=challenge)
    )
    redirect.set_cookie(
        "vk_oauth_state",
        state,
        httponly=True,
        samesite="lax",
        max_age=600,
        path="/",
        secure=SITE_URL.lower().startswith("https://"),
    )
    redirect.set_cookie(
        "vk_code_verifier",
        verifier,
        httponly=True,
        samesite="lax",
        max_age=600,
        path="/",
        secure=SITE_URL.lower().startswith("https://"),
    )
    if consent == 1:
        redirect.set_cookie(
            "vk_consent",
            "1",
            httponly=True,
            samesite="lax",
            max_age=600,
            path="/",
            secure=SITE_URL.lower().startswith("https://"),
        )
    return redirect


@app.get("/api/auth/vk/callback")
async def vk_auth_callback(
    request: Request,
    response: Response,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    device_id: str | None = None,
    guest_id: str = Depends(get_guest_id),
):
    if error:
        return RedirectResponse(f"{SITE_URL}/?auth_error=vk")
    if not code or not state:
        log.warning("VK callback missing code or state")
        return RedirectResponse(f"{SITE_URL}/?auth_error=vk")

    cookie_state = request.cookies.get("vk_oauth_state", "")
    if not cookie_state or cookie_state != state:
        log.warning("VK state mismatch: cookie=%s, param=%s", cookie_state, state)
        redirect = RedirectResponse(f"{SITE_URL}/?auth_error=vk")
        redirect.delete_cookie("vk_oauth_state", path="/")
        redirect.delete_cookie("vk_code_verifier", path="/")
        return redirect

    code_verifier = request.cookies.get("vk_code_verifier", "")
    if not code_verifier:
        log.warning("Missing code_verifier for VK PKCE")
        return RedirectResponse(f"{SITE_URL}/?auth_error=vk")

    try:
        profile = await run_in_threadpool(
            vk_auth_service.exchange_code, code=code, code_verifier=code_verifier, device_id=device_id
        )
        log.info("VK login: received profile vk_id=%s email_present=%s device_id=%s", 
                 profile.get("vk_id"), bool(profile.get("email")), bool(device_id))
        vk_consent = request.cookies.get("vk_consent") == "1"
        user, token = auth_service.login_vk(**profile, consent_accepted=vk_consent)

        redirect = RedirectResponse(f"{SITE_URL}/?auth=ok")
        redirect.set_cookie(
            AuthService.COOKIE_NAME, token, **_session_cookie_kwargs()
        )
        redirect.delete_cookie("vk_oauth_state", path="/")
        redirect.delete_cookie("vk_code_verifier", path="/")
        redirect.delete_cookie("vk_consent", path="/")

        # Link guest data, but do not fail the login if this errors
        try:
            cabinet.link_guest_generations(guest_id=guest_id, user_id=user["id"])
            generation_quota.sync_guest_trial_on_login(
                guest_id=guest_id, user_id=user["id"]
            )
        except Exception as link_exc:
            log.warning("VK guest linking failed (login still succeeded): %s", link_exc)

        return redirect
    except Exception as exc:
        log.warning("VK auth failed: %s", exc)
        redirect = RedirectResponse(f"{SITE_URL}/?auth_error=vk")
        redirect.delete_cookie("vk_oauth_state", path="/")
        redirect.delete_cookie("vk_code_verifier", path="/")
        return redirect


def _safe_max_next(
    next_path: str | None, open_to: str | None, gen_id: str | None = None
) -> str:
    dest = (open_to or "").strip().lower()
    if dest in {"listen", "expert"}:
        g = (gen_id or "").strip()
        if g and g.replace("-", "").replace("_", "").isalnum():
            return f"/?auth=ok&open={dest}&gen={g}"
        return f"/?auth=ok&open={dest}"
    path = (next_path or "").strip()
    base_path, _, query = path.partition("?")
    if base_path in {"/legal/terms", "/legal/privacy", "/legal/offer", "/legal/consent"}:
        if query in {"", "bot=song", "bot=story"}:
            return path
        return base_path
    return "/?auth=ok"


@app.get("/api/auth/max")
async def auth_max(
    m: str | None = None,
    open: str | None = None,
    next: str | None = None,
    gen: str | None = None,
    guest_id: str = Depends(get_guest_id),
):
    token = (m or "").strip()
    contact = messenger_service.verify_login_token(token) if token else None
    if contact and not contact.get("user_id") and contact.get("messages_ok"):
        if contact.get("max_user_id"):
            user = auth_service.ensure_max_user(
                max_user_id=str(contact["max_user_id"]),
                name=str(contact.get("name") or ""),
                consent_accepted=True,
            )
            contact = messenger_service.accept(
                contact,
                user_id=user["id"],
                name=str(contact.get("name") or ""),
            )
        elif contact.get("tg_user_id"):
            user = auth_service.ensure_telegram_user(
                telegram_id=str(contact["tg_user_id"]),
                first_name=str(contact.get("name") or ""),
                consent_accepted=True,
            )
            contact = messenger_service.accept(
                contact,
                user_id=user["id"],
                name=str(contact.get("name") or ""),
            )
    if not contact or not contact.get("user_id"):
        return RedirectResponse(f"{SITE_URL}/?auth_error=max")
    user = auth_service.get_user_by_id(contact["user_id"])
    if not user:
        return RedirectResponse(f"{SITE_URL}/?auth_error=max")
    if contact.get("messages_ok"):
        auth_service.record_consent(user["id"])
    session_token = auth_service.create_session(user["id"])
    loc = _safe_max_next(next, open, gen)
    redirect = RedirectResponse(loc)
    redirect.set_cookie(AuthService.COOKIE_NAME, session_token, **_session_cookie_kwargs())
    try:
        messenger_service.note_studio_opened(contact)
        messenger_service.touch_site(user["id"])
    except Exception:
        log.warning("MAX studio-open nudge skip failed for %s", contact.get("id"))
    try:
        cabinet.link_guest_generations(guest_id=guest_id, user_id=user["id"])
        generation_quota.sync_guest_trial_on_login(guest_id=guest_id, user_id=user["id"])
    except Exception as link_exc:
        log.warning("MAX guest linking failed (login still succeeded): %s", link_exc)
    return redirect


@app.get("/api/auth/email-magic")
async def auth_email_magic(
    t: str | None = None,
    guest_id: str = Depends(get_guest_id),
):
    from urllib.parse import urlencode
    from backend.services.email_followup_service import verify_magic_token

    parsed = verify_magic_token((t or "").strip())
    if not parsed:
        return RedirectResponse(f"{SITE_URL}/?auth=email")
    user_id, generation_id = parsed
    user = auth_service.get_user_by_id(user_id)
    if not user:
        return RedirectResponse(f"{SITE_URL}/?auth=email")
    session_token = auth_service.create_session(user["id"])
    params = {"auth": "ok", "open": "listen"}
    if generation_id and generation_id.replace("-", "").replace("_", "").isalnum():
        params["gen"] = generation_id
    redirect = RedirectResponse(f"{SITE_URL}/?{urlencode(params)}")
    redirect.set_cookie(AuthService.COOKIE_NAME, session_token, **_session_cookie_kwargs())
    try:
        cabinet.link_guest_generations(guest_id=guest_id, user_id=user["id"])
        generation_quota.sync_guest_trial_on_login(guest_id=guest_id, user_id=user["id"])
    except Exception:
        pass
    return redirect


@app.api_route("/api/email/unsubscribe", methods=["GET", "POST"])
async def email_unsubscribe(request: Request, t: str | None = None):
    from backend.services.email_followup_service import (
        EmailFollowupService,
        verify_unsubscribe_token,
    )

    user_id = verify_unsubscribe_token((t or "").strip())
    if not user_id:
        if request.method == "POST":
            return PlainTextResponse("invalid token", status_code=400)
        return HTMLResponse(
            "<!doctype html><html lang='ru'><meta charset='utf-8'>"
            "<body style='font-family:sans-serif;padding:32px;background:#09090b;color:#f4f4f5'>"
            "<h2>Ссылка отписки недействительна</h2>"
            "<p><a href='/' style='color:#eab308'>Вернуться в студию</a></p>"
            "</body></html>",
            status_code=400,
        )
    EmailFollowupService().unsubscribe_user(user_id)
    if request.method == "POST":
        return PlainTextResponse("unsubscribed", status_code=200)
    return HTMLResponse(
        "<!doctype html><html lang='ru'><meta charset='utf-8'>"
        "<body style='font-family:sans-serif;padding:32px;background:#09090b;color:#f4f4f5'>"
        "<h2>Вы отписаны от уведомлений о готовых песнях</h2>"
        "<p style='color:#a1a1aa'>Ваши песни и фонотека по-прежнему доступны на сайте в любое время.</p>"
        "<p><a href='/' style='color:#eab308'>Открыть студию</a></p>"
        "</body></html>"
    )
async def check_nickname_available(
    display_name: str,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    try:
        available = profile_service.is_nickname_available(
            user_id=user["id"],
            display_name=display_name,
        )
        return {"available": available}
    except ValueError as exc:
        return {"available": False, "reason": str(exc)}


@app.patch("/api/profile", response_model=ProfileUpdateResponse)
async def update_profile(
    req: ProfileUpdateRequest,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    if req.display_name is None and req.theme is None:
        raise HTTPException(status_code=400, detail="Укажите, что изменить")
    try:
        updated = profile_service.get_user(user["id"])
        if not updated:
            raise HTTPException(status_code=404, detail="Пользователь не найден")
        if req.display_name is not None:
            updated = profile_service.update_display_name(
                user_id=user["id"],
                display_name=req.display_name,
            )
        if req.theme is not None:
            updated = profile_service.update_theme(
                user_id=user["id"],
                theme=req.theme,
            )
        return ProfileUpdateResponse(success=True, user=_user_info(updated))
    except DisplayNameTakenError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/profile/avatar", response_model=ProfileUpdateResponse)
async def upload_profile_avatar(
    file: UploadFile = File(...),
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    content = await file.read()
    try:
        updated = profile_service.save_avatar(
            user_id=user["id"],
            content=content,
            filename=file.filename or "",
            content_type=file.content_type or "",
        )
        return ProfileUpdateResponse(success=True, user=_user_info(updated))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/auth/logout")
async def auth_logout(
    response: Response,
    sf_session: str | None = Cookie(default=None),
    guest_id: str = Depends(get_guest_id),
    user: dict | None = Depends(get_optional_user),
):
    if user and generation_quota.user_trial_used(user["id"]) > 0:
        guest_service.mark_exhausted(guest_id)
    if sf_session:
        auth_service.logout(sf_session)
    response.delete_cookie(AuthService.COOKIE_NAME, path="/")
    return {"success": True}


@app.post("/api/purchase/{generation_id}", response_model=PurchaseResponse)
async def purchase_generation(
    generation_id: str,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    try:
        result = cabinet.purchase_generation(
            user_id=user["id"],
            generation_id=generation_id,
        )
        try:
            messenger_service.on_generation_purchased(
                user_id=user["id"], generation_id=generation_id
            )
        except Exception:
            log.warning("MAX purchase followup cancel failed for %s", generation_id)
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/payment/packages", response_model=list[PaymentPackage])
async def list_payment_packages():
    return payment_service.list_packages()


@app.post("/api/payment/create-order", response_model=PaymentOrderResponse)
async def create_payment_order(
    req: CreatePaymentOrderRequest,
    request: Request,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    ip = _client_ip(request) or "unknown"
    _rate_or_429(
        f"pay:{ip}",
        limit=10,
        window_sec=300,
        detail="Слишком много попыток оплаты. Подождите несколько минут.",
    )
    try:
        log.info(
            "create-order user=%s pkg=%s email_set=%s ua=%s",
            user.get("id"),
            req.package_id,
            "yes" if str(user.get("email") or "").strip() else "no",
            (request.headers.get("user-agent") or "")[:180],
        )
        generation_id = payment_service.sanitize_generation_id(req.generation_id)
        if generation_id and not cabinet.user_owns_generation(user["id"], generation_id):
            generation_id = None
        order = payment_service.create_order(
            user_id=user["id"],
            package_id=req.package_id,
            user_email=str(user.get("email") or ""),
            user_display_name=str(user.get("display_name") or ""),
            generation_id=generation_id,
        )
        return PaymentOrderResponse(
            order_id=order["order_id"],
            status=order["status"],
            package=PaymentPackage.model_validate(order["package"]),
            payment_url=order.get("payment_url"),
            provider=order.get("provider", PAYMENT_PROVIDER),
            message=order.get("message", ""),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/payment/orders/{order_id}", response_model=PaymentOrderStatusResponse)
async def get_payment_order(
    order_id: str,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    try:
        order = payment_service.get_order(user_id=user["id"], order_id=order_id)
        from backend.database.db import get_connection

        with get_connection() as conn:
            balance_row = conn.execute(
                "SELECT balance FROM users WHERE id = ?",
                (user["id"],),
            ).fetchone()
        balance = int(balance_row["balance"]) if balance_row else 0
        return PaymentOrderStatusResponse(
            order_id=order["order_id"],
            status=order["status"],
            package=(
                PaymentPackage.model_validate(order["package"])
                if order.get("package")
                else None
            ),
            notes_amount=order.get("notes_amount", 0),
            price_rub=order.get("price_rub", 0),
            provider=order.get("provider", ""),
            paid_at=order.get("paid_at"),
            balance=balance,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/payment/webhook/{provider}")
async def payment_webhook(provider: str, request: Request):
    raw_body = await request.body()
    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except Exception:
        payload = {}

    if provider == "getplatinum":
        # IP: не доверяем X-Forwarded-For от клиента в обход nginx.
        # nginx обязан: proxy_set_header X-Real-IP $remote_addr;
        peer = request.client.host if request.client else ""
        real_ip = (request.headers.get("x-real-ip") or "").strip()
        if peer in ("127.0.0.1", "::1", "localhost"):
            # Запрос от локального nginx/proxy — берём X-Real-IP
            client_ip = real_ip or peer
        else:
            # Прямое подключение (без proxy) — peer; заголовки не подставляем
            client_ip = peer or real_ip
        if not payment_service.verify_getplatinum_webhook(
            raw_body,
            payload,
            client_ip=client_ip,
            checksum_header=request.headers.get("x-checksum") or "",
        ):
            log.warning("GetPlatinum webhook signature verification failed ip=%s", client_ip)
            raise HTTPException(status_code=400, detail="Invalid signature")

    try:
        result = payment_service.handle_webhook(provider, payload)
        if not result:
            return {"ok": True, "status": "ignored"}
        return {"ok": True, "status": "paid", **result}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _pull_song_copy(production_id: str) -> None:
    """Пока ссылка цеха жива, забираем файл к нам. Частые нажатия не долбят цех."""
    if not (production_id or "").strip():
        return
    try:
        from backend.services.storage_service import StorageService

        StorageService().copy_generation(production_id, respect_schedule=True)
    except Exception:
        log.exception("song copy failed: %s", production_id)


@app.get("/api/audio/preview/{production_id}/{variant}")
async def stream_audio_preview(
    production_id: str,
    variant: int,
    guest_id: str = Depends(get_guest_id),
    user: dict | None = Depends(get_optional_user),
):
    row = audio_access.get_generation_row(production_id)
    if not row:
        raise HTTPException(status_code=404, detail="Генерация не найдена")
    audio_access.assert_access(
        row,
        user_id=user["id"] if user else None,
        guest_id=guest_id,
    )
    await run_in_threadpool(_pull_song_copy, production_id)
    row = audio_access.get_generation_row(production_id)
    if not row:
        raise HTTPException(status_code=404, detail="Генерация не найдена")
    if row["purchased"]:
        raise HTTPException(status_code=400, detail="Трек уже куплен — откройте фонотеку")
    source = audio_access.resolve_source_url(row, variant)
    if user:
        try:
            messenger_service.on_preview_played(
                user_id=user["id"], generation_id=production_id
            )
        except Exception:
            log.warning("MAX preview followup failed for %s", production_id)
    return audio_access.stream_preview(source)


@app.get("/api/audio/full/{production_id}/{variant}", response_model=FullAudioResponse)
async def get_full_audio_url(
    production_id: str,
    variant: int,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    row = audio_access.get_generation_row(production_id)
    if not row:
        raise HTTPException(status_code=404, detail="Генерация не найдена")
    audio_access.assert_access(row, user_id=user["id"], guest_id=None)
    if not row["purchased"]:
        raise HTTPException(status_code=403, detail="Сначала купите трек")
    await run_in_threadpool(_pull_song_copy, production_id)
    row = audio_access.get_generation_row(production_id)
    if not row:
        raise HTTPException(status_code=404, detail="Генерация не найдена")
    source = audio_access.resolve_source_url(row, variant)
    return FullAudioResponse(
        audio_url=source,
        title=row["title"] or "Без названия",
    )


@app.get("/api/audio/download/library/{library_id}")
async def download_library_audio(
    library_id: str,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    row = cabinet.get_library_item(user_id=user["id"], library_id=library_id)
    if not row:
        raise HTTPException(status_code=404, detail="Трек не найден в фонотеке")
    if not row["audio_url"]:
        raise HTTPException(status_code=404, detail="Аудио не найдено")
    await run_in_threadpool(_pull_song_copy, row["generation_id"] or "")
    row = cabinet.get_library_item(user_id=user["id"], library_id=library_id)
    if not row or not row["audio_url"]:
        raise HTTPException(status_code=404, detail="Аудио не найдено")
    log.info("Download proxy: user=%s library=%s", user["id"], library_id)
    return audio_access.stream_download(
        row["audio_url"],
        title=row["title"] or "Без названия",
    )


@app.get("/api/audio/download/{production_id}/{variant}")
async def download_full_audio(
    production_id: str,
    variant: int,
    user: dict | None = Depends(get_optional_user),
):
    if not user:
        raise HTTPException(status_code=401, detail="Войдите в аккаунт")
    row = audio_access.get_generation_row(production_id)
    if not row:
        raise HTTPException(status_code=404, detail="Генерация не найдена")
    audio_access.assert_access(row, user_id=user["id"], guest_id=None)
    if not row["purchased"]:
        raise HTTPException(status_code=403, detail="Сначала купите трек")
    await run_in_threadpool(_pull_song_copy, production_id)
    row = audio_access.get_generation_row(production_id)
    if not row:
        raise HTTPException(status_code=404, detail="Генерация не найдена")
    source = audio_access.resolve_source_url(row, variant)
    lib_title = row["title"] or "Без названия"
    if variant == 1:
        lib_title = f"{lib_title} (вариант B)"
    elif row["music_url_b"]:
        lib_title = f"{lib_title} (вариант A)"
    log.info("Download proxy: user=%s gen=%s", user["id"], production_id)
    return audio_access.stream_download(source, title=lib_title)


def _note_no_song(exc: BaseException) -> None:
    from backend.services.llm_chain import USER_LYRICS_FAIL_MESSAGE

    if USER_LYRICS_FAIL_MESSAGE not in str(exc):
        return
    _note_no_song_text("Человек остался без песни. Попытку вернули.")


def _note_no_song_text(text: str) -> None:
    try:
        from backend.services.owner_events import NO_SONG, record

        record(NO_SONG, text)
    except Exception:
        log.warning("owner event was not saved")


def _alert_owner_break(kind: str, exc: BaseException) -> None:
    """Телефон, если человек остался без песни. Сбой текста уже шлёт llm_signal."""
    try:
        from backend.services.llm_chain import LlmUnavailable, USER_LYRICS_FAIL_MESSAGE

        if isinstance(exc, LlmUnavailable) or USER_LYRICS_FAIL_MESSAGE in str(exc):
            _note_no_song_text("Человек остался без песни. Попытку вернули.")
            return
        from backend.services.owner_alert import ping

        text = {
            "produce": "Текст песни не собрался. Человеку показали ошибку.",
            "song": "Песня не собралась. Человеку показали ошибку, попытку вернули.",
            "music": "Музыка не запустилась. Человеку показали ошибку, попытку вернули.",
        }.get(kind)
        if text:
            ping(text, fingerprint=kind)
            _note_no_song_text(text)
    except Exception:
        log.warning("owner alert failed")


@app.post("/api/produce", response_model=ProduceResponse)
async def produce_song(
    req: ProduceRequest,
    request: Request,
    guest_id: str = Depends(get_guest_id),
    user: dict | None = Depends(get_optional_user),
):
    _assert_gen_rate(request, "gen")
    try:
        _assert_can_generate(
            user=user, guest_id=guest_id, story_book_id=req.story_book_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    try:
        producer.set_actor(
            user_id=user["id"] if user else None,
            guest_id=None if user else guest_id,
        )
        return await run_in_threadpool(
            lambda: producer.produce(
                req.idea,
                genre=req.genre,
                mood=req.mood,
                artist_ref=req.artist_ref,
                instrumental=req.instrumental,
                vocal_hint=req.vocal_hint,
                backing_vocal=req.backing_vocal,
                style_mode=req.style_mode,
                custom_description=req.custom_description,
                lyrics_engine=req.lyrics_engine,
                own_lyrics=req.own_lyrics,
                reuse_saved=req.reuse_saved,
            )
        )
    except ValueError as exc:
        _note_no_song(exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        log.exception("produce failed")
        _alert_owner_break("produce", exc)
        raise HTTPException(status_code=500, detail="AI-продюсер временно недоступен") from exc
    finally:
        producer.clear_actor()


@app.post("/api/produce/saved", response_model=SavedTextResponse)
async def produce_saved_text(
    req: SavedTextRequest,
    request: Request,
    guest_id: str = Depends(get_guest_id),
    user: dict | None = Depends(get_optional_user),
):
    """Страница спрашивает готовый текст. Новый круг Кие отсюда не стартует."""
    ip = _client_ip(request) or "unknown"
    _rate_or_429(
        f"saved:{ip}",
        limit=20,
        window_sec=60,
        detail="Слишком много запросов. Подождите немного.",
    )
    found = await run_in_threadpool(
        lambda: producer.lookup_saved_text(
            user_id=user["id"] if user else None,
            guest_id=None if user else guest_id,
            idea=req.idea,
            newer_than_id=(req.except_id or "").strip(),
        )
    )
    if found is None:
        return SavedTextResponse(ready=False)
    return SavedTextResponse(
        ready=True,
        success=True,
        production_id=found.production_id,
        plan=found.plan,
        title=found.title,
        lyrics=found.lyrics,
        style=found.style,
        message=found.message,
        reused=True,
    )


@app.post("/api/create-song", response_model=CreateSongResponse)
async def create_song(
    req: CreateSongRequest,
    request: Request,
    guest_id: str = Depends(get_guest_id),
    user: dict | None = Depends(get_optional_user),
):
    _assert_gen_rate(request, "music")
    _assert_own_voice_request(req, user)
    mode = ""
    paid_user_id: str | None = None
    balance: int | None = None
    story_book_id = (req.story_book_id or "").strip()
    story_claim_token = ""
    try:
        _assert_generation_capacity(user=user)
        # Пробная: лимит по IP (несколько аккаунтов с одной сети)
        if not story_book_id:
            mode_peek = generation_quota.resolve_mode(user=user, guest_id=guest_id)
            if mode_peek == "trial":
                beta_guards.assert_trial_ip_allowed(_client_ip(request))
        mode, balance, story_claim_token = _begin_generation(
            user=user, guest_id=guest_id, story_book_id=story_book_id
        )
        if mode == "trial":
            beta_guards.record_trial_ip(_client_ip(request))
        if user and mode == "paid":
            paid_user_id = user["id"]
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    try:
        producer.set_actor(
            user_id=user["id"] if user else None,
            guest_id=None if user else guest_id,
        )
        result = await run_in_threadpool(
            lambda: producer.create_song(
                req.idea,
                genre=req.genre,
                mood=req.mood,
                artist_ref=req.artist_ref,
                instrumental=req.instrumental,
                vocal_hint=req.vocal_hint,
                backing_vocal=req.backing_vocal,
                style_mode=req.style_mode,
                custom_description=req.custom_description,
                lyrics_engine=req.lyrics_engine,
                own_lyrics=req.own_lyrics,
                use_own_voice=req.use_own_voice,
            )
        )
        if mode == "paid" and result.production_id:
            generation_quota.mark_note_charged(result.production_id)
        elif mode == "story_gift" and result.production_id:
            story_max_bot.story.bind_song_gift_generation(
                story_book_id,
                generation_id=result.production_id,
                claim_token=story_claim_token,
            )
        if user and result.production_id:
            try:
                record_conversion(
                    user_id=user["id"],
                    target="song_started",
                    order_id=result.production_id,
                )
            except Exception:
                log.warning("attribution song_started failed for %s", result.production_id)
        if result.task_id:
            job_queue.enqueue_poll(
                task_id=result.task_id,
                production_id=result.production_id,
                music_provider=_music_provider_for_poll(
                    task_id=result.task_id,
                    production_id=result.production_id,
                ),
            )
        result.balance = balance
        result.generation_mode = mode
        return result
    except ValueError as exc:
        _refund_generation_start(
            mode=mode,
            user=user,
            guest_id=guest_id,
            paid_user_id=paid_user_id,
            story_book_id=story_book_id,
            story_claim_token=story_claim_token,
        )
        _note_no_song(exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        _refund_generation_start(
            mode=mode,
            user=user,
            guest_id=guest_id,
            paid_user_id=paid_user_id,
            story_book_id=story_book_id,
            story_claim_token=story_claim_token,
        )
        log.exception("create-song failed")
        _alert_owner_break("song", exc)
        raise HTTPException(
            status_code=500,
            detail=_generation_error_message(exc),
        ) from exc
    finally:
        producer.clear_actor()


@app.post("/api/music/start")
async def start_music(
    req: MusicStartRequest,
    request: Request,
    guest_id: str = Depends(get_guest_id),
    user: dict | None = Depends(get_optional_user),
):
    _assert_gen_rate(request, "music")
    _assert_own_voice_request(req, user)
    production_id = (req.production_id or "").strip()
    if production_id:
        production_id = await run_in_threadpool(
            lambda: producer.resolve_production_for_repeat(production_id)
        )

    mode = ""
    paid_user_id: str | None = None
    balance: int | None = None
    story_book_id = (req.story_book_id or "").strip()
    story_claim_token = ""
    try:
        _assert_generation_capacity(user=user)
        if not story_book_id:
            mode_peek = generation_quota.resolve_mode(user=user, guest_id=guest_id)
            if mode_peek == "trial":
                beta_guards.assert_trial_ip_allowed(_client_ip(request))
        mode, balance, story_claim_token = _begin_generation(
            user=user,
            guest_id=guest_id,
            production_id=production_id or None,
            story_book_id=story_book_id,
        )
        if mode == "trial":
            beta_guards.record_trial_ip(_client_ip(request))
        if user and mode == "paid":
            paid_user_id = user["id"]
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    try:
        producer.set_actor(
            user_id=user["id"] if user else None,
            guest_id=None if user else guest_id,
        )
        task_id = await run_in_threadpool(
            lambda: producer.start_music(
                production_id=production_id,
                lyrics=req.lyrics,
                style=req.style,
                title=req.title,
                plan=req.plan,
                idea=req.idea,
                genre=req.genre,
                mood=req.mood,
                artist_ref=req.artist_ref,
                vocal_hint=req.vocal_hint,
                backing_vocal=req.backing_vocal,
                use_own_voice=req.use_own_voice,
            )
        )
        bound_pid = production_id or ((history.get_by_task(task_id) or {}).get("id") or "")
        if mode == "paid" and bound_pid:
            generation_quota.mark_note_charged(bound_pid)
        elif mode == "story_gift" and bound_pid:
            story_max_bot.story.bind_song_gift_generation(
                story_book_id,
                generation_id=bound_pid,
                claim_token=story_claim_token,
            )
        job_queue.enqueue_poll(
            task_id=task_id,
            production_id=bound_pid,
            music_provider=_music_provider_for_poll(
                task_id=task_id,
                production_id=bound_pid,
            ),
        )
        return {
            "success": True,
            "task_id": task_id,
            "production_id": bound_pid,
            "balance": balance,
            "generation_mode": mode,
        }
    except ValueError as exc:
        _refund_generation_start(
            mode=mode,
            user=user,
            guest_id=guest_id,
            paid_user_id=paid_user_id,
            story_book_id=story_book_id,
            story_claim_token=story_claim_token,
        )
        _note_no_song(exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        _refund_generation_start(
            mode=mode,
            user=user,
            guest_id=guest_id,
            paid_user_id=paid_user_id,
            story_book_id=story_book_id,
            story_claim_token=story_claim_token,
        )
        log.exception("music start failed")
        _alert_owner_break("music", exc)
        raise HTTPException(
            status_code=500,
            detail=_generation_error_message(exc),
        ) from exc
    finally:
        producer.clear_actor()


@app.get("/api/voice")
async def own_voice_status(user: dict | None = Depends(get_optional_user)):
    return {"show": False}


@app.post("/api/voice/sample")
async def own_voice_sample(
    request: Request,
    audio: UploadFile = File(...),
    consent: str = Form(""),
    user: dict | None = Depends(get_optional_user),
):
    raise HTTPException(status_code=404, detail="Эта возможность выключена.")


@app.post("/api/voice/delete")
async def own_voice_delete(user: dict | None = Depends(get_optional_user)):
    raise HTTPException(status_code=404, detail="Эта возможность выключена.")


@app.post("/api/voice/phrase")
async def own_voice_phrase(
    request: Request,
    audio: UploadFile = File(...),
    user: dict | None = Depends(get_optional_user),
):
    raise HTTPException(status_code=404, detail="Эта возможность выключена.")


def _tracks_from_db_row(row) -> list[dict]:
    tracks: list[dict] = []
    pairs = [
        ("music_url_a", "image_url_a", "duration_a"),
        ("music_url_b", "image_url_b", "duration_b"),
    ]
    for idx, (url_key, image_key, duration_key) in enumerate(pairs):
        url = row[url_key] if row[url_key] else ""
        if not url:
            continue
        tracks.append(
            {
                "id": str(idx),
                "audio_url": url,
                "image_url": row[image_key] or "",
                "duration": float(row[duration_key] or 0),
            }
        )
    return tracks


def _music_status_from_db(
    *,
    task_id: str,
    row,
    production_id: str,
) -> MusicStatusResponse | None:
    if not row or row["status"] != "success":
        return None
    if not (row["music_url_a"] or row["music_url_b"]):
        return None
    purchased, prepaid = _generation_flags_after_success(production_id)
    safe_tracks = _sanitize_status_tracks(
        _tracks_from_db_row(row),
        production_id=production_id,
        purchased=purchased,
        prepaid=prepaid,
    )
    if not safe_tracks:
        return None
    return MusicStatusResponse(
        success=True,
        task_id=task_id,
        state="success",
        progress_hint="Готово!",
        tracks=safe_tracks,
        production_id=production_id,
        purchased=purchased,
        prepaid=prepaid,
    )


def _sanitize_status_tracks(
    tracks: list[dict],
    *,
    production_id: str,
    purchased: bool,
    prepaid: bool,
) -> list[dict]:
    cleaned = audio_access.sanitize_tracks(
        tracks,
        production_id=production_id,
        purchased=purchased,
        prepaid=prepaid,
    )
    return [TrackVariant.model_validate(item) for item in cleaned]


def _music_status_failed_from_db(
    *,
    task_id: str,
    row,
    production_id: str,
) -> MusicStatusResponse:
    purchased, prepaid = _generation_flags(production_id)
    return MusicStatusResponse(
        success=False,
        task_id=task_id,
        state="failed",
        progress_hint=row["progress_hint"] or "Генерация не удалась",
        fail_code=row["fail_code"] or "",
        fail_msg=row["fail_msg"] or "Не удалось создать трек",
        production_id=production_id,
        purchased=purchased,
        prepaid=prepaid,
    )


@app.get("/api/music/status/{task_id}", response_model=MusicStatusResponse)
async def music_status(
    task_id: str,
    guest_id: str = Depends(get_guest_id),
    user: dict | None = Depends(get_optional_user),
):
    try:
        production = history.get_by_task(task_id) or {}
        production_id = production.get("id", "")
        row = None
        if production_id:
            row = audio_access.get_generation_row(production_id)
            audio_access.assert_access(
                row,
                user_id=user["id"] if user else None,
                guest_id=guest_id,
            )

        job_queue.enqueue_poll(
            task_id=task_id,
            production_id=production_id,
            music_provider=_music_provider_for_poll(
                task_id=task_id,
                production_id=production_id,
            ),
        )

        if row and row["status"] != "success":
            await run_in_threadpool(
                lambda: music_poll_service.process_task(task_id)
            )
            if production_id:
                row = audio_access.get_generation_row(production_id)

        if row:
            if row["status"] == "failed":
                return _music_status_failed_from_db(
                    task_id=task_id,
                    row=row,
                    production_id=production_id,
                )
            cached = _music_status_from_db(
                task_id=task_id,
                row=row,
                production_id=production_id,
            )
            if cached:
                return cached

        progress_hint = "Создаём твой лучший трек..."
        if row and row["progress_hint"]:
            progress_hint = row["progress_hint"]

        return MusicStatusResponse(
            success=False,
            task_id=task_id,
            state="generating",
            progress_hint=progress_hint,
            production_id=production_id,
        )
    except HTTPException:
        raise
    except Exception as exc:
        log.exception("music status failed")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


def _helper_reply(message: str, context: str = "", brief: str = "", history=None) -> str:
    return consultant.reply(message, context, brief, history)


@app.get("/api/consultant/thread", response_model=HelperThreadResponse)
async def consultant_thread(
    conversation_id: str = "",
    guest_id: str = Depends(get_guest_id),
    user: dict | None = Depends(get_optional_user),
):
    _rate_or_429(
        f"helper:{guest_id}",
        limit=60,
        window_sec=60,
        detail="Слишком часто. Подождите минуту.",
    )
    try:
        data = await run_in_threadpool(
            lambda: helper_desk.view_thread(
                user_id=user["id"] if user else "",
                guest_id=guest_id,
                conversation_id=conversation_id,
                reply_fn=_helper_reply,
            )
        )
    except Exception:
        log.exception("helper thread failed")
        return HelperThreadResponse()
    return HelperThreadResponse(**data)


@app.post("/api/consultant/chat", response_model=ConsultantResponse)
async def consultant_chat(
    req: ConsultantRequest,
    guest_id: str = Depends(get_guest_id),
    user: dict | None = Depends(get_optional_user),
):
    _rate_or_429(
        f"helper:{guest_id}",
        limit=60,
        window_sec=60,
        detail="Слишком часто. Подождите минуту.",
    )
    message = (req.message or "").strip()
    if not message:
        return ConsultantResponse(
            success=True,
            reply=consultant.reply(""),
        )
    try:
        brief = messenger_service.get_brief_for_user(user["id"]) if user else ""
        data = await run_in_threadpool(
            lambda: helper_desk.accept_message(
                message=message,
                context=req.context,
                brief=brief,
                user_id=user["id"] if user else "",
                guest_id=guest_id,
                conversation_id=req.conversation_id,
                reply_fn=_helper_reply,
            )
        )
        return ConsultantResponse(
            success=True,
            reply=data.get("reply") or "",
            conversation_id=data.get("conversation_id") or "",
            wait_specialist=bool(data.get("wait_specialist")),
        )
    except Exception:
        log.exception("consultant failed")
        return ConsultantResponse(
            success=False,
            reply="Сейчас не могу ответить. Попробуйте переформулировать вопрос.",
        )


@app.post("/api/generate-lyrics")
async def generate_lyrics_endpoint(
    req: LyricsRequest,
    request: Request,
    guest_id: str = Depends(get_guest_id),
    user: dict | None = Depends(get_optional_user),
):
    _assert_gen_rate(request, "gen")
    try:
        _assert_can_generate(user=user, guest_id=guest_id)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    try:
        plan = await run_in_threadpool(
            lambda: prompt_builder.build_plan(
                req.prompt,
                genre=req.genre,
                mood=req.mood,
                vocal_hint=req.vocal,
            )
        )
        lyrics = await run_in_threadpool(
            lambda: prompt_builder.generate_lyrics(req.prompt, plan)
        )
        return {"success": True, "lyrics": lyrics}
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        log.exception("legacy lyrics failed")
        raise HTTPException(
            status_code=503,
            detail="Не получилось написать текст. Нажмите ещё раз.",
        ) from exc


@app.post("/api/generate-style")
async def generate_style_endpoint(
    req: StyleRequest,
    request: Request,
    guest_id: str = Depends(get_guest_id),
):
    _assert_gen_rate(request, "gen")
    idea = (req.idea or req.custom_description or "Song").strip()
    try:
        plan = prompt_builder.build_plan(
            idea,
            genre=req.genre,
            mood=req.mood,
            artist_ref=req.artist_ref,
            vocal_hint=req.vocal,
            backing_vocal=req.backing,
            style_mode=req.style_mode,
            custom_description=req.custom_description,
        )
        style = prompt_builder.build_style_via_ai(
            plan,
            artist_ref=req.artist_ref,
            style_mode=req.style_mode,
            custom_description=req.custom_description,
        )
        if req.backing:
            style += ", with backing vocals, harmonies"
        if req.vocal == "duet":
            style += ", male and female duet vocals"
        return {"success": True, "style": truncate(style, 950)}
    except Exception as exc:
        log.exception("legacy style failed")
        from backend.services.genre_resolver import resolve_genre

        genre_en, _ = resolve_genre(req.genre, idea)
        style = f"{genre_en}, {req.mood}"
        return {"success": False, "style": style}


@app.post("/api/generate-music")
async def generate_music_endpoint(
    req: MusicRequest,
    guest_id: str = Depends(get_guest_id),
):
    """Legacy endpoint: returns task_id immediately for polling."""
    if not LEGACY_API_ENABLED:
        raise HTTPException(status_code=410, detail="Endpoint отключён")
    from backend.models import ProductionPlan

    plan_data = req.plan or {}
    if plan_data:
        plan = ProductionPlan.model_validate(plan_data)
    else:
        plan = prompt_builder._fallback_plan(req.idea, vocal_hint=req.vocal)

    title = req.title or truncate(req.idea or "My Song", 75)
    try:
        task_ref = music_provider.create_task(
            lyrics=req.lyrics,
            style=req.style,
            title=title,
            plan=plan,
        )
        return {
            "success": True,
            "task_id": task_ref.task_id,
            "music_provider": task_ref.provider,
            "message": "Используйте GET /api/music/status/{task_id} для проверки статуса",
        }
    except Exception as exc:
        log.exception("legacy generate-music failed")
        raise HTTPException(status_code=500, detail=str(exc)) from exc