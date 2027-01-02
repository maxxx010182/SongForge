import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from backend.settings import DATA_DIR, DB_PATH, SQLITE_TIMEOUT_SEC


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with get_connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS generations (
                id TEXT PRIMARY KEY,
                task_id TEXT,
                created_at TEXT NOT NULL,
                idea TEXT,
                optimized_idea TEXT,
                title TEXT,
                lyrics TEXT,
                style TEXT,
                plan_json TEXT,
                status TEXT NOT NULL,
                music_url_a TEXT,
                music_url_b TEXT,
                image_url_a TEXT,
                image_url_b TEXT,
                duration_a REAL,
                duration_b REAL,
                fail_code TEXT,
                fail_msg TEXT,
                user_id TEXT,
                guest_id TEXT,
                purchased INTEGER NOT NULL DEFAULT 0,
                showcase_eligible INTEGER NOT NULL DEFAULT 1
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_generations_task_id ON generations(task_id)"
        )
        _migrate_generations_columns(conn)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_generations_user_id ON generations(user_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_generations_guest_id ON generations(guest_id)"
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT,
                display_name TEXT,
                balance INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_users_email ON users(email)"
        )
        # Миграция колонок users должна идти ПОСЛЕ создания таблицы —
        # иначе на свежей БД (новый сервер / восстановление) ALTER TABLE падает
        # с "no such table: users" и init_db() полностью не срабатывает.
        _migrate_users_columns(conn)

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_voices (
                user_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                sample_key TEXT NOT NULL DEFAULT '',
                phrase_key TEXT NOT NULL DEFAULT '',
                validate_task_id TEXT NOT NULL DEFAULT '',
                generate_task_id TEXT NOT NULL DEFAULT '',
                phrase_text TEXT NOT NULL DEFAULT '',
                voice_id TEXT NOT NULL DEFAULT '',
                fail_msg TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                consent_at TEXT NOT NULL DEFAULT ''
            )
            """
        )
        _migrate_voice_columns(conn)

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS auth_identities (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                provider TEXT NOT NULL,
                provider_user_id TEXT NOT NULL,
                metadata_json TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(provider, provider_user_id)
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS guest_sessions (
                guest_id TEXT PRIMARY KEY,
                generations_used INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS email_auth_codes (
                email TEXT PRIMARY KEY,
                code TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_library (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                generation_id TEXT NOT NULL,
                title TEXT,
                variant TEXT,
                audio_url TEXT,
                image_url TEXT,
                duration REAL,
                lyrics TEXT,
                genre TEXT,
                purchased_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_user_library_user_id ON user_library(user_id)"
        )
        _migrate_user_library_columns(conn)

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS gift_links (
                id TEXT PRIMARY KEY,
                library_id TEXT NOT NULL UNIQUE,
                user_id TEXT NOT NULL,
                occasion TEXT NOT NULL DEFAULT 'simple',
                to_line TEXT NOT NULL DEFAULT '',
                from_line TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_gift_links_user_id ON gift_links(user_id)"
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS payment_orders (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                package_id TEXT NOT NULL,
                notes_amount INTEGER NOT NULL,
                price_rub INTEGER NOT NULL,
                status TEXT NOT NULL,
                provider TEXT,
                provider_payment_id TEXT,
                created_at TEXT NOT NULL,
                paid_at TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_payment_orders_user ON payment_orders(user_id)"
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS admin_users (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL UNIQUE,
                role TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                invited_by TEXT,
                created_at TEXT NOT NULL,
                last_access_at TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_admin_users_role ON admin_users(role)"
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS admin_audit_log (
                id TEXT PRIMARY KEY,
                admin_user_id TEXT NOT NULL,
                action TEXT NOT NULL,
                target_type TEXT,
                target_id TEXT,
                details_json TEXT,
                ip_address TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_admin_audit_created ON admin_audit_log(created_at)"
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS track_likes (
                user_id TEXT NOT NULL,
                library_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (user_id, library_id)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_track_likes_library ON track_likes(library_id)"
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS track_comments (
                id TEXT PRIMARY KEY,
                library_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                text TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_track_comments_library ON track_comments(library_id)"
        )
        _migrate_engagement_columns(conn)

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ad_conversions (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                order_id TEXT NOT NULL DEFAULT '',
                target TEXT NOT NULL,
                yclid TEXT NOT NULL DEFAULT '',
                utm_source TEXT NOT NULL DEFAULT '',
                utm_medium TEXT NOT NULL DEFAULT '',
                utm_campaign TEXT NOT NULL DEFAULT '',
                price_rub REAL NOT NULL DEFAULT 0,
                currency TEXT NOT NULL DEFAULT 'RUB',
                event_ts INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ad_conversions_ts ON ad_conversions(event_ts DESC)"
        )
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_ad_conversions_dedup
            ON ad_conversions(target, order_id)
            WHERE order_id != ''
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS showcase_tracks (
                id TEXT PRIMARY KEY,
                generation_id TEXT NOT NULL,
                published_at TEXT NOT NULL,
                preview_url_a TEXT,
                preview_url_b TEXT,
                image_url TEXT,
                title TEXT,
                genre TEXT
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messenger_contacts (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                max_user_id TEXT,
                vk_user_id TEXT,
                tg_user_id TEXT,
                funnel_stage TEXT NOT NULL DEFAULT 'gate',
                brief TEXT NOT NULL DEFAULT '',
                brief_whom TEXT NOT NULL DEFAULT '',
                brief_mood TEXT NOT NULL DEFAULT '',
                brief_detail TEXT NOT NULL DEFAULT '',
                brief_lyrics TEXT NOT NULL DEFAULT '',
                brief_sound TEXT NOT NULL DEFAULT '',
                brief_voice TEXT NOT NULL DEFAULT '',
                last_channel TEXT NOT NULL DEFAULT '',
                max_chat_id TEXT,
                messages_ok INTEGER NOT NULL DEFAULT 0,
                stopped_at TEXT,
                blocked_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_messenger_contacts_max
            ON messenger_contacts(max_user_id)
            WHERE max_user_id IS NOT NULL AND TRIM(max_user_id) != ''
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_messenger_contacts_user ON messenger_contacts(user_id)"
        )
        _migrate_messenger_columns(conn)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messenger_consents (
                id TEXT PRIMARY KEY,
                contact_id TEXT NOT NULL,
                channel TEXT NOT NULL,
                kind TEXT NOT NULL,
                doc_version TEXT,
                created_at TEXT NOT NULL,
                details_json TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_messenger_consents_contact
            ON messenger_consents(contact_id)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messenger_followups (
                id TEXT PRIMARY KEY,
                contact_id TEXT NOT NULL,
                user_id TEXT,
                generation_id TEXT,
                kind TEXT NOT NULL,
                due_at TEXT NOT NULL,
                sent_at TEXT,
                canceled_at TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_messenger_followups_due "
            "ON messenger_followups(due_at)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS email_followups (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                generation_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                due_at TEXT NOT NULL,
                sent_at TEXT,
                canceled_at TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_email_followups_due "
            "ON email_followups(due_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_email_followups_gen "
            "ON email_followups(generation_id)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS image_cards (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                prompt TEXT NOT NULL,
                status TEXT NOT NULL,
                task_id TEXT NOT NULL DEFAULT '',
                image_url TEXT NOT NULL DEFAULT '',
                credits_spent INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                finished_at TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_image_cards_user
            ON image_cards(user_id, created_at)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS owner_events (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL,
                mailed_at TEXT,
                mail_tried_at TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS attempt_notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                user_id TEXT NOT NULL DEFAULT '',
                guest_id TEXT NOT NULL DEFAULT '',
                step TEXT NOT NULL,
                outcome TEXT NOT NULL,
                brief TEXT NOT NULL DEFAULT '',
                detail TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_attempt_notes_created
            ON attempt_notes(created_at)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS request_chain (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                chain_id TEXT NOT NULL,
                production_id TEXT NOT NULL DEFAULT '',
                user_id TEXT NOT NULL DEFAULT '',
                guest_id TEXT NOT NULL DEFAULT '',
                step TEXT NOT NULL,
                model TEXT NOT NULL DEFAULT '',
                outcome TEXT NOT NULL DEFAULT '',
                line TEXT NOT NULL DEFAULT '',
                body TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_request_chain_created
            ON request_chain(created_at)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_request_chain_chain
            ON request_chain(chain_id)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_request_chain_production
            ON request_chain(production_id)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS helper_chats (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL DEFAULT '',
                guest_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                specialist_at TEXT NOT NULL DEFAULT '',
                last_context TEXT NOT NULL DEFAULT '',
                last_brief TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS helper_lines (
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                role TEXT NOT NULL,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_helper_lines_chat
            ON helper_lines(conversation_id, created_at)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS helper_owner (
                max_user_id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                mode TEXT NOT NULL,
                draft TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """
        )
        _migrate_helper_columns(conn)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS broadcasts (
                id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                created_by TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                text TEXT NOT NULL,
                image_name TEXT NOT NULL DEFAULT '',
                image_payload TEXT NOT NULL DEFAULT '',
                audience INTEGER NOT NULL DEFAULT 0,
                sent INTEGER NOT NULL DEFAULT 0,
                failed INTEGER NOT NULL DEFAULT 0,
                skipped INTEGER NOT NULL DEFAULT 0,
                error TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS broadcast_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                broadcast_id TEXT NOT NULL,
                max_user_id TEXT NOT NULL,
                status TEXT NOT NULL,
                error TEXT NOT NULL DEFAULT '',
                sent_at TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_broadcast_jobs_user
            ON broadcast_jobs(broadcast_id, max_user_id)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_broadcast_jobs_pending
            ON broadcast_jobs(broadcast_id, status)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_images (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'general',
                generation_id TEXT NOT NULL DEFAULT '',
                template_id TEXT NOT NULL DEFAULT '',
                user_prompt TEXT NOT NULL DEFAULT '',
                enhanced_prompt TEXT NOT NULL DEFAULT '',
                model TEXT NOT NULL,
                aspect_ratio TEXT NOT NULL DEFAULT '1:1',
                resolution TEXT NOT NULL DEFAULT '1K',
                output_format TEXT NOT NULL DEFAULT 'original',
                brushes_spent INTEGER NOT NULL DEFAULT 0,
                used_free_cover INTEGER NOT NULL DEFAULT 0,
                has_references INTEGER NOT NULL DEFAULT 0,
                card_text TEXT NOT NULL DEFAULT '',
                ref_file_ids_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'drawing',
                souz_job_id TEXT NOT NULL DEFAULT '',
                image_url TEXT NOT NULL DEFAULT '',
                preview_url TEXT NOT NULL DEFAULT '',
                error_message TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                finished_at TEXT NOT NULL DEFAULT ''
            )
            """
        )
        _migrate_studio_images_columns(conn)
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_studio_images_user
            ON studio_images(user_id, created_at)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_studio_images_generation
            ON studio_images(generation_id)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS art_exhibition (
                id TEXT PRIMARY KEY,
                studio_image_id TEXT UNIQUE,
                user_id TEXT NOT NULL DEFAULT '',
                is_seed INTEGER NOT NULL DEFAULT 0,
                seed_slug TEXT UNIQUE,
                author_name TEXT NOT NULL DEFAULT 'Мастерская',
                title TEXT NOT NULL DEFAULT '',
                kind TEXT NOT NULL DEFAULT 'gift_card',
                template_id TEXT NOT NULL DEFAULT '',
                aspect_ratio TEXT NOT NULL DEFAULT '3:4',
                prompt TEXT NOT NULL DEFAULT '',
                card_text TEXT NOT NULL DEFAULT '',
                image_url TEXT NOT NULL,
                preview_url TEXT NOT NULL DEFAULT '',
                is_gif INTEGER NOT NULL DEFAULT 0,
                moderation_status TEXT NOT NULL DEFAULT 'approved',
                moderation_reason TEXT NOT NULL DEFAULT '',
                moderation_tier TEXT NOT NULL DEFAULT '',
                has_references INTEGER NOT NULL DEFAULT 0,
                suggest_photo INTEGER NOT NULL DEFAULT 0,
                public_consent_at TEXT NOT NULL DEFAULT '',
                public_consent_ip TEXT NOT NULL DEFAULT '',
                likes INTEGER NOT NULL DEFAULT 0,
                reports_count INTEGER NOT NULL DEFAULT 0,
                featured_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                published_at TEXT NOT NULL
            )
            """
        )
        _migrate_art_exhibition_columns(conn)
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_art_exhibition_status_pub
            ON art_exhibition(moderation_status, featured_order DESC, published_at DESC)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_art_exhibition_user
            ON art_exhibition(user_id)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS art_exhibition_likes (
                id TEXT PRIMARY KEY,
                exhibition_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(exhibition_id, user_id)
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_art_exhibition_likes_ex
            ON art_exhibition_likes(exhibition_id)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS art_exhibition_reports (
                id TEXT PRIMARY KEY,
                exhibition_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                UNIQUE(exhibition_id, user_id)
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_art_exhibition_reports_ex
            ON art_exhibition_reports(exhibition_id)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS brush_transactions (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                delta_brushes INTEGER NOT NULL,
                delta_notes INTEGER NOT NULL DEFAULT 0,
                reason TEXT NOT NULL,
                ref_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_brush_transactions_user
            ON brush_transactions(user_id, created_at)
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS story_contacts (
                id TEXT PRIMARY KEY,
                max_user_id TEXT NOT NULL UNIQUE,
                max_chat_id TEXT NOT NULL DEFAULT '',
                name TEXT NOT NULL DEFAULT '',
                consent_at TEXT NOT NULL DEFAULT '',
                funnel_stage TEXT NOT NULL DEFAULT 'idle',
                draft_json TEXT NOT NULL DEFAULT '{}',
                active_book_id TEXT NOT NULL DEFAULT '',
                free_covers_used INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS story_books (
                id TEXT PRIMARY KEY,
                contact_id TEXT NOT NULL,
                max_user_id TEXT NOT NULL,
                status TEXT NOT NULL,
                hero_name TEXT NOT NULL DEFAULT '',
                age_id TEXT NOT NULL DEFAULT '',
                theme_id TEXT NOT NULL DEFAULT '',
                plot_id TEXT NOT NULL DEFAULT '',
                style_id TEXT NOT NULL DEFAULT '',
                facts TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                moral TEXT NOT NULL DEFAULT '',
                hero_visual TEXT NOT NULL DEFAULT '',
                photo_path TEXT NOT NULL DEFAULT '',
                cover_path TEXT NOT NULL DEFAULT '',
                story_json TEXT NOT NULL DEFAULT '{}',
                pages_json TEXT NOT NULL DEFAULT '[]',
                pdf_paths_json TEXT NOT NULL DEFAULT '{}',
                rerolls_used INTEGER NOT NULL DEFAULT 0,
                page_rerolls_used INTEGER NOT NULL DEFAULT 0,
                price_rub INTEGER NOT NULL DEFAULT 399,
                order_id TEXT NOT NULL DEFAULT '',
                paid_at TEXT NOT NULL DEFAULT '',
                song_generation_id TEXT NOT NULL DEFAULT '',
                song_claimed_at TEXT NOT NULL DEFAULT '',
                nudge_stage INTEGER NOT NULL DEFAULT 0,
                next_nudge_at TEXT,
                fail_msg TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_story_books_contact ON story_books(contact_id, created_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_story_books_status ON story_books(status)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_story_books_nudge ON story_books(next_nudge_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_story_books_order ON story_books(order_id)"
        )
        _migrate_story_books_columns(conn)

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS story_temp_refs (
                token TEXT PRIMARY KEY,
                file_path TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )

def _migrate_story_books_columns(conn: sqlite3.Connection) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(story_books)")}
    if "page_rerolls_used" not in existing:
        conn.execute(
            "ALTER TABLE story_books ADD COLUMN page_rerolls_used INTEGER NOT NULL DEFAULT 0"
        )
    if "song_generation_id" not in existing:
        conn.execute(
            "ALTER TABLE story_books ADD COLUMN song_generation_id TEXT NOT NULL DEFAULT ''"
        )
    if "song_claimed_at" not in existing:
        conn.execute(
            "ALTER TABLE story_books ADD COLUMN song_claimed_at TEXT NOT NULL DEFAULT ''"
        )


def _migrate_studio_images_columns(conn: sqlite3.Connection) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(studio_images)")}
    if "has_references" not in existing:
        conn.execute(
            "ALTER TABLE studio_images ADD COLUMN has_references INTEGER NOT NULL DEFAULT 0"
        )
    if "card_text" not in existing:
        conn.execute(
            "ALTER TABLE studio_images ADD COLUMN card_text TEXT NOT NULL DEFAULT ''"
        )


def _migrate_art_exhibition_columns(conn: sqlite3.Connection) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(art_exhibition)")}
    additions = {
        "has_references": "INTEGER NOT NULL DEFAULT 0",
        "suggest_photo": "INTEGER NOT NULL DEFAULT 0",
        "public_consent_at": "TEXT NOT NULL DEFAULT ''",
        "public_consent_ip": "TEXT NOT NULL DEFAULT ''",
    }
    for col, col_type in additions.items():
        if col not in existing:
            conn.execute(f"ALTER TABLE art_exhibition ADD COLUMN {col} {col_type}")


def _migrate_user_library_columns(conn: sqlite3.Connection) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(user_library)")}
    if "published_at" not in existing:
        conn.execute("ALTER TABLE user_library ADD COLUMN published_at TEXT")
    if "likes" not in existing:
        conn.execute(
            "ALTER TABLE user_library ADD COLUMN likes INTEGER NOT NULL DEFAULT 0"
        )
    if "published_author_name" not in existing:
        conn.execute("ALTER TABLE user_library ADD COLUMN published_author_name TEXT")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_user_library_published ON user_library(published_at)"
    )


def _migrate_voice_columns(conn: sqlite3.Connection) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(user_voices)")}
    if "consent_at" not in existing:
        conn.execute(
            "ALTER TABLE user_voices ADD COLUMN consent_at TEXT NOT NULL DEFAULT ''"
        )


def _migrate_users_columns(conn: sqlite3.Connection) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    if "avatar_url" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN avatar_url TEXT")
    if "trial_generations_used" not in existing:
        conn.execute(
            "ALTER TABLE users ADD COLUMN trial_generations_used INTEGER NOT NULL DEFAULT 0"
        )
        conn.execute(
            """
            UPDATE users
            SET trial_generations_used = 1
            WHERE id IN (
                SELECT DISTINCT user_id FROM generations
                WHERE user_id IS NOT NULL AND user_id != ''
            )
            """
        )
    if "is_persona" not in existing:
        conn.execute(
            "ALTER TABLE users ADD COLUMN is_persona INTEGER NOT NULL DEFAULT 0"
        )
    if "last_seen_at" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN last_seen_at TEXT")
    if "theme" not in existing:
        conn.execute(
            "ALTER TABLE users ADD COLUMN theme TEXT NOT NULL DEFAULT 'classic'"
        )
    conn.execute(
        "UPDATE users SET theme = 'classic' WHERE theme IS NULL OR TRIM(theme) = ''"
    )
    if "nickname_confirmed" not in existing:
        conn.execute(
            "ALTER TABLE users ADD COLUMN nickname_confirmed INTEGER NOT NULL DEFAULT 0"
        )
        conn.execute(
            """
            UPDATE users
            SET nickname_confirmed = 1
            WHERE COALESCE(is_persona, 0) = 0
            """
        )
        _dedupe_real_user_display_names(conn)
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_users_display_name_unique
            ON users(LOWER(display_name))
            WHERE COALESCE(is_persona, 0) = 0
              AND display_name IS NOT NULL
              AND TRIM(display_name) != ''
            """
        )
    if "image_credits" not in existing:
        conn.execute(
            "ALTER TABLE users ADD COLUMN image_credits INTEGER NOT NULL DEFAULT 0"
        )
    if "brushes" not in existing:
        conn.execute(
            "ALTER TABLE users ADD COLUMN brushes INTEGER NOT NULL DEFAULT 0"
        )
    if "consent_at" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN consent_at TEXT")
    if "consent_version" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN consent_version TEXT")
    if "email_unsubscribed" not in existing:
        conn.execute(
            "ALTER TABLE users ADD COLUMN email_unsubscribed INTEGER NOT NULL DEFAULT 0"
        )
    attrib_cols = {
        "last_yclid": "TEXT",
        "last_utm_source": "TEXT",
        "last_utm_medium": "TEXT",
        "last_utm_campaign": "TEXT",
        "last_utm_content": "TEXT",
        "last_utm_term": "TEXT",
        "last_landing_path": "TEXT",
        "last_attribution_at": "TEXT",
    }
    for col_name, col_type in attrib_cols.items():
        if col_name not in existing:
            conn.execute(f"ALTER TABLE users ADD COLUMN {col_name} {col_type}")


def _dedupe_real_user_display_names(conn: sqlite3.Connection) -> None:
    """Развести дубли display_name у реальных пользователей перед UNIQUE-индексом."""
    rows = conn.execute(
        """
        SELECT id, display_name
        FROM users
        WHERE COALESCE(is_persona, 0) = 0
        ORDER BY created_at ASC, id ASC
        """
    ).fetchall()
    seen: dict[str, str] = {}
    for row in rows:
        raw = (row["display_name"] or "").strip()
        if not raw:
            continue
        key = raw.casefold()
        if key not in seen:
            seen[key] = row["id"]
            continue
        base = raw
        suffix = 2
        while suffix < 1000:
            candidate = f"{base}_{suffix}"
            cand_key = candidate.casefold()
            if cand_key not in seen:
                conn.execute(
                    "UPDATE users SET display_name = ? WHERE id = ?",
                    (candidate, row["id"]),
                )
                seen[cand_key] = row["id"]
                break
            suffix += 1


def _migrate_helper_columns(conn: sqlite3.Connection) -> None:
    chat_cols = {row[1] for row in conn.execute("PRAGMA table_info(helper_chats)")}
    if "source_bot" not in chat_cols:
        conn.execute(
            "ALTER TABLE helper_chats ADD COLUMN source_bot TEXT NOT NULL DEFAULT ''"
        )
    if "reply_max_user_id" not in chat_cols:
        conn.execute(
            "ALTER TABLE helper_chats ADD COLUMN reply_max_user_id TEXT NOT NULL DEFAULT ''"
        )
    owner_cols = {row[1] for row in conn.execute("PRAGMA table_info(helper_owner)")}
    if "source_bot" not in owner_cols:
        conn.execute(
            "ALTER TABLE helper_owner ADD COLUMN source_bot TEXT NOT NULL DEFAULT ''"
        )


def _migrate_messenger_columns(conn: sqlite3.Connection) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(messenger_contacts)")}
    if "segment" not in existing:
        conn.execute(
            "ALTER TABLE messenger_contacts ADD COLUMN segment TEXT NOT NULL DEFAULT ''"
        )
    if "occasion_key" not in existing:
        conn.execute(
            "ALTER TABLE messenger_contacts ADD COLUMN occasion_key TEXT NOT NULL DEFAULT ''"
        )
    if "nudge_step" not in existing:
        conn.execute(
            "ALTER TABLE messenger_contacts ADD COLUMN nudge_step INTEGER NOT NULL DEFAULT 0"
        )
    if "next_nudge_at" not in existing:
        conn.execute(
            "ALTER TABLE messenger_contacts ADD COLUMN next_nudge_at TEXT"
        )
    if "last_site_at" not in existing:
        conn.execute("ALTER TABLE messenger_contacts ADD COLUMN last_site_at TEXT")
    if "brief_detail" not in existing:
        conn.execute(
            "ALTER TABLE messenger_contacts ADD COLUMN brief_detail TEXT NOT NULL DEFAULT ''"
        )
    if "brief_lyrics" not in existing:
        conn.execute(
            "ALTER TABLE messenger_contacts ADD COLUMN brief_lyrics TEXT NOT NULL DEFAULT ''"
        )
    if "brief_sound" not in existing:
        conn.execute(
            "ALTER TABLE messenger_contacts ADD COLUMN brief_sound TEXT NOT NULL DEFAULT ''"
        )
    if "brief_voice" not in existing:
        conn.execute(
            "ALTER TABLE messenger_contacts ADD COLUMN brief_voice TEXT NOT NULL DEFAULT ''"
        )
    if "funnel_await" not in existing:
        conn.execute(
            "ALTER TABLE messenger_contacts ADD COLUMN funnel_await TEXT NOT NULL DEFAULT ''"
        )
    if "brief_genre" not in existing:
        conn.execute(
            "ALTER TABLE messenger_contacts ADD COLUMN brief_genre TEXT NOT NULL DEFAULT ''"
        )
    if "tz_name" not in existing:
        conn.execute(
            "ALTER TABLE messenger_contacts ADD COLUMN tz_name TEXT NOT NULL DEFAULT ''"
        )
    if "nudge_anchor_at" not in existing:
        conn.execute("ALTER TABLE messenger_contacts ADD COLUMN nudge_anchor_at TEXT")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messenger_nudge ON messenger_contacts(next_nudge_at)"
    )


def _migrate_engagement_columns(conn: sqlite3.Connection) -> None:
    like_cols = {row[1] for row in conn.execute("PRAGMA table_info(track_likes)")}
    if "is_seed" not in like_cols:
        conn.execute(
            "ALTER TABLE track_likes ADD COLUMN is_seed INTEGER NOT NULL DEFAULT 0"
        )

    comment_cols = {row[1] for row in conn.execute("PRAGMA table_info(track_comments)")}
    if "is_seed" not in comment_cols:
        conn.execute(
            "ALTER TABLE track_comments ADD COLUMN is_seed INTEGER NOT NULL DEFAULT 0"
        )


def _migrate_generations_columns(conn: sqlite3.Connection) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(generations)")}
    additions = {
        "user_id": "TEXT",
        "guest_id": "TEXT",
        "purchased": "INTEGER NOT NULL DEFAULT 0",
        "showcase_eligible": "INTEGER NOT NULL DEFAULT 1",
        "note_charged": "INTEGER NOT NULL DEFAULT 0",
        "progress_hint": "TEXT",
        "storage_synced": "INTEGER NOT NULL DEFAULT 0",
        "storage_attempts": "INTEGER NOT NULL DEFAULT 0",
        "storage_next_try": "TEXT",
        "cover_synced": "INTEGER NOT NULL DEFAULT 0",
        "cover_attempts": "INTEGER NOT NULL DEFAULT 0",
        "cover_next_try": "TEXT",
        "music_provider": "TEXT NOT NULL DEFAULT 'apipass'",
        "previewed_at": "TEXT",
        "prior_task_id": "TEXT",
        "music_fallback": "INTEGER NOT NULL DEFAULT 0",
        "free_cover_used": "INTEGER NOT NULL DEFAULT 0",
        "story_book_id": "TEXT NOT NULL DEFAULT ''",
    }
    for column, col_type in additions.items():
        if column not in existing:
            conn.execute(f"ALTER TABLE generations ADD COLUMN {column} {col_type}")


def _configure_connection(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute(f"PRAGMA busy_timeout={int(SQLITE_TIMEOUT_SEC * 1000)}")


@contextmanager
def get_connection():
    conn = sqlite3.connect(DB_PATH, timeout=SQLITE_TIMEOUT_SEC)
    conn.row_factory = sqlite3.Row
    _configure_connection(conn)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def dumps_json(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False)