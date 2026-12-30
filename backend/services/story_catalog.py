"""Справочник возрастов, стилей, тем, сюжетов и форматов PDF для сказок по фото."""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Iterable

STORY_PAGES_COUNT = 10
STORY_PDF_TOTAL_PAGES = 12  # 1 обложка + 10 глав + 1 финальная QR-страница = кратно 4 для печати
MAX_FREE_COVER_GENERATIONS_PER_DAY = 5
MAX_REROLLS_PER_BOOK = 2
MAX_PAGE_REROLLS_PER_BOOK = 2

STORY_PRICES: dict[str, int] = {
    "story_399": 399,
    "story_299": 299,
    "story_249": 249,
}


@dataclass(frozen=True)
class AgeGroup:
    id: str
    label: str
    tone: str
    words_per_page: str
    min_words: int = 55


STORY_AGES: tuple[AgeGroup, ...] = (
    AgeGroup(
        id="1_3",
        label="1–3 года",
        tone="очень добрые, певучие и ритмичные фразы для малышей, повторы, ласковые звукоподражания и уют",
        words_per_page="45–65 слов",
        min_words=38,
    ),
    AgeGroup(
        id="4_6",
        label="4–6 лет",
        tone="захватывающая, образная добрая сказка с яркими чудесами, живыми диалогами и тёплым юмором",
        words_per_page="75–100 слов",
        min_words=60,
    ),
    AgeGroup(
        id="7_9",
        label="7–9 лет",
        tone="богатое приключение с тайной, загадками, смелостью, дружбой и живыми сенсорными деталями",
        words_per_page="85–115 слов",
        min_words=68,
    ),
    AgeGroup(
        id="10_12",
        label="10–12 лет",
        tone="глубокая сказочная повесть с настоящим испытанием, диалогами, смекалкой и характером героя",
        words_per_page="95–130 слов",
        min_words=75,
    ),
    AgeGroup(
        id="13_15",
        label="13–15 лет",
        tone="атмосферная фэнтези-новелла с внутренним выбором, сильной драматургией и без инфантильности",
        words_per_page="100–135 слов",
        min_words=78,
    ),
    AgeGroup(
        id="adult",
        label="Взрослый",
        tone="тёплая, глубокая, остроумная и трогательная подарочная сказка-притча с ноткой волшебства",
        words_per_page="80–115 слов",
        min_words=65,
    ),
)

_AGES_BY_ID: dict[str, AgeGroup] = {item.id: item for item in STORY_AGES}


@dataclass(frozen=True)
class ArtStyle:
    id: str
    label: str
    short_hint: str
    prompt_rule: str


