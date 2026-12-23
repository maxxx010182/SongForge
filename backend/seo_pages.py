"""SEO-страницы под популярные поводы и динамический sitemap.xml для sozdaipesnu.ru."""

from __future__ import annotations

import html as _html
import json
import urllib.parse
from typing import Any

from backend.database.db import get_connection


def _esc(val: str) -> str:
    return _html.escape((val or "").strip(), quote=True)


SEO_PAGES: dict[str, dict[str, Any]] = {
    "pesnya-na-den-rozhdeniya": {
        "title": "Песня в подарок на день рождения на заказ за 3 минуты — СоздайСвоюПесню",
        "h1": "Персональная песня на день рождения с именем и историей",
        "description": (
            "Создай уникальную песню в подарок на день рождения за пару минут: с именем именинника, "
            "общими шутками и душевным припевом. Первое демо бесплатно, полные треки от 149 ₽."
        ),
        "lead": (
            "Необычный подарок, от которого улыбаются и пускают слезу: опишите именинника и пару "
            "жизненных моментов, а студия напишет стихи и запишет 2 полных трека с живым вокалом."
        ),
        "cta_label": "Создать песню на день рождения",
        "cta_href": "/?idea=%D0%9F%D0%B5%D1%81%D0%BD%D1%8F%20%D0%BD%D0%B0%20%D0%B4%D0%B5%D0%BD%D1%8C%20%D1%80%D0%BE%D0%B6%D0%B4%D0%B5%D0%BD%D0%B8%D1%8F%20%D0%BB%D1%8E%D0%B1%D0%B8%D0%BC%D0%BE%D0%BC%D1%83%20%D1%87%D0%B5%D0%BB%D0%BE%D0%B2%D0%B5%D0%BA%D1%83%2C%20%D1%81%20%D0%B8%D0%BC%D0%B5%D0%BD%D0%B5%D0%BC%20%D0%B8%20%D1%82%D1%91%D0%BF%D0%BB%D1%8B%D0%BC%D0%B8%20%D0%BF%D0%BE%D0%B6%D0%B5%D0%BB%D0%B0%D0%BD%D0%B8%D1%8F%D0%BC%D0%B8",
        "secondary_label": "Сделать открытку по фото к песне",
        "secondary_href": "/?view=art",
        "kind": "song",
        "ideas": [
            {
                "label": "Лучшей подруге с юмором",
                "text": "Весёлая поп-песня на день рождения лучшей подруге Ане: кофе по утрам, поездки на дачу и мечты о море",
            },
            {
                "label": "Папе или мужу на юбилей",
                "text": "Тёплый русский рок на юбилей папы Сергея: рыбалка, золотые руки, семейные ужины и гордость за него",
            },
            {
                "label": "Коллеге или боссу",
                "text": "Энергичный драйвовый поп для коллеги Максима: кофемашина, дедлайны и лучший тимлид в офисе",
            },
        ],
        "faq": [
            (
                "Сколько стоит создать песню на день рождения?",
                "Первое демо для новичков после входа — бесплатно (можно послушать отрывок 1:30). Полный выкуп обоих вариантов песни стоит 1 ноту (149 ₽).",
            ),
            (
                "Можно ли добавить имя именинника и личные факты в текст?",
                "Да, просто напишите имя, возраст, привычки или смешную историю в поле идеи — AI-продюсер органично вплетёт всё в куплеты и припев, а текст можно отредактировать перед записью.",
            ),
            (
                "Как подарить готовую песню имениннику?",
                "Скачайте MP3 к себе или отправьте красивую подарочную ссылку с поздравлением и бесплатной обложкой прямо в Telegram, МАКС или ВКонтакте.",
            ),
        ],
    },
    "pesnya-na-svadbu": {
        "title": "Песня на свадьбу на заказ — подарок молодожёнам, от невесты или родителей",
        "h1": "Персональная песня на свадьбу по вашей истории любви",
        "description": (
            "Напишем и споём уникальную песню на свадьбу за 3 минуты: история знакомства, имена "
            "жениха и невесты, любой музыкальный стиль. Демо бесплатно, 2 полных варианта — 149 ₽."
        ),
        "lead": (
            "Подарок для первого танца, сюрприз от невесты жениху или трогательное поздравление от "
            "родителей и друзей — песня, в которой каждое слово про вашу пару."
        ),
        "cta_label": "Создать песню на свадьбу",
        "cta_href": "/?idea=%D0%A0%D0%BE%D0%BC%D0%B0%D0%BD%D1%82%D0%B8%D1%87%D0%BD%D0%B0%D1%8F%20%D0%BF%D0%B5%D1%81%D0%BD%D1%8F%20%D0%BD%D0%B0%20%D1%81%D0%B2%D0%B0%D0%B4%D1%8C%D0%B1%D1%83%20%D0%BF%D1%80%D0%BE%20%D0%BF%D0%B5%D1%80%D0%B2%D1%83%D1%8E%20%D0%B2%D1%81%D1%82%D1%80%D0%B5%D1%87%D1%83%20%D0%B8%20%D1%81%D1%87%D0%B0%D1%81%D1%82%D0%BB%D0%B8%D0%B2%D0%BE%D0%B5%20%D0%B1%D1%83%D0%B4%D1%83%D1%89%D0%B5%D0%B5%20%D0%BF%D0%B0%D1%80%D1%8B",
        "secondary_label": "Создать свадебную открытку по фото",
        "secondary_href": "/?view=art",
        "kind": "song",
        "ideas": [
            {
                "label": "Песня-сюрприз от невесты жениху",
                "text": "Нежная поп-баллада от невесты для жениха Димы: как познакомились под дождём, смеялись до утра и выбрали быть вместе навсегда",
            },
            {
                "label": "Подарок от свидетелей и друзей",
                "text": "Зажигательный поп-дэнс на свадьбу от друзей: про общие путешествия, тосты до рассвета и счастливую семью",
            },
            {
                "label": "Трогательный трек от родителей",
                "text": "Душевная лирическая песня на свадьбу дочери от мамы и папы: детские воспоминания, благословение и тепло семейного очага",
            },
        ],
        "faq": [
            (
                "Подойдёт ли трек для первого танца молодых?",
                "Да, в Расширенном режиме можно задать медленный темп (баллада, поп, акустика) и выбрать женский, мужской или дуэтный вокал.",
            ),
            (
                "Что если мне не понравится первый текст песни?",
                "Текст можно редактировать вручную сколько угодно раз и бесплатно перегенерировать до запуска музыки.",
            ),
            (
                "Сколько готовится песня на свадьбу?",
                "Текст собирается за 10–15 секунд, а запись сразу двух вариантов полной песни занимает около 3–4 минут.",
            ),
        ],
    },
    "pesnya-mame-i-blizkim": {
        "title": "Песня маме, мужу, жене или любимым на заказ — СоздайСвоюПесню",
        "h1": "Душевная песня для самых близких — маме, мужу, жене или другу",
        "description": (
            "Создайте трогательную песню про маму, любимого мужа или жену за пару минут. Имена, "
            "тёплые воспоминания, живой русский вокал и бесплатная обложка к каждому треку."
        ),
        "lead": (
            "Слова, которые сложно сказать вслух за праздничным столом, легко спеть. Соберите "
            "историю вашей семьи в личный музыкальный подарок, который сохранят навсегда."
        ),
        "cta_label": "Создать песню близкому человеку",
        "cta_href": "/?idea=%D0%A2%D1%80%D0%BE%D0%B3%D0%B0%D1%82%D0%B5%D0%BB%D1%8C%D0%BD%D0%B0%D1%8F%20%D0%B4%D1%83%D1%88%D0%B5%D0%B2%D0%BD%D0%B0%D1%8F%20%D0%BF%D0%B5%D1%81%D0%BD%D1%8F%20%D0%BB%D1%8E%D0%B1%D0%B8%D0%BC%D0%BE%D0%B9%20%D0%BC%D0%B0%D0%BC%D0%B5%2C%20%D1%81%20%D0%B1%D0%BB%D0%B0%D0%B3%D0%BE%D0%B4%D0%B0%D1%80%D0%BD%D0%BE%D1%81%D1%82%D1%8C%D1%8E%20%D0%B7%D0%B0%20%D0%B7%D0%B0%D0%B1%D0%BE%D1%82%D1%83%20%D0%B8%20%D1%82%D0%B5%D0%BF%D0%BB%D0%BE",
        "secondary_label": "Открыть МузПлощадку с примерами",
        "secondary_href": "/?view=explore",
        "kind": "song",
        "ideas": [
            {
                "label": "Тёплая песня маме",
                "text": "Нежная акустическая песня для мамы: запах утренних блинчиков, забота, поддержка в любую минуту и спасибо за детство",
            },
            {
                "label": "Романтичное признание мужу",
                "text": "Романтичная современная поп-песня мужу: без повода, просто чтобы напомнить о нашей первой встрече и любви",
            },
            {
                "label": "Любимой девушке или жене",
                "text": "Чувственная песня жене на годовщину: про наш дом, смех, маленькие традиции и мечты на годы вперёд",
            },
        ],
        "faq": [
            (
                "Можно ли использовать свой готовый текст или стихи?",
                "Да, в студии можно переключиться в режим собственного текста — сервис подберёт аранжировку и споёт именно ваши строки.",
            ),
            (
                "Могу ли я получить красивую обложку к песне?",
                "Да! К каждой выкупленной песне вы можете бесплатно сгенерировать уникальную квадратную обложку в Арт-студии.",
            ),
            (
                "Если демо не оплачивать сразу, оно пропадёт?",
                "Нет, неоплаченное демо хранится 14 дней в личном кабинете, чтобы вы успели послушать и выкупить оба варианта в любой момент.",
            ),
        ],
    },
    "art-po-foto": {
        "title": "Создать открытку или мем по фото с ИИ онлайн — Арт-студия СоздайСвоюПесню",
        "h1": "Арт-студия: прикольные открытки, постеры и мемы по вашему фото",
        "description": (
            "Загрузите своё фото и превратите его в праздничную открытку, ретро-плакат или мем с "
            "ровными надписями на русском. Готовые шедевры на Арт-выставке в 1 клик!"
        ),
        "lead": (
            "Обычные картинки из сети уже никто не открывает. Прикрепите фото себя или друзей, "
            "выберите стиль на Арт-выставке кнопкой «Сделать похожее» и получите вау-открытку за 30 секунд."
        ),
        "cta_label": "Открыть Арт-студию",
        "cta_href": "/?view=art",
        "secondary_label": "Создать песню к открытке",
        "secondary_href": "/?view=create",
        "kind": "art",
        "ideas": [
            {
                "label": "Зимний мем у костра с фото",
                "text": "Весёлый парень в зимней куртке и шарфе со смеющимся козлом у новогоднего костра, деревянный сруб, тёплый свет, надпись «Пусть жизнь будет огонь»",
            },
            {
                "label": "Ретро-плакат к празднику",
                "text": "Стилизованный ретро-плакат в духе 60-х, яркая праздничная героиня с бокалом у ёлки и крупный заголовок на русском",
            },
            {
                "label": "Именная открытка на день рождения",
                "text": "Эффектная открытка-постер на день рождения в золотых огнях, харизматичный именинник с тортом и бокалом, надпись «Сегодня можно всё!»",
            },
        ],
        "faq": [
            (
                "Что делать с фотографией пользователя? Безопасно ли загружать личное фото?",
                "Фотография используется исключительно в момент генерации открытки по вашему запросу, не хранится у внешнего генератора и автоматически удаляется после создания картинки в соответствии с 152-ФЗ.",
            ),
            (
                "Нужно ли уметь писать сложные промпты?",
                "Нет — встроенный AI-помощник сам превращает короткую русскую фразу в детальный сценарий, а на Арт-выставке любой шедевр можно повторить кнопкой «Сделать похожее».",
            ),
            (
                "Сколько стоят открытки в Арт-студии?",
                "Внутри работает удобный баланс Кистей: 1 Нота легко обменивается на 20 Кистей в кабинете, а первая обложка к каждой вашей песне делается бесплатно.",
            ),
        ],
    },
    "zhivaya-gif-pozdravlenie": {
        "title": "Живая открытка GIF и песня в подарок ссылкой — СоздайСвоюПесню",
        "h1": "Живые анимированные открытки GIF и музыкальные подарки ссылкой",
        "description": (
            "Создайте живую открытку-GIF с мерцающими огнями, падающим снегом и музыкой. Поздравляйте "
            "в Telegram, МАКС и ВКонтакте одной красивой ссылкой."
        ),
        "lead": (
            "Объедините персональную песню и яркую анимированную открытку в одном поздравлении: "
            "адресат открывает ссылку, видит красивую обложку, тёплые слова и сразу слышит свой трек."
        ),
        "cta_label": "Создать живую открытку",
        "cta_href": "/?view=art",
        "secondary_label": "Собрать песню-подарок",
        "secondary_href": "/?view=create",
        "kind": "art",
        "ideas": [
            {
                "label": "Живая новогодняя открытка",
                "text": "Уютное зимнее окно с видом на украшенный город, мерцающая гирлянда, свечи и падающий золотой снег",
            },
            {
                "label": "Праздничный букет для мамы",
                "text": "Анимированная романтичная открытка с аркой из нежных пионов, мягким вечерним светом и мерцающими огоньками",
            },
            {
                "label": "Бенгальские огни на ДР",
                "text": "Торт со сверкающими свечами и бенгальскими огнями на фоне праздничного салюта в тёплых золотых тонах",
            },
        ],
        "faq": [
            (
                "Откроется ли живая открытка в Telegram, МАКС и ВКонтакте?",
                "Да, готовый GIF можно скачать и отправить прямо в чат, а музыкальный подарок открывается по прямой веб-ссылке с красивым превью на любом телефоне.",
            ),
            (
                "Как объединить песню и свою обложку?",
                "Создайте песню в Студии, выберите «Своя обложка» (бесплатно к каждой выкупленной песне), а затем нажмите «Отправить как подарок».",
            ),
        ],
    },
    "novogodnee-pozdravlenie": {
        "title": "Оригинальное новогоднее поздравление 2027: песня и открытка по фото",
        "h1": "Новогоднее поздравление 2027: персональная песня и открытка с вашим фото",
        "description": (
            "Удивите родных, друзей и коллег на Новый год 2027: сделайте именную новогоднюю песню "
            "и смешную открытку-мем с Огненной Козой по своему фото за 1 минуту."
        ),
        "lead": (
            "Забудьте про пересланные картинки с чужих чатов. Сделайте новогодний хит про вашу "
            "компанию и открытку в 1 клик по шаблонам Года Огненной Козы 2027."
        ),
        "cta_label": "Сделать новогоднюю песню",
        "cta_href": "/?idea=%D0%97%D0%B0%D0%B6%D0%B8%D0%B3%D0%B0%D1%82%D0%B5%D0%BB%D1%8C%D0%BD%D0%B0%D1%8F%20%D0%BD%D0%BE%D0%B2%D0%BE%D0%B3%D0%BE%D0%B4%D0%BD%D1%8F%D1%8F%20%D0%BF%D0%B5%D1%81%D0%BD%D1%8F%202027%20%D0%B4%D0%BB%D1%8F%20%D0%B4%D1%80%D1%83%D0%B7%D0%B5%D0%B9%2C%20%D1%81%20%D0%BC%D0%B0%D0%BD%D0%B4%D0%B0%D1%80%D0%B8%D0%BD%D0%B0%D0%BC%D0%B8%2C%20%D0%B1%D0%BE%D0%B5%D0%BC%20%D0%BA%D1%83%D1%80%D0%B0%D0%BD%D1%82%D0%BE%D0%B2%20%D0%B8%20%D0%B2%D0%B5%D1%81%D1%91%D0%BB%D1%8B%D0%BC%D0%B8%20%D0%BF%D0%BE%D0%B6%D0%B5%D0%BB%D0%B0%D0%BD%D0%B8%D1%8F%D0%BC%D0%B8",
        "secondary_label": "Новогодние открытки по фото",
        "secondary_href": "/?view=art",
        "kind": "art",
        "ideas": [
            {
                "label": "Наступающий год Огненной Козы",
                "text": "Праздничная открытка у новогоднего костра с другом и улыбающейся козой в колпаке Санты, надпись «С наступающим годом Огненной Козы!»",
            },
            {
                "label": "Новогодний поп-хит для корпоратива",
                "text": "Весёлая танцевальная новогодняя песня для нашей команды: про итоги года, премии, мандарины и зажигательную ночь",
            },
            {
                "label": "Успеть до курантов",
                "text": "Динамичная новогодняя песня и открытка про предпраздничную суету, подарки в последнюю минуту и волшебство полуночи",
            },
        ],
        "faq": [
            (
                "Как сделать новогоднюю открытку с лицом друга?",
                "Откройте Арт-студию на sozdaipesnu.ru, выберите понравившийся новогодний шаблон на Арт-выставке кнопкой «Сделать похожее», прикрепите фото и нажмите «Создать».",
            ),
            (
                "Успеет ли трек сделаться прямо перед боем курантов?",
                "Да, генерация текста занимает 10–15 секунд, а запись полной песни — около 3 минут.",
            ),
        ],
    },
    "pesnya-na-yubiley": {
        "title": "Песня на юбилей 30, 40, 50, 60 лет на заказ — подарок с именем за 3 минуты",
        "h1": "Персональная песня на юбилей — с именем, биографией и душевным припевом",
        "description": (
            "Закажите трогательную или зажигательную песню на юбилей 30, 40, 50 или 60 лет за 3 минуты. "
            "Личные факты из жизни юбиляра, живой вокал, 1-е демо бесплатно, 2 полных трека — 149 ₽."
        ),
        "lead": (
            "Подарок, который включают на банкете и переслушивают годами: вплетите в песню имя "
            "юбиляра, важные вехи, любимые увлечения и тёплые слова от всей семьи или друзей."
        ),
        "cta_label": "Создать песню на юбилей",
        "cta_href": "/?idea=%D0%94%D1%83%D1%88%D0%B5%D0%B2%D0%BD%D0%B0%D1%8F%20%D0%BF%D0%B5%D1%81%D0%BD%D1%8F%20%D0%BD%D0%B0%20%D1%8E%D0%B1%D0%B8%D0%BB%D0%B5%D0%B9%2050%20%D0%BB%D0%B5%D1%82%2C%20%D1%81%20%D0%B8%D0%BC%D0%B5%D0%BD%D0%B5%D0%BC%2C%20%D1%81%D0%B5%D0%BC%D0%B5%D0%B9%D0%BD%D1%8B%D0%BC%D0%B8%20%D0%B2%D0%BE%D1%81%D0%BF%D0%BE%D0%BC%D0%B8%D0%BD%D0%B0%D0%BD%D0%B8%D1%8F%D0%BC%D0%B8%20%D0%B8%20%D0%B3%D0%BE%D1%80%D0%B4%D0%BE%D1%81%D1%82%D1%8C%D1%8E%20%D0%B7%D0%B0%20%D0%BF%D1%80%D0%BE%D0%B9%D0%B4%D0%B5%D0%BD%D0%BD%D1%8B%D0%B9%20%D0%BF%D1%83%D1%82%D1%8C",
        "secondary_label": "Сделать плакат-открытку по фото",
        "secondary_href": "/?view=art",
        "kind": "song",
        "ideas": [
            {
                "label": "Маме или папе на 50 / 60 лет",
                "text": "Душевная эстрадная песня на 50-летие мамы Елены: уютный дом, тёплые семейные вечера, гордость детей и благодарность",
            },
            {
                "label": "Другу на 30 или 40 лет",
                "text": "Энергичный поп-рок другу Антону на 35 лет: совместные поездки на рыбалку, бизнес-победы и крепкая мужская дружба",
            },
            {
                "label": "Руководителю или коллеге",
                "text": "Бодрая праздничная песня шефу на юбилей от коллектива: поддержка команды, амбициозные проекты и уважение",
            },
        ],
        "faq": [
            (
                "Можно ли сделать песню в стиле ретро или русского шансона для юбилея?",
                "Да, в Расширенном режиме доступны шансон, русский рок, эстрада, джаз, поп и десятки других жанров под вкус юбиляра.",
            ),
            (
                "Успею ли я подготовить песню, если праздник уже сегодня?",
                "Да, текст пишется за 15 секунд, а запись 2 полных треков занимает около 3–4 минут — за 10 минут всё будет готово к отправке или флешке.",
            ),
        ],
    },
    "pesnya-na-14-fevralya": {
        "title": "Песня на 14 февраля любимой или любимому — подарок на День влюблённых",
        "h1": "Романтичная песня на 14 февраля о вашей истории любви",
        "description": (
            "Подарите на День святого Валентина уникальную песню про вашу пару: дата встречи, "
            "ласковые прозвища и любимый стиль музыки. Демо бесплатно, 2 полных трека — 149 ₽."
        ),
        "lead": (
            "Вместо обычной валентинки — настоящий личный саундтрек про ваш первый взгляд, "
            "общие шутки и планы на будущее. Дополните красивой обложкой или живой GIF-открыткой."
        ),
        "cta_label": "Создать песню на 14 февраля",
        "cta_href": "/?idea=%D0%A0%D0%BE%D0%BC%D0%B0%D0%BD%D1%82%D0%B8%D1%87%D0%BD%D0%B0%D1%8F%20%D0%BF%D0%B5%D1%81%D0%BD%D1%8F%20%D0%BD%D0%B0%2014%20%D1%84%D0%B5%D0%B2%D1%80%D0%B0%D0%BB%D1%8F%20%D0%BB%D1%8E%D0%B1%D0%B8%D0%BC%D0%BE%D0%B9%20%D0%B4%D0%B5%D0%B2%D1%83%D1%88%D0%BA%D0%B5%2C%20%D0%BF%D1%80%D0%BE%20%D0%BF%D0%B5%D1%80%D0%B2%D1%83%D1%8E%20%D0%B2%D1%81%D1%82%D1%80%D0%B5%D1%87%D1%83%20%D0%B8%20%D0%BD%D0%B5%D0%B6%D0%BD%D1%8B%D0%B5%20%D1%87%D1%83%D0%B2%D1%81%D1%82%D0%B2%D0%B0",
        "secondary_label": "Сделать романтичную открытку",
        "secondary_href": "/?view=art",
        "kind": "song",
        "ideas": [
            {
                "label": "Признание девушке или жене",
                "text": "Нежная инди-поп баллада для любимой Кати: запах кофе, ночные прогулки по городу и признание в любви",
            },
            {
                "label": "Трек-сюрприз парню или мужу",
                "text": "Современный R&B трек парню Максиму: за его надёжность, чувство юмора и каждый день рядом",
            },
            {
                "label": "Отношения на расстоянии",
                "text": "Трогательная лирическая песня о любви сквозь километры, вечерних созвонах и скорой встрече",
            },
        ],
        "faq": [
            (
                "Можно ли выбрать мужской или женский голос?",
                "Да, в Расширенном режиме можно выбрать мужской, женский или дуэтный вокал — от нежной баллады до R&B и поп-рока.",
            ),
            (
                "Как красиво подарить песню в День влюблённых?",
                "Отправьте подарочную страницу одной ссылкой в Telegram или МАКС — с обложкой и вашим текстом-валентинкой.",
            ),
        ],
    },
    "pesnya-na-23-fevralya": {
        "title": "Песня на 23 февраля мужу, папе или коллегам — поздравление за 3 минуты",
        "h1": "Персональная песня на 23 февраля мужчине, папе, сыну или коллективу",
        "description": (
            "Оригинальный подарок на 23 февраля: мощный рок, рэп или бодрый поп с именами защитников, "
            "их хобби и добрым юмором. Бесплатное демо до оплаты."
        ),
        "lead": (
            "Удивите мужа, отца, брата или мужской коллектив в офисе песней про их характер, "
            "увлечения и победы — готово через 3 минуты, и сразу можно добавить открытку-постер."
        ),
        "cta_label": "Создать песню на 23 февраля",
        "cta_href": "/?idea=%D0%AD%D0%BD%D0%B5%D1%80%D0%B3%D0%B8%D1%87%D0%BD%D0%B0%D1%8F%20%D0%BF%D0%B5%D1%81%D0%BD%D1%8F%20%D0%BD%D0%B0%2023%20%D1%84%D0%B5%D0%B2%D1%80%D0%B0%D0%BB%D1%8F%20%D0%BB%D1%8E%D0%B1%D0%B8%D0%BC%D0%BE%D0%BC%D1%83%20%D0%BC%D1%83%D0%B6%D1%83%20%D0%B8%20%D0%B7%D0%B0%D1%89%D0%B8%D1%82%D0%BD%D0%B8%D0%BA%D1%83%20%D1%81%D0%B5%D0%BC%D1%8C%D0%B8%2C%20%D0%B2%20%D1%81%D1%82%D0%B8%D0%BB%D0%B5%20%D1%80%D1%83%D1%81%D1%81%D0%BA%D0%B8%D0%B9%20%D1%80%D0%BE%D0%BA",
        "secondary_label": "Сделать мужскую открытку-мем",
        "secondary_href": "/?view=art",
        "kind": "song",
        "ideas": [
            {
                "label": "Мужу с благодарностью и юмором",
                "text": "Драйвовый русский рок мужу Денису на 23 февраля: опора семьи, золотые руки, рыбалка и бесконечная любовь",
            },
            {
                "label": "Мужскому коллективу на работе",
                "text": "Весёлая бодрая песня-поздравление коллегам в офисе: про кофе, спасение проектов в пятницу и лучший мужской состав",
            },
            {
                "label": "Любимому папе",
                "text": "Тёплая искренняя баллада от детей для папы: спасибо за науку, поддержку и пример настоящего мужчины",
            },
        ],
        "faq": [
            (
                "Можно ли перечислить в одной песне имена сразу нескольких коллег?",
                "Да! Просто укажите имена и пару шуток про отдел — AI-продюсер распределит их по куплетам.",
            ),
            (
                "Есть ли открытки к 23 февраля?",
                "Да, в Арт-студии можно загрузить фото коллег или мужа и сделать стильный постер или весёлый мем.",
            ),
        ],
    },
    "pesnya-na-8-marta": {
        "title": "Песня и открытка на 8 марта маме, жене или коллегам за 3 минуты",
        "h1": "Весенняя песня и живая открытка на 8 марта — подарок с душой",
        "description": (
            "Создайте нежную песню с именем и живую весеннюю открытку с цветами на 8 марта: "
            "маме, жене, дочери, учительнице или женскому коллективу."
        ),
        "lead": (
            "Цветы завянут, а личная песня и красивая открытка с именем останутся в телефоне навсегда. "
            "Послушайте бесплатный отрывок 90 секунд перед покупкой."
        ),
        "cta_label": "Создать песню на 8 марта",
        "cta_href": "/?idea=%D0%9D%D0%B5%D0%B6%D0%BD%D0%B0%D1%8F%20%D0%B2%D0%B5%D1%81%D0%B5%D0%BD%D0%BD%D1%8F%D1%8F%20%D0%BF%D0%B5%D1%81%D0%BD%D1%8F%20%D0%BD%D0%B0%208%20%D0%BC%D0%B0%D1%80%D1%82%D0%B0%20%D0%B4%D0%BB%D1%8F%20%D0%BC%D0%B0%D0%BC%D1%8B%20%D0%B8%20%D0%BB%D1%8E%D0%B1%D0%B8%D0%BC%D0%BE%D0%B9%20%D0%B6%D0%B5%D0%BD%D1%89%D0%B8%D0%BD%D1%8B%2C%20%D1%81%20%D1%82%D1%91%D0%BF%D0%BB%D1%8B%D0%BC%D0%B8%20%D1%81%D0%BB%D0%BE%D0%B2%D0%B0%D0%BC%D0%B8",
        "secondary_label": "Создать весеннюю открытку по фото",
        "secondary_href": "/?view=art",
        "kind": "song",
        "ideas": [
            {
                "label": "Маме и бабушке с любовью",
                "text": "Душевная весенняя песня любимой маме на 8 марта: про нежность рук, заботу и тепло, которое согревает всю жизнь",
            },
            {
                "label": "Жене или любимой девушке",
                "text": "Лёгкий романтичный поп на 8 марта для любимой Иры: весеннее настроение, комплименты, тюльпаны и счастье быть вместе",
            },
            {
                "label": "Женскому коллективу или учителю",
                "text": "Праздничная позитивная песня коллегам-девушкам от мужской части команды: про улыбки, весну и вдохновение",
            },
        ],
        "faq": [
            (
                "Можно ли дополнить песню красивой открыткой с букетом?",
                "Конечно — к каждой выкупленной песне вы получаете бесплатную генерацию обложки, а также можно создать живую GIF-открытку в Арт-студии.",
            ),
            (
                "Что получат адресаты поздравления?",
                "MP3-файл и красивую подарочную веб-страницу с вашим текстом поздравления и обложкой, которую удобно переслать в Telegram, МАКС и ВК.",
            ),
        ],
    },
}