STORY_STYLES: tuple[ArtStyle, ...] = (
    ArtStyle(
        id="pixar_3d",
        label="✨ Волшебный 3D-мультик",
        short_hint="Объёмная графика с тёплым сказочным светом",
        prompt_rule=(
            "Warm high-budget 3D animated movie still, expressive lighting, "
            "soft volumetric glow, rich textures, charming cinematic storybook style"
        ),
    ),
    ArtStyle(
        id="watercolor",
        label="🎨 Нежная акварель",
        short_hint="Мягкие пастельные краски и фактура бумаги",
        prompt_rule=(
            "Authentic hand-painted children's book watercolor illustration on textured cotton paper, "
            "delicate visible brush washes and fine ink outlines applied cleanly to BOTH scenery AND "
            "the hero's hair and outfit while keeping clear facial likeness, soft pastel glow, zero glossy 3D look"
        ),
    ),
    ArtStyle(
        id="classic_ru",
        label="📖 Классическая сказка",
        short_hint="Уютная книжная графика гуашью, как в детстве",
        prompt_rule=(
            "Cozy classic hand-painted fairytale book illustration in rich gouache and tempera brushwork "
            "on vintage art paper, expressive painterly texture across BOTH scenery AND hero figure, "
            "Slavic storybook warmth, zero glossy CGI look"
        ),
    ),
    ArtStyle(
        id="clay",
        label="🧸 Пластилиновый мир",
        short_hint="Настоящая лепка из пластилина (без ткани и фетра)",
        prompt_rule=(
            "Authentic stop-motion plasticine claymation movie still, pure hand-sculpted modeling clay miniature diorama "
            "for scenery, props, clothes, and animals, subtle finger sculpting marks across sculpted clay outfits and forest props, "
            "while the HUMAN hero keeps natural warm skin tone, exact age proportions, and clear facial likeness from Reference image 1 "
            "(with sculpted clay hair and cozy matte clothing matching the diorama; NEVER distort skin into yellow plastic or grotesque blobs; "
            "ZERO fabric, ZERO felt, ZERO knitted wool, NOT flat CGI), warm studio miniature spotlight"
        ),
    ),
    ArtStyle(
        id="felt",
        label="🧶 Фетр и вязаная сказка",
        short_hint="Текстиль, фетр, вышивка золотой нитью и вязаная уютная сказка",
        prompt_rule=(
            "Macro studio photograph of a physical handcrafted 3D textile appliqué and needle-felted wool miniature storybook diorama: "
            "coarse woven linen backdrop sky, thick pine-green felt trees with visible white running stitches along every edge, "
            "chunky cable-knit sweaters and scarves, fine golden-thread floral embroidery, quilted snowbanks, real shallow depth of field bokeh, "
            "while EVERY HUMAN hero keeps real warm human skin tone, expressive luminous storybook eyes, natural age proportions, "
            "and clear recognizable facial likeness from Reference image 1 with softly spun textured wool-curl hair matching their shade "
            "(zero creepy button eyes, zero puppet nose distortion)"
        ),
    ),
    ArtStyle(
        id="anime_magic",
        label="🌸 Сказочное аниме",
        short_hint="Светлая волшебная рисовка и сказочные пейзажи",
        prompt_rule=(
            "Wholesome hand-drawn magical anime storybook illustration in cozy sunlit pastoral mood, "
            "lush painted skies, expressive kind eyes, painterly backgrounds"
        ),
    ),
    ArtStyle(
        id="pencil_pastel",
        label="✏️ Карандаш и пастель",
        short_hint="Тёплый живой рисунок цветными карандашами",
        prompt_rule=(
            "Authentic colored-pencil and soft pastel hand-drawn storybook art on cream textured paper, "
            "visible pencil grain and gentle shading across BOTH scenery AND hero hair/clothes while keeping "
            "clear facial likeness, zero 3D render look"
        ),
    ),
    ArtStyle(
        id="fantasy_oil",
        label="🪄 Сказочное фэнтези",
        short_hint="Яркая волшебная живопись с мягким сиянием",
        prompt_rule=(
            "Lush magical fantasy storybook oil painting, glowing lanterns and stardust, "
            "rich fairytale colors, whimsical enchanting atmosphere"
        ),
    ),
    ArtStyle(
        id="adventure_comic",
        label="🚀 Яркий приключенческий",
        short_hint="Чёткий динамичный стиль современной детской книги",
        prompt_rule=(
            "Crisp modern children's adventure picture-book illustration, clean expressive lines, "
            "vivid balanced colors, playful dynamic framing"
        ),
    ),
    ArtStyle(
        id="paper_cut",
        label="✂️ Бумажная диорама",
        short_hint="Многослойная 3D-диорама из рваного крафт-картона с тенями и глубиной",
        prompt_rule=(
            "Macro studio photograph of a physical handcrafted 3D layered paper-cut shadowbox diorama — NEVER a flat 2D collage: "
            "real multi-plane depth of field with softly blurred foreground branches and out-of-focus background lit cottages, "
            "every shape cut or torn from thick 2-3mm textured cardstock and fibrous cotton paper with rough white torn edges, "
            "deep air gaps casting strong soft directional shadows, warm backlighting between paper trees and snowdrifts, "
            "rich berry-crimson, cream-parchment, warm caramel kraft, pine-emerald and dusty slate-blue palette; "
            "hero keeps recognizable face, freckles, natural skin tone, glossy storybook eyes with bright catchlights, and 3D curled paper-strip hair matching Reference image 1"
        ),
    ),
)

_STYLES_BY_ID: dict[str, ArtStyle] = {item.id: item for item in STORY_STYLES}


@dataclass(frozen=True)
class StoryPlot:
    id: str
    title: str
    moral: str
    summary: str


@dataclass(frozen=True)
class StoryTheme:
    id: str
    label: str
    world_hint: str
    plots: tuple[StoryPlot, ...]