SEO_NAV_LINKS = (
    ("pesnya-na-den-rozhdeniya", "Песня на день рождения"),
    ("pesnya-na-yubiley", "Песня на юбилей"),
    ("pesnya-na-svadbu", "Песня на свадьбу"),
    ("pesnya-mame-i-blizkim", "Песня маме и близким"),
    ("pesnya-na-14-fevralya", "Песня на 14 февраля"),
    ("pesnya-na-23-fevralya", "Песня на 23 февраля"),
    ("pesnya-na-8-marta", "Песня на 8 марта"),
    ("art-po-foto", "Открытка по фото"),
    ("zhivaya-gif-pozdravlenie", "Живая открытка GIF"),
    ("novogodnee-pozdravlenie", "Новый год 2027"),
)


def _seo_base_url(site_url: str) -> str:
    raw = (site_url or "").strip().rstrip("/")
    return raw if raw.startswith("https://") else "https://sozdaipesnu.ru"


def _fetch_live_examples(kind: str, limit: int = 3) -> list[dict[str, str]]:
    """Подтянуть несколько одобренных работ/треков для блока живых примеров."""
    items: list[dict[str, str]] = []
    try:
        with get_connection() as conn:
            if kind == "art":
                rows = conn.execute(
                    """
                    SELECT title, author_name, image_url
                    FROM art_exhibition
                    WHERE moderation_status = 'approved'
                      AND TRIM(COALESCE(image_url, '')) != ''
                    ORDER BY featured_order DESC, likes DESC, published_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                for r in rows:
                    items.append(
                        {
                            "title": (r["title"] or "Арт-работа").strip(),
                            "subtitle": f"Автор: {(r['author_name'] or 'Мастерская').strip()}",
                            "href": "/?view=art",
                            "image": (r["image_url"] or "").strip(),
                            "cta": "Сделать похожее",
                        }
                    )
            else:
                rows = conn.execute(
                    """
                    SELECT ul.id, ul.title, ul.genre, ul.image_url, ul.published_author_name, u.display_name,
                           (SELECT COUNT(*) FROM track_likes tl WHERE tl.library_id = ul.id) AS likes_cnt
                    FROM user_library ul
                    LEFT JOIN users u ON u.id = ul.user_id
                    WHERE ul.published_at IS NOT NULL AND ul.published_at != ''
                    ORDER BY likes_cnt DESC, ul.published_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                for r in rows:
                    author = (r["published_author_name"] or r["display_name"] or "Студия SongForge").strip()
                    genre = (r["genre"] or "").strip()
                    sub = f"{author} · {genre}" if genre else author
                    img = (r["image_url"] or "").strip()
                    if not img or "musicfile.removeai.ai" in img.lower():
                        img = "/assets/logo-256.png"
                    items.append(
                        {
                            "title": (r["title"] or "Трек").strip(),
                            "subtitle": sub,
                            "href": f"/t/{r['id']}",
                            "image": img,
                            "cta": "Слушать",
                        }
                    )
    except Exception:
        return []
    return items


def render_seo_page(slug: str, *, site_url: str = "https://sozdaipesnu.ru") -> str:
    """Сформировать SSR HTML-страницу повода с Schema.org (WebPage, BreadcrumbList, Service, FAQPage)."""
    meta = SEO_PAGES.get(slug)
    if not meta:
        raise KeyError(slug)

    base = _seo_base_url(site_url)
    canonical = f"{base}/{slug}"
    examples = _fetch_live_examples(meta.get("kind", "song"), limit=3)

    faq_schema = [
        {
            "@type": "Question",
            "name": q,
            "acceptedAnswer": {"@type": "Answer", "text": a},
        }
        for q, a in meta["faq"]
    ]

    schema_obj = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "WebPage",
                "name": meta["title"],
                "description": meta["description"],
                "url": canonical,
                "inLanguage": "ru-RU",
            },
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {
                        "@type": "ListItem",
                        "position": 1,
                        "name": "СоздайСвоюПесню",
                        "item": f"{base}/",
                    },
                    {
                        "@type": "ListItem",
                        "position": 2,
                        "name": meta["h1"],
                        "item": canonical,
                    },
                ],
            },
            {
                "@type": "Service",
                "name": meta["h1"],
                "url": canonical,
                "provider": {
                    "@type": "Organization",
                    "name": "СоздайСвоюПесню",
                    "url": f"{base}/",
                },
                "offers": {
                    "@type": "Offer",
                    "price": "149",
                    "priceCurrency": "RUB",
                    "description": "1 нота: два полных варианта песни; первое демо бесплатно",
                },
            },
            {
                "@type": "FAQPage",
                "mainEntity": faq_schema,
            },
        ],
    }
    schema_json = json.dumps(schema_obj, ensure_ascii=False).replace("</", "<\\/")

    ideas_html = "\n".join(
        f"""
        <div class="idea-card">
          <div class="idea-tag">{_esc(item['label'])}</div>
          <p class="idea-text">{_esc(item['text'])}</p>
          <a class="idea-btn" href="{('/?view=art' if meta['kind'] == 'art' else '/?idea=' + urllib.parse.quote(item['text']))}">Использовать идею →</a>
        </div>
        """
        for item in meta["ideas"]
    )

    examples_section = ""
    if examples:
        cards = "\n".join(
            f"""
            <a class="ex-card" href="{_esc(ex['href'])}">
              <img src="{_esc(ex['image'])}" alt="{_esc(ex['title'])}" loading="lazy" onerror="this.onerror=null;this.src='/assets/logo-256.png'">
              <div class="ex-meta">
                <div class="ex-title">{_esc(ex['title'])}</div>
                <div class="ex-sub">{_esc(ex['subtitle'])}</div>
                <span class="ex-cta">{_esc(ex['cta'])} →</span>
              </div>
            </a>
            """
            for ex in examples
        )
        examples_section = f"""
        <section class="sec">
          <h2>Живые примеры с нашей площадки</h2>
          <div class="ex-grid">{cards}</div>
        </section>
        """

    faq_html = "\n".join(
        f"""
        <details class="faq-box" open>
          <summary>{_esc(q)}</summary>
          <p>{_esc(a)}</p>
        </details>
        """
        for q, a in meta["faq"]
    )

    other_links = "\n".join(
        f'<a class="pill-link{" active" if s == slug else ""}" href="/{_esc(s)}">{_esc(label)}</a>'
        for s, label in SEO_NAV_LINKS
    )

    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{_esc(meta['title'])}</title>
  <meta name="description" content="{_esc(meta['description'])}">
  <meta name="robots" content="index,follow">
  <link rel="canonical" href="{_esc(canonical)}">
  <script type="application/ld+json">{schema_json}</script>
  <meta property="og:type" content="website">
  <meta property="og:locale" content="ru_RU">
  <meta property="og:site_name" content="СоздайСвоюПесню">
  <meta property="og:title" content="{_esc(meta['h1'])}">
  <meta property="og:description" content="{_esc(meta['description'])}">
  <meta property="og:url" content="{_esc(canonical)}">
  <meta property="og:image" content="{_esc(base)}/SongForgeLogo.png">
  <link rel="icon" href="/assets/favicon-32.png" type="image/png" sizes="32x32">
  <link rel="apple-touch-icon" href="/assets/apple-touch-icon.png" sizes="180x180">
  <link rel="stylesheet" href="/assets/vendor/fonts/fonts.css">
  <style>
    *, *::before, *::after {{ box-sizing: border-box; }}
    body {{
      margin: 0; min-height: 100vh; font-family: Inter, system-ui, sans-serif;
      background: #09090b; color: #f4f4f5;
      background-image: radial-gradient(ellipse 80% 45% at 50% 0%, rgba(234,179,8,0.12), transparent 62%);
    }}
    a {{ color: inherit; text-decoration: none; }}
    .head {{ border-bottom: 1px solid rgba(255,255,255,.08); background: rgba(9,9,11,.92); }}
    .head-in {{ max-width: 60rem; margin: 0 auto; padding: 1rem; display: flex; align-items: center; justify-content: space-between; gap: 1rem; }}
    .brand {{ font-weight: 800; color: #facc15; font-size: 1.05rem; }}
    .nav-btn {{ padding: .5rem 1rem; border-radius: .75rem; background: #eab308; color: #09090b; font-weight: 700; font-size: .85rem; }}
    .main {{ max-width: 60rem; margin: 0 auto; padding: 2.25rem 1rem 4rem; }}
    .crumbs {{ font-size: .8rem; color: #71717a; margin-bottom: 1rem; }}
    .crumbs a:hover {{ color: #facc15; }}
    .hero {{ background: rgba(24,24,27,.75); border: 1px solid rgba(255,255,255,.08); border-radius: 1.5rem; padding: 2rem; margin-bottom: 2rem; }}
    h1 {{ font-size: clamp(1.6rem, 3.2vw, 2.35rem); line-height: 1.15; margin: 0 0 .9rem; color: #fafafa; }}
    .lead {{ font-size: 1.02rem; line-height: 1.65; color: #d4d4d8; margin: 0 0 1.5rem; max-width: 44rem; }}
    .cta-row {{ display: flex; flex-wrap: wrap; gap: .75rem; }}
    .btn-primary {{ padding: .9rem 1.5rem; border-radius: .9rem; background: linear-gradient(135deg,#eab308,#f59e0b); color: #09090b; font-weight: 800; font-size: .95rem; }}
    .btn-ghost {{ padding: .9rem 1.3rem; border-radius: .9rem; border: 1px solid rgba(255,255,255,.16); color: #f4f4f5; font-weight: 600; font-size: .92rem; }}
    .sec {{ margin-bottom: 2.25rem; }}
    .sec h2 {{ font-size: 1.3rem; margin: 0 0 1rem; color: #facc15; }}
    .grid-3 {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 1rem; }}
    .idea-card {{ background: rgba(24,24,27,.7); border: 1px solid rgba(255,255,255,.08); border-radius: 1.1rem; padding: 1.15rem; display: flex; flex-direction: column; gap: .6rem; }}
    .idea-tag {{ font-size: .78rem; font-weight: 700; color: #facc15; text-transform: uppercase; letter-spacing: .04em; }}
    .idea-text {{ margin: 0; font-size: .9rem; color: #d4d4d8; line-height: 1.5; flex: 1; }}
    .idea-btn {{ font-size: .85rem; font-weight: 700; color: #eab308; }}
    .ex-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 1rem; }}
    .ex-card {{ display: flex; gap: .85rem; align-items: center; background: rgba(24,24,27,.7); border: 1px solid rgba(255,255,255,.08); border-radius: 1rem; padding: .75rem; }}
    .ex-card:hover {{ border-color: rgba(234,179,8,.45); }}
    .ex-card img {{ width: 64px; height: 64px; border-radius: .7rem; object-fit: cover; flex-shrink: 0; background: #18181b; }}
    .ex-meta {{ min-width: 0; }}
    .ex-title {{ font-weight: 700; font-size: .92rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
    .ex-sub {{ font-size: .76rem; color: #a1a1aa; margin: 2px 0 4px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
    .ex-cta {{ font-size: .78rem; font-weight: 600; color: #facc15; }}
    .faq-box {{ background: rgba(24,24,27,.6); border: 1px solid rgba(255,255,255,.08); border-radius: .9rem; padding: .9rem 1.1rem; margin-bottom: .65rem; }}
    .faq-box summary {{ cursor: pointer; font-weight: 700; color: #f4f4f5; }}
    .faq-box p {{ margin: .55rem 0 0; color: #a1a1aa; line-height: 1.55; font-size: .92rem; }}
    .pills {{ display: flex; flex-wrap: wrap; gap: .5rem; }}
    .pill-link {{ padding: .45rem .85rem; border-radius: 999px; border: 1px solid rgba(255,255,255,.12); font-size: .82rem; color: #d4d4d8; }}
    .pill-link.active, .pill-link:hover {{ border-color: #eab308; color: #facc15; }}
    .foot {{ border-top: 1px solid rgba(255,255,255,.08); padding-top: 1.5rem; margin-top: 2rem; font-size: .78rem; color: #71717a; display: flex; flex-wrap: wrap; gap: 1rem; justify-content: space-between; }}
    .foot a:hover {{ color: #facc15; }}
  </style>
</head>
<body>
  <header class="head">
    <div class="head-in">
      <a class="brand" href="/">🎵 СоздайСвоюПесню</a>
      <a class="nav-btn" href="{_esc(meta['cta_href'])}">Открыть студию</a>
    </div>
  </header>
  <main class="main">
    <nav class="crumbs" aria-label="Хлебные крошки">
      <a href="/">Главная</a> / <span>{_esc(meta['h1'])}</span>
    </nav>
    <section class="hero">
      <h1>{_esc(meta['h1'])}</h1>
      <p class="lead">{_esc(meta['lead'])}</p>
      <div class="cta-row">
        <a class="btn-primary" href="{_esc(meta['cta_href'])}">{_esc(meta['cta_label'])}</a>
        <a class="btn-ghost" href="{_esc(meta['secondary_href'])}">{_esc(meta['secondary_label'])}</a>
      </div>
    </section>

    <section class="sec">
      <h2>Готовые идеи для старта за 1 клик</h2>
      <div class="grid-3">{ideas_html}</div>
    </section>

    {examples_section}

    <section class="sec">
      <h2>Частые вопросы</h2>
      {faq_html}
    </section>

    <section class="sec">
      <h2>Другие поводы и форматы</h2>
      <div class="pills">{other_links}</div>
    </section>

    <footer class="foot">
      <div>© 2026 СоздайСвоюПесню · ИП Мошкин М.А. · ИНН 720401732483</div>
      <div style="display:flex;gap:.9rem;flex-wrap:wrap">
        <a href="/">Студия</a>
        <a href="/?view=explore">МузПлощадка</a>
        <a href="/?view=art">Арт-студия</a>
        <a href="/legal/offer">Оферта</a>
        <a href="/legal/privacy">Политика</a>
      </div>
    </footer>
  </main>
</body>
</html>"""


def build_sitemap_xml(site_url: str) -> str:
    """Собрать динамический sitemap.xml: главная, SEO-поводы, публичные треки и документы."""
    base = _seo_base_url(site_url)
    entries: list[tuple[str, str, str, str]] = [
        ("/", "daily", "1.0", ""),
    ]
    for slug in SEO_PAGES:
        entries.append((f"/{slug}", "weekly", "0.9", ""))

    try:
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT id, published_at
                FROM user_library
                WHERE published_at IS NOT NULL AND published_at != ''
                ORDER BY published_at DESC
                LIMIT 500
                """
            ).fetchall()
            for r in rows:
                pub = (r["published_at"] or "").strip()
                lastmod = pub[:10] if len(pub) >= 10 and pub[4:5] == "-" else ""
                entries.append((f"/t/{r['id']}", "monthly", "0.7", lastmod))
    except Exception:
        pass

    for path in ("/legal/offer", "/legal/privacy", "/legal/terms", "/legal/consent"):
        entries.append((path, "monthly", "0.4", ""))

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for path, freq, prio, lastmod in entries:
        lines.append("  <url>")
        lines.append(f"    <loc>{_esc(base + path)}</loc>")
        if lastmod:
            lines.append(f"    <lastmod>{_esc(lastmod)}</lastmod>")
        lines.append(f"    <changefreq>{freq}</changefreq>")
        lines.append(f"    <priority>{prio}</priority>")
        lines.append("  </url>")
    lines.append("</urlset>")
    return "\n".join(lines) + "\n"