STORY_THEMES: tuple[StoryTheme, ...] = (
    StoryTheme(
        id="new_year",
        label="🎄 Новогоднее чудо",
        world_hint="уютная заснеженная деревня, ёлка с фонариками, чудеса под Новый год",
        plots=(
            StoryPlot("ny_toys", "Ожившие ёлочные игрушки", "Дружба и взаимопомощь творят чудеса", "В полночь игрушки с ёлки оживают и просят героя помочь вернуть потерянную звезду."),
            StoryPlot("ny_clock", "Часы, которые остановились", "Если не сдаваться — выход всегда найдётся", "Волшебные куранты замерли перед праздником, и герой отправляется за ключиком времени."),
            StoryPlot("ny_wish", "Письмо с добрым желанием", "Добро, которым делишься, возвращается сторицей", "Герой находит забытое желание и помогает исполнить мечту лесных друзей."),
            StoryPlot("ny_sleigh", "Секрет светящихся снежинок", "Смелость и доброе сердце зажигают свет", "Волшебные снежинки показывают дорогу к заснеженному замку чудес."),
        ),
    ),
    StoryTheme(
        id="forest",
        label="🦊 Волшебный лес",
        world_hint="сказочный солнечный лес с полянами, цветами, ягодами и уютными домиками",
        plots=(
            StoryPlot("for_map", "Тайна лесной поляны", "Внимательность и забота открывают любые двери", "Бельчонок и ёжик теряют карту ореховой рощи, и герой помогает им её восстановить."),
            StoryPlot("for_acorn", "Хранитель золотого жёлудя", "Маленький поступок может спасти целый лес", "Старый дуб заболел, и герой ищет три капли утренней росы, чтобы его исцелить."),
            StoryPlot("for_lantern", "Фонарики для светлячков", "Доброе слово согревает даже в сумерках", "Маленькие светлячки забыли путь домой, и герой мастерит маячки из цветов."),
            StoryPlot("for_concert", "Большой лесной праздник", "У каждого есть свой особенный талант", "Жители леса готовят концерт и открывают, как важно поддерживать друзей."),
        ),
    ),
    StoryTheme(
        id="space",
        label="🚀 Космос и планеты",
        world_hint="разноцветные туманности, дружелюбные планеты, уютный звездолёт",
        plots=(
            StoryPlot("sp_star", "Спасённая звёздочка", "Забота о близких светит ярче любых созвездий", "Крошечная звёздочка сбилась с орбиты, и герой на ракете везёт её домой."),
            StoryPlot("sp_cake", "Планета сладких комет", "Терпение и командная работа побеждают трудности", "Экипаж звездолёта собирает космические кристаллы для большого межгалактического пира."),
            StoryPlot("sp_robot", "Сигнал с Луны", "Любознательность ведёт к великим открытиям", "Юный капитан расшифровывает таинственную мелодию из кратера на Луне."),
            StoryPlot("sp_rainbow", "Радужный мост в галактике", "Настоящие друзья понимают друг друга без слов", "Герой мирит жителей двух разных планет, построив сияющий мост."),
        ),
    ),
    StoryTheme(
        id="dino",
        label="🦖 Мир динозавров",
        world_hint="зелёная долина древних папоротников, водопады и тёплые вулканические скалы",
        plots=(
            StoryPlot("dn_egg", "Пропавшее яйцо динозаврика", "Ответственность делает нас сильнее", "Герой находит большое пятнистое яйцо и помогает вернуть его семье трицератопсов."),
            StoryPlot("dn_volcano", "Секрет тёплой долины", "Храбрость помогает не бояться перемен", "Когда вулкан начинает ворчать, герой помогает зверям найти безопасный оазис."),
            StoryPlot("dn_race", "Крылья маленького птеранодона", "Вера в себя позволяет взлететь выше туч", "Друг-динозаврик боится первого полёта, и герой поддерживает его."),
            StoryPlot("dn_footprint", "Загадка огромных следов", "Правда открывается тем, кто ищет бережно", "По гигантским следам герой находит самого застенчивого диплодока."),
        ),
    ),
    StoryTheme(
        id="princess",
        label="👑 Принцессы и замки",
        world_hint="светлые башни из розоватого камня, сады роз и сказочные арки",
        plots=(
            StoryPlot("pr_crown", "Секрет хрустальной тиары", "Настоящее благородство — в доброте и честности", "В королевстве гаснут садовые фонари, и зажечь их может только искренний поступок."),
            StoryPlot("pr_garden", "Сад поющих цветов", "Терпение помогает вырастить самое красивое чудо", "Героиня помогает королевскому садовнику разбудить редкий цветок рассвета."),
            StoryPlot("pr_ball", "Бал потерянных мелодий", "Слушать сердце важнее, чем блестеть", "Перед праздником пропадают ноты вальса, и герой собирает мелодию по всему замку."),
            StoryPlot("pr_dragon", "Подружиться с облачным дракончиком", "Даже пугающий незнакомец может стать другом", "Во дворце появляется маленький дракон, и только герой находит к нему подход."),
        ),
    ),
    StoryTheme(
        id="pirates",
        label="🏴‍☠️ Пираты и сокровища",
        world_hint="солнечное бирюзовое море, деревянный парусник и живописный остров карт",
        plots=(
            StoryPlot("pi_compass", "Карта доброго капитана", "Настоящее сокровище — верная команда", "Герой находит старый компас и ведёт корабль через остров загадок к сундуку сюрпризов."),
            StoryPlot("pi_parrot", "Тайна говорящего какаду", "Умение слушать друзей спасает в трудную минуту", "Смешной попугай помнит только половину шифра, и команда разгадывает вторую."),
            StoryPlot("pi_bottle", "Письмо в бутылке", "Помочь тем, кто далеко, — дело чести", "Волна приносит карту маленького дельфина, заблудившегося среди рифов."),
            StoryPlot("pi_cake", "Остров шоколадных бананов", "Делиться добычей вкуснее всего", "Команда устраивает весёлый пикник и находит редкие сокровища природы."),
        ),
    ),
    StoryTheme(
        id="superhero",
        label="🦸 Супергерои",
        world_hint="яркий добрый город с крышами, облаками и невероятными способностями",
        plots=(
            StoryPlot("sh_spark", "Сила доброго слова", "Суперсила живёт в каждом, кто помогает другим", "Однажды герой понимает, что его улыбка и смекалка спасают город от озорного вихря."),
            StoryPlot("sh_cloud", "Спасение воздушного шара", "Быстрая реакция и спокойствие побеждают панику", "Ветер уносит фестивальные шары, и юный защитник возвращает праздник жителям."),
            StoryPlot("sh_puppy", "Команда хвостатых спасателей", "Вместе можно справиться с любой задачей", "Герой и верный щенок-напарник выручают котёнка с самой высокой башни."),
            StoryPlot("sh_time", "Загадка пропавшего смеха", "Радость нельзя украсть, если люди держатся вместе", "Озорной туман прячет смех города, и герой возвращает солнечный день."),
        ),
    ),
    StoryTheme(
        id="cars",
        label="🏎 Машинки и гонки",
        world_hint="красивые горные дороги, яркий гоночный трек, дружелюбные машинки",
        plots=(
            StoryPlot("cr_cup", "Главный поворот трассы", "Честная победа ценнее хитрости", "Юный пилот помогает сопернику починить колесо прямо перед финишем."),
            StoryPlot("cr_city", "Тайна красного светофора", "Порядок и уважение на дороге важны всем", "Светофор в городке перепутал цвета, и герой наводит порядок на улицах."),
            StoryPlot("cr_rally", "Радиоуправляемое ралли", "Мечта сбывается у того, кто старается", "Герой строит быстрый болид своими руками и проходит полосу чудес."),
            StoryPlot("cr_fire", "Быстрее ветра на выручку", "Смелость — это готовность прийти на помощь", "Команда спасательных машин расчищает заснеженную дорогу к празднику."),
        ),
    ),
    StoryTheme(
        id="ocean",
        label="🐬 Подводное царство",
        world_hint="прозрачные коралловые рифы, солнечные блики под водой и таинственные лагуны",
        plots=(
            StoryPlot("oc_pearl", "Жемчужина морской черепахи", "Бережное отношение к природе возвращается добром", "Герой надевает волшебную маску и помогает рыбкам очистить коралловый риф."),
            StoryPlot("oc_whale", "Песня маленького кита", "Услышать другого — главное волшебство", "Китёнок потерял стаю, и герой вместе с осьминогом собирает подводный оркестр."),
            StoryPlot("oc_chest", "Сундук со дна бухты", "Любопытство и доброта открывают все тайны", "На дне лагуны спит музыкальная шкатулка морского царя."),
            StoryPlot("oc_seahorse", "Соревнование морских коньков", "Главное — не скорость, а верный друг рядом", "Герой помогает стеснительному коньку поверить в свои силы."),
        ),
    ),
    StoryTheme(
        id="magic_school",
        label="🪄 Школа волшебства",
        world_hint="уютная башня-библиотека с парящими свечами, звёздные витражи и колбы с блёстками",
        plots=(
            StoryPlot("ms_potion", "Урок перепутанных заклинаний", "Ошибки — это ступеньки к мастерству", "На первом уроке зелье становится летающими пузырями, и герой учится их укрощать."),
            StoryPlot("ms_owl", "Загадка говорящей книги", "Знания любят терпеливых читателей", "Древний том прячет страницы по всей башне, чтобы проверить смекалку ученика."),
            StoryPlot("ms_broom", "Турнир звёздных фонарей", "Честность важнее громких фокусов", "Волшебный кубок выбирает ученика с самым добрым сердцем."),
            StoryPlot("ms_wand", "Исчезнувшая шапка декана", "Юмор помогает распутать любую загадку", "Озорной домовичок утащил шляпу, и герой находит её по следам из конфетти."),
        ),
    ),
    StoryTheme(
        id="fairies",
        label="🦄 Феи и единороги",
        world_hint="цветущий луг на закате, водопады золотой пыльцы и мерцающие огоньки",
        plots=(
            StoryPlot("fe_rainbow", "Потерянный цвет радуги", "Каждый оттенок мира важен и нужен", "После дождя пропал золотой лучик, и единорог просит героя помочь его отыскать."),
            StoryPlot("fe_wings", "Крылышки из утренней росы", "Вера в чудеса делает мечту ближе", "Юный герой помогает маленькой фее зажечь фонарики на поляне снов."),
            StoryPlot("fe_tea", "Чаепитие в облаках", "Гостеприимство объединяет самых разных существ", "Герой готовит чудесный ягодный пирог для праздника всех фей."),
            StoryPlot("fe_crown", "Секрет серебряного ручья", "Благодарность наполняет мир светом", "Герой находит песню ручья и пробуждает цветы весны."),
        ),
    ),
    StoryTheme(
        id="toys",
        label="🧸 Ожившие игрушки",
        world_hint="тёплая детская комната при свете ночника, уютный ковёр и полки со сказками",
        plots=(
            StoryPlot("ty_night", "Ночное путешествие по комнате", "Фантазия превращает обычный вечер в сказку", "Плюшевый мишка приглашает героя прокатиться на поезде вокруг книжного шкафа."),
            StoryPlot("ty_button", "Пропавшая пуговка зайца", "Забота о друзьях важнее любых игр", "Игрушки вместе ищут любимую пуговку и учатся убирать комнату с улыбкой."),
            StoryPlot("ty_castle", "Крепость из кубиков", "Вместе легко построить целый мир", "Герой помогает кубикам и солдатикам достроить самую высокую башню до луны."),
            StoryPlot("ty_lullaby", "Тайна сладкого сна", "Уют и спокойствие приносят добрые сны", "Перед сном герои укладывают сонного щеночка под звёздным одеялом."),
        ),
    ),
    StoryTheme(
        id="pet",
        label="🐶 Мой верный питомец",
        world_hint="солнечный двор, парк, весёлые следы лапок и уютный дом",
        plots=(
            StoryPlot("pt_talk", "День, когда питомец заговорил", "Понимать животных можно сердцем", "Однажды утром любимый зверёк начинает говорить и показывает тайную тропу в парке."),
            StoryPlot("pt_ball", "Большая загадка мячика", "Внимательность раскрывает любые секреты", "Герой и верный друг идут по следу озорной белки-проказницы."),
            StoryPlot("pt_show", "Самый лучший трюк на свете", "Терпение и любовь побеждают всё", "Перед дворовым праздником друзья репетируют удивительный цирковой номер."),
            StoryPlot("pt_home", "Приключение под дождём", "Друг не бросит в любую погоду", "Герой и питомец помогают промокшему воробью найти сухое гнёздышко."),
        ),
    ),
    StoryTheme(
        id="ru_folk",
        label="🪆 Русские сказки",
        world_hint="резной расписной терем, берёзовая роща, зеркальное озеро и русские народные узоры",
        plots=(
            StoryPlot("rf_bird", "Перышко Жар-птицы", "Доброе слово сильнее любого колдовства", "Герой находит золотое перо и отправляется вернуть тепло зимней роще."),
            StoryPlot("rf_stove", "Волшебный пирог из русской печи", "Труд и угощение сближают всех вокруг", "Чтобы праздник состоялся, герой собирает муку, мёд и весёлые песни."),
            StoryPlot("rf_pike", "Секрет зеркального озера", "Не проси лишнего — цени то, что дорого сердцу", "Золотая рыбка проверяет героя тремя загадками на доброту."),
            StoryPlot("rf_cat", "Сказки учёного кота", "Мудрость рождается из любознательности", "Под зелёным дубом кот загадывает герою задачи про смелость и дружбу."),
        ),
    ),
    StoryTheme(
        id="custom",
        label="✏️ Своя тема и сюжет",
        world_hint="мир, придуманный самим родителем специально под интересы героя",
        plots=(
            StoryPlot("custom_plot", "Уникальная авторская история", "Сказка про самую заветную мечту героя", "Сюжет создаётся целиком по вашим деталям и идее."),
        ),
    ),
)

_THEMES_BY_ID: dict[str, StoryTheme] = {item.id: item for item in STORY_THEMES}


@dataclass(frozen=True)
class PdfFormat:
    id: str
    label: str
    button_text: str
    dimensions_label: str
    hint: str
    size_px: tuple[int, int]  # 300 DPI print pixels
    layout: str  # "portrait" | "landscape" | "square"


PDF_FORMATS: tuple[PdfFormat, ...] = (
    PdfFormat(
        id="a4_portrait",
        label="Книга А4",
        button_text="📄 Книга А4 (21 × 29,7 см)",
        dimensions_label="21 × 29,7 см",
        hint="Удобно распечатать дома на обычном принтере",
        size_px=(2480, 3508),
        layout="portrait",
    ),
    PdfFormat(
        id="a4_landscape",
        label="Альбом А4",
        button_text="🖼 Альбом А4 (29,7 × 21 см)",
        dimensions_label="29,7 × 21 см",
        hint="Как книжный разворот: иллюстрация и текст рядом",
        size_px=(3508, 2480),
        layout="landscape",
    ),
    PdfFormat(
        id="square_21",
        label="Квадратная книга",
        button_text="🟦 Квадрат (21 × 21 см)",
        dimensions_label="21 × 21 см",
        hint="Классический формат подарочной фотокниги",
        size_px=(2480, 2480),
        layout="square",
    ),
)

_FORMATS_BY_ID: dict[str, PdfFormat] = {item.id: item for item in PDF_FORMATS}


def get_age(age_id: str) -> AgeGroup:
    return _AGES_BY_ID.get((age_id or "").strip()) or STORY_AGES[1]


def get_style(style_id: str) -> ArtStyle:
    return _STYLES_BY_ID.get((style_id or "").strip()) or STORY_STYLES[0]


def get_theme(theme_id: str) -> StoryTheme:
    return _THEMES_BY_ID.get((theme_id or "").strip()) or STORY_THEMES[0]


def get_plot(
    theme_id: str,
    plot_id: str,
    *,
    exclude_plot_ids: Iterable[str] | None = None,
) -> StoryPlot:
    theme = get_theme(theme_id)
    pid = (plot_id or "").strip()
    if pid == "surprise":
        excluded = {str(x).strip() for x in (exclude_plot_ids or ()) if x}
        fresh = [p for p in theme.plots if p.id not in excluded]
        return random.choice(fresh or theme.plots)
    for plot in theme.plots:
        if plot.id == pid:
            return plot
    return theme.plots[0]


def get_pdf_format(format_id: str) -> PdfFormat:
    return _FORMATS_BY_ID.get((format_id or "").strip()) or PDF_FORMATS[0]
