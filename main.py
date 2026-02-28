import json
import logging
import asyncio
import re
from datetime import datetime, timedelta
from typing import Dict, Any, List
import httpx
from bs4 import BeautifulSoup
from urllib.parse import urljoin
import feedparser
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, ContextTypes, CallbackQueryHandler, MessageHandler, filters, ChatMemberHandler, CommandHandler
from telegram.request import HTTPXRequest

# Настройка логирования
logging.basicConfig(level=logging.INFO, format='[%(asctime)s] %(levelname)s %(name)s: %(message)s')
logger = logging.getLogger(__name__)

# Путь к файлу конфигурации
CONFIG_FILE = "config.json"

# Настройки по умолчанию
DEFAULT_CONFIG = {
    "bot_token": "YOUR_BOT_TOKEN_HERE",
    "proxy_url": "",
    "channels": {}
}

# Глобальные переменные
BOT_TOKEN = ""
PROXY_URL = ""
CHANNEL_SETTINGS = {}
POSTED_ARTICLES = {}

# --- Функции конфигурации ---
def load_config():
    """Загрузка конфигурации из файла"""
    global BOT_TOKEN, PROXY_URL, CHANNEL_SETTINGS
    try:
        with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
            config = json.load(f)
    except FileNotFoundError:
        logger.warning(f"Файл {CONFIG_FILE} не найден. Создаю новый с настройками по умолчанию.")
        config = DEFAULT_CONFIG.copy()
        save_config_to_file(config)
    except json.JSONDecodeError as e:
        logger.error(f"Ошибка чтения JSON из {CONFIG_FILE}: {e}")
        config = DEFAULT_CONFIG.copy()
    except Exception as e:
        logger.error(f"Ошибка загрузки конфигурации: {e}")
        config = DEFAULT_CONFIG.copy()

    BOT_TOKEN = config.get("bot_token", "")
    PROXY_URL = config.get("proxy_url", "")
    CHANNEL_SETTINGS = config.get("channels", {})
    logger.info(f"Загруженный токен: {BOT_TOKEN}")
    if not BOT_TOKEN or BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        logger.error("❌ BOT_TOKEN не установлен! Установите токен в config.json")
        exit(1)
    logger.info(f"✅ Конфигурация загружена. Каналов: {len(CHANNEL_SETTINGS)}")

def save_config():
    """Сохранение настроек каналов в файл"""
    try:
        try:
            with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                config = json.load(f)
        except:
            config = DEFAULT_CONFIG.copy()
        config["channels"] = CHANNEL_SETTINGS
        save_config_to_file(config)
        logger.debug("Настройки каналов сохранены")
    except Exception as e:
        logger.error(f"Ошибка сохранения конфигурации: {e}")

def save_config_to_file(config: Dict[str, Any]):
    """Сохранение конфигурации в файл"""
    try:
        with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
            json.dump(config, f, ensure_ascii=False, indent=4)
    except Exception as e:
        logger.error(f"Ошибка записи в файл {CONFIG_FILE}: {e}")
        raise

def get_channel_setting(chat_id: str, key: str, default=None):
    """Получить настройку канала"""
    return CHANNEL_SETTINGS.get(chat_id, {}).get(key, default)

def set_channel_setting(chat_id: str, key: str, value):
    """Установить настройку канала"""
    if chat_id not in CHANNEL_SETTINGS:
        CHANNEL_SETTINGS[chat_id] = {}
    CHANNEL_SETTINGS[chat_id][key] = value
    save_config()

def remove_channel(chat_id: str):
    """Удалить канал из настроек"""
    if chat_id in CHANNEL_SETTINGS:
        del CHANNEL_SETTINGS[chat_id]
        save_config()
        return True
    return False

def get_channels_with_autoposting():
    """Получить список каналов с включенным автопостингом"""
    return {chat_id: settings for chat_id, settings in CHANNEL_SETTINGS.items() if settings.get('auto_posting', False)}

# --- Функции RSS-парсинга ---
def fetch_rss_feed(url):
    """Получение RSS-ленты"""
    feed = feedparser.parse(url)
    return feed

def is_feed_url(url: str) -> bool:
    """Проверка, является ли URL RSS-лентой"""
    try:
        with httpx.Client(timeout=10.0, follow_redirects=True) as client:
            resp = client.head(url)
            ctype = resp.headers.get('content-type', '')
            if 'xml' in ctype or 'rss' in ctype or 'atom' in ctype:
                return True
            resp = client.get(url)
            ctype = resp.headers.get('content-type', '')
            if 'xml' in ctype or 'rss' in ctype or 'atom' in ctype:
                return True
            text = resp.text[:1000].lower()
            return '<rss' in text or '<feed' in text
    except Exception:
        return False

def discover_feeds(site_url: str) -> list:
    """Поиск RSS-лент на сайте"""
    try:
        feeds = []
        with httpx.Client(timeout=10.0, follow_redirects=True) as client:
            resp = client.get(site_url)
            soup = BeautifulSoup(resp.text, 'html.parser')
            for link in soup.find_all('link'):
                rel = (link.get('rel') or [])
                rel = [r.lower() for r in rel]
                if 'alternate' in rel:
                    type_attr = (link.get('type') or '').lower()
                    if any(t in type_attr for t in ['rss', 'atom', 'xml']):
                        href = link.get('href')
                        if href:
                            feeds.append(urljoin(site_url, href))
        unique = []
        for f in feeds:
            if f not in unique:
                unique.append(f)
        return unique
    except Exception:
        return []

def fetch_full_article_content(url: str) -> str:
    """Извлечение полного текста статьи с сайта"""
    try:
        with httpx.Client(timeout=10.0, follow_redirects=True) as client:
            resp = client.get(url)
            soup = BeautifulSoup(resp.text, 'html.parser')
            # Попытка найти основной текст статьи
            content = None
            # Проверяем типичные классы/теги для контента
            for tag in ['article', 'div', 'section']:
                for class_name in ['content', 'article-body', 'post-content', 'entry-content', 'main-content']:
                    content = soup.find(tag, class_=class_name)
                    if content:
                        break
                if content:
                    break
            if not content:
                content = soup.find('article') or soup.find('div', class_='content')
            if content:
                # Удаляем ненужные элементы (скрипты, рекламу, навигацию)
                for elem in content.find_all(['script', 'style', 'nav', 'footer', 'aside']):
                    elem.decompose()
                text = content.get_text(separator=' ', strip=True)
                # Очищаем от лишних пробелов и переносов
                text = re.sub(r'\s+', ' ', text).strip()
                return text[:4000]  # Ограничение для Telegram
            return ""
    except Exception as e:
        logger.warning(f"Ошибка извлечения текста статьи {url}: {e}")
        return ""

def parse_feed_entry(entry):
    """Парсинг записи RSS"""
    title = entry.title if hasattr(entry, 'title') else "Без названия"
    description = entry.description if hasattr(entry, 'description') else ""
    link = entry.link if hasattr(entry, 'link') else ""
    tags = [tag.term.lower() for tag in entry.get('tags', [])] if hasattr(entry, 'tags') else []
    image_url = None
    full_content = ""

    # Пытаемся извлечь полный текст из RSS
    if hasattr(entry, 'content') and entry.content:
        full_content = entry.content[0].value
        full_content = BeautifulSoup(full_content, 'html.parser').get_text(separator=' ', strip=True)
        full_content = re.sub(r'\s+', ' ', full_content).strip()
    elif hasattr(entry, 'summary') and entry.summary:
        full_content = entry.summary
        full_content = BeautifulSoup(full_content, 'html.parser').get_text(separator=' ', strip=True)
        full_content = re.sub(r'\s+', ' ', full_content).strip()

    # Если полный текст не найден в RSS, пытаемся загрузить с сайта
    if not full_content and link:
        full_content = fetch_full_article_content(link)

    # Извлечение изображения
    if hasattr(entry, 'media_content') and entry.media_content:
        for media in entry.media_content:
            if media.get('type', '').startswith('image'):
                image_url = media.get('url')
                break
    if not image_url and hasattr(entry, 'enclosures') and entry.enclosures:
        for enclosure in entry.enclosures:
            if enclosure.get('type', '').startswith('image'):
                image_url = enclosure.get('url')
                break
    if not image_url and hasattr(entry, 'links'):
        for link_item in entry.links:
            if 'image' in link_item.get('type', '') and link_item.get('href'):
                image_url = link_item['href']
                break

    return {
        "title": title,
        "description": description,
        "full_content": full_content or description,
        "link": link,
        "image_url": image_url,
        "tags": tags
    }

# --- Утилиты ---
def format_telegram_post(title, content, channel_name, chat_id):
    """Форматирование поста: ссылка строится ТОЛЬКО по username, без отката к title"""
    settings = CHANNEL_SETTINGS.get(str(chat_id), {})
    username = (settings.get("username") or "").lstrip('@')

    # Собираем футер
    now = datetime.now().strftime("%d.%m.%Y %H:%M")
    if username:
        channel_link = f"https://t.me/{username}"
        link_label = f"@{username}"
        footer = f"\n\n{now}\n<a href='{channel_link}'><b>{link_label}</b></a>, подписаться!"
    else:
        # Если username нет — не делаем ссылку (чтобы не получить https://t.me/%D0...).
        # Покажем просто название.
        link_label = channel_name or "наш канал"
        footer = f"\n\n{now}\n<b>{link_label}</b>"

    # Ограничение длины: 500 символов на контент (примерно)
    header = f"<b>{title}</b>\n\n"
    max_length = 500 - len(footer) - len(header)

    if len(content) > max_length:
        truncated = content[:max_length]
        last_dot = truncated.rfind('.')
        if last_dot != -1:
            truncated = truncated[:last_dot + 1]
        else:
            last_space = truncated.rfind(' ')
            truncated = (truncated[:last_space] + '.') if last_space != -1 else (truncated + '.')
    else:
        truncated = content

    return f"{header}{truncated}{footer}"

def rephrase_text_with_ai(text):
    """Placeholder для перефразирования текста с помощью AI"""
    logger.info("[AI Placeholder] Перефразирование текста")
    return text[:4000] if len(text) > 4000 else text

# --- Управление опубликованными статьями ---
def load_posted_articles():
    """Загрузка списка опубликованных статей"""
    global POSTED_ARTICLES
    try:
        with open('posted_articles.json', 'r', encoding='utf-8') as f:
            POSTED_ARTICLES = json.load(f)
    except FileNotFoundError:
        POSTED_ARTICLES = {}
    except Exception as e:
        logger.error(f"Ошибка загрузки posted_articles.json: {e}")
        POSTED_ARTICLES = {}

def save_posted_articles():
    """Сохранение списка опубликованных статей"""
    try:
        with open('posted_articles.json', 'w', encoding='utf-8') as f:
            json.dump(POSTED_ARTICLES, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"Ошибка сохранения posted_articles.json: {e}")

def is_article_posted(chat_id: str, article_url: str) -> bool:
    """Проверка, была ли статья уже опубликована"""
    if chat_id not in POSTED_ARTICLES:
        POSTED_ARTICLES[chat_id] = {}
    return article_url in POSTED_ARTICLES[chat_id]

def mark_article_posted(chat_id: str, article_url: str):
    """Отметить статью как опубликованную"""
    if chat_id not in POSTED_ARTICLES:
        POSTED_ARTICLES[chat_id] = {}
    POSTED_ARTICLES[chat_id][article_url] = datetime.now().isoformat()
    save_posted_articles()

def cleanup_old_articles():
    """Очистка старых записей (старше 7 дней)"""
    cutoff_date = datetime.now() - timedelta(days=7)
    for chat_id in list(POSTED_ARTICLES.keys()):
        for url in list(POSTED_ARTICLES[chat_id].keys()):
            try:
                article_date = datetime.fromisoformat(POSTED_ARTICLES[chat_id][url])
                if article_date < cutoff_date:
                    del POSTED_ARTICLES[chat_id][url]
            except:
                del POSTED_ARTICLES[chat_id][url]
    save_posted_articles()

# --- Обработчики Telegram ---
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Обработка команды /start"""
    user = update.effective_user
    if update.effective_chat.type == "private":
        await update.message.reply_html(
            f"Привет, {user.mention_html()}! Я готов помочь вам управлять вашим телеграм-каналом."
        )
        await show_main_menu(update, context)
    elif update.effective_chat.type == "channel":
        await handle_channel_start(update, context)

async def handle_channel_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = str(update.effective_chat.id)
    try:
        bot_member = await context.bot.get_chat_member(update.effective_chat.id, context.bot.id)
        if bot_member.status in ["administrator", "creator"]:
            if chat_id not in CHANNEL_SETTINGS:
                CHANNEL_SETTINGS[chat_id] = {
                    "name": update.effective_chat.title or f"Channel {chat_id}",
                    "username": update.effective_chat.username or "",   # ✅
                    "auto_posting": False,
                    "rss_feeds": []
                }
                save_config()
                await context.bot.send_message(
                    chat_id=update.effective_chat.id,
                    text=f"Канал '{CHANNEL_SETTINGS[chat_id]['name']}' успешно зарегистрирован для автопостинга! Используйте меню бота для настройки."
                )
            else:
                # Подстрахуемся и обновим username, если появился/изменился
                if not CHANNEL_SETTINGS[chat_id].get("username"):
                    CHANNEL_SETTINGS[chat_id]["username"] = update.effective_chat.username or ""
                    save_config()
                await context.bot.send_message(
                    chat_id=update.effective_chat.id,
                    text=f"Канал '{CHANNEL_SETTINGS[chat_id]['name']}' уже зарегистрирован."
                )
        else:
            await context.bot.send_message(
                chat_id=update.effective_chat.id,
                text="Я не являюсь администратором в этом канале. Пожалуйста, добавьте меня как администратора."
            )
    except Exception as e:
        logger.error(f"Ошибка в handle_channel_start: {e}")
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text="Произошла ошибка при регистрации канала. Убедитесь, что бот имеет права администратора."
        )

async def send_post_to_channel(context: ContextTypes.DEFAULT_TYPE):
    """Автопостинг в каналы"""
    logger.info("Запуск автопостинга...")
    for chat_id_str, settings in CHANNEL_SETTINGS.items():
        if not settings.get("auto_posting", False) or not settings.get("rss_feeds"):
            continue
        chat_id = int(chat_id_str)
        logger.info(f"Обработка канала {chat_id_str}: {settings.get('name', 'Unknown')}")
        posted_count = 0
        max_posts_per_run = 1
        for rss_url in settings["rss_feeds"]:
            if posted_count >= max_posts_per_run:
                break
            try:
                logger.info(f"Обработка RSS: {rss_url}")
                feed = fetch_rss_feed(rss_url)
                if not feed or not hasattr(feed, 'entries') or not feed.entries:
                    logger.warning(f"Пустая RSS лента: {rss_url}")
                    continue
                entries = sorted(feed.entries, key=lambda x: getattr(x, 'published_parsed', (0,)), reverse=True)
                for entry in entries[:5]:
                    try:
                        parsed_data = parse_feed_entry(entry)
                        if not parsed_data.get("link"):
                            continue
                        if not is_valid_article(parsed_data):   # 🔥 фильтрация
                            continue
                        if is_article_posted(chat_id_str, parsed_data["link"]):
                            continue
                        content = parsed_data.get("full_content", "")
                        if content:
                            try:
                                rephrased_content = rephrase_text_with_ai(content)
                            except Exception as e:
                                logger.warning(f"Ошибка перефразирования: {e}")
                                rephrased_content = content[:2000] if len(content) > 2000 else content
                        else:
                            rephrased_content = parsed_data.get("description", "")[:2000]
                        post_text = format_telegram_post(parsed_data.get("title", "Без названия"), rephrased_content, settings["name"], chat_id_str)
                        try:
                            await context.bot.send_photo(chat_id=chat_id, photo=parsed_data["image_url"], caption=post_text[:1024], parse_mode="HTML")
                            mark_article_posted(chat_id_str, parsed_data["link"])
                            posted_count += 1
                            logger.info(f"Пост опубликован в канале {chat_id_str}: {parsed_data.get('title', 'No title')[:50]}")
                            await asyncio.sleep(2)
                            break
                        except Exception as e:
                            logger.error(f"Ошибка отправки поста в канал {chat_id}: {e}")
                            continue
                    except Exception as e:
                        logger.error(f"Ошибка обработки записи RSS: {e}")
                        continue
            except Exception as e:
                logger.error(f"Ошибка обработки RSS ленты {rss_url} для канала {chat_id}: {e}")
                continue
    logger.info("Автопостинг завершен")

async def settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Отображение настроек каналов"""
    if not CHANNEL_SETTINGS:
        keyboard = [
            [InlineKeyboardButton("Подключить канал по ID", callback_data="link_channel")],
            [InlineKeyboardButton("Инструкция", callback_data="how_to")],
            [InlineKeyboardButton("Назад", callback_data="back_to_main")]
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await update.message.reply_text(
            "Нет зарегистрированных каналов. Добавьте меня в канал как администратора и отправьте /start в канале, либо подключите канал по ID.",
            reply_markup=reply_markup
        )
        return
    keyboard = []
    for chat_id, settings_data in CHANNEL_SETTINGS.items():
        keyboard.append([InlineKeyboardButton(settings_data["name"], callback_data=f"select_channel_{chat_id}")])
    keyboard.append([InlineKeyboardButton("Назад", callback_data="back_to_main")])
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text("Выберите канал для настройки:", reply_markup=reply_markup)

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Обработчик нажатий кнопок"""
    query = update.callback_query
    await query.answer()
    logger.info("button: %s from user=%s", query.data, query.from_user.id if query.from_user else None)
    try:
        if query.data.startswith("select_channel_"):
            chat_id = query.data.replace("select_channel_", "")
            await show_channel_settings(query, context, chat_id)
        elif query.data.startswith("toggle_auto_posting_"):
            await toggle_auto_posting(update, context)
        elif query.data.startswith("publish_now_"):
            chat_id = query.data.replace("publish_now_", "")
            await publish_now(update, context, chat_id)
        elif query.data.startswith("manage_rss_"):
            chat_id = query.data.replace("manage_rss_", "")
            await manage_rss_feeds(query, context, chat_id)
        elif query.data.startswith("add_rss_"):
            chat_id = query.data.replace("add_rss_", "")
            await prompt_for_rss_url(query, context, chat_id)
        elif query.data.startswith("remove_rss_select_"):
            chat_id = query.data.replace("remove_rss_select_", "")
            await show_remove_rss_options(query, context, chat_id)
        elif query.data.startswith("remove_rss_confirm_"):
            parts = query.data.split("_")
            if len(parts) >= 4:
                chat_id = "_".join(parts[3:-1])
                rss_index = int(parts[-1])
                await remove_rss_feed(query, context, chat_id, rss_index)
        elif query.data == "back_to_channels":
            await show_channel_list(update, context)
        elif query.data == "back_to_main":
            await show_main_menu(update, context)
        elif query.data == "link_channel":
            await prompt_link_channel(query, context)
        elif query.data == "how_to":
            await query.edit_message_text(
                "Как подключить канал:\n"
                "1) Добавьте бота администратором в канал.\n"
                "2) В канале отправьте /start.\n"
                "3) Либо укажите ID канала вручную (формат: -100xxxxxxxxxx) через пункт 'Подключить канал по ID'.\n"
                "4) Затем откройте /menu и настройте автопостинг и RSS.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data="back_to_main")]])
            )
        elif query.data == "refresh_channels":
            await show_channel_list(update, context)
        elif query.data == "list_channels":
            await show_channel_list(update, context)
    except Exception as e:
        logger.error(f"Ошибка в button_handler: {e}")

async def show_channel_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Отображение списка каналов"""
    if not CHANNEL_SETTINGS:
        keyboard = [
            [InlineKeyboardButton("Подключить канал по ID", callback_data="link_channel")],
            [InlineKeyboardButton("Инструкция", callback_data="how_to")],
            [InlineKeyboardButton("Назад", callback_data="back_to_main")]
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await update.callback_query.edit_message_text(
            "Нет подключенных каналов.",
            reply_markup=reply_markup
        )
        return
    keyboard = []
    for chat_id, settings in CHANNEL_SETTINGS.items():
        keyboard.append([InlineKeyboardButton(settings["name"], callback_data=f"select_channel_{chat_id}")])
    keyboard.append([InlineKeyboardButton("Назад", callback_data="back_to_main")])
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.callback_query.edit_message_text("Ваши каналы:", reply_markup=reply_markup)

async def show_channel_settings(query: Update, context: ContextTypes.DEFAULT_TYPE, chat_id: str) -> None:
    """Отображение настроек конкретного канала"""
    settings = CHANNEL_SETTINGS.get(chat_id, {})
    auto_posting = "Вкл" if settings.get("auto_posting", False) else "Выкл"
    rss_count = len(settings.get("rss_feeds", []))

    text = f"Настройки канала {settings.get('name', chat_id)}:\n"
    text += f"Автопостинг: {auto_posting}\n"
    text += f"RSS-ленты: {rss_count}"

    keyboard = [
        [InlineKeyboardButton(f"Автопостинг ({auto_posting})", callback_data=f"toggle_auto_posting_{chat_id}")],
        [InlineKeyboardButton("Опубликовать пост", callback_data=f"publish_now_{chat_id}")],  # ✅ исправлено название
        [InlineKeyboardButton("Управление RSS", callback_data=f"manage_rss_{chat_id}")],
        [InlineKeyboardButton("Назад", callback_data="back_to_channels")]
    ]

    reply_markup = InlineKeyboardMarkup(keyboard)
    await query.edit_message_text(text, reply_markup=reply_markup)

async def toggle_auto_posting(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Переключение автопостинга"""
    query = update.callback_query
    chat_id = query.data.replace("toggle_auto_posting_", "")
    settings = CHANNEL_SETTINGS.get(chat_id, {})
    current = settings.get("auto_posting", False)
    settings["auto_posting"] = not current
    CHANNEL_SETTINGS[chat_id] = settings
    save_config()
    await show_channel_settings(query, context, chat_id)

async def publish_now(update: Update, context: ContextTypes.DEFAULT_TYPE, chat_id: str) -> None:
    """Немедленная публикация поста в канал"""
    query = update.callback_query
    success = await post_single_channel(context, chat_id)
    if success:
        await query.edit_message_text(
            "Пост успешно опубликован!",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data="back_to_channels")]])
        )
    else:
        await query.edit_message_text(
            "Не удалось опубликовать пост. Проверьте RSS-ленты или наличие новых записей.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data=f"select_channel_{chat_id}")]])
        )

async def manage_rss_feeds(query: Update, context: ContextTypes.DEFAULT_TYPE, chat_id: str) -> None:
    """Управление RSS-лентами"""
    keyboard = [
        [InlineKeyboardButton("Добавить RSS", callback_data=f"add_rss_{chat_id}")],
        [InlineKeyboardButton("Удалить RSS", callback_data=f"remove_rss_select_{chat_id}")],
        [InlineKeyboardButton("Назад", callback_data=f"select_channel_{chat_id}")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await query.edit_message_text("Управление RSS-лентами:", reply_markup=reply_markup)

async def prompt_for_rss_url(query: Update, context: ContextTypes.DEFAULT_TYPE, chat_id: str) -> None:
    """Запрос RSS URL"""
    context.user_data["awaiting_rss_url_for_channel"] = chat_id
    await query.edit_message_text(
        "Отправьте URL RSS-ленты или сайта (бот попытается найти RSS автоматически).",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data=f"manage_rss_{chat_id}")]])
    )

async def add_rss_feed(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Добавление RSS-ленты"""
    chat_id = context.user_data.pop("awaiting_rss_url_for_channel", None)
    if not chat_id:
        return
    url = update.message.text.strip()
    feeds = []
    if is_feed_url(url):
        feeds = [url]
    else:
        feeds = discover_feeds(url)
    if not feeds:
        await update.message.reply_text(
            "Не удалось найти RSS-ленту. Проверьте URL.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data=f"manage_rss_{chat_id}")]])
        )
        return
    settings = CHANNEL_SETTINGS.get(chat_id, {})
    current_feeds = settings.get("rss_feeds", [])
    added = []
    for feed in feeds:
        if feed not in current_feeds:
            current_feeds.append(feed)
            added.append(feed)
    if added:
        settings["rss_feeds"] = current_feeds
        CHANNEL_SETTINGS[chat_id] = settings
        save_config()
        await update.message.reply_text(
            f"Добавлено {len(added)} RSS-лент.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data=f"manage_rss_{chat_id}")]])
        )
    else:
        await update.message.reply_text(
            "Все ленты уже добавлены.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data=f"manage_rss_{chat_id}")]])
        )

async def show_remove_rss_options(query: Update, context: ContextTypes.DEFAULT_TYPE, chat_id: str) -> None:
    """Показ опций для удаления RSS"""
    settings = CHANNEL_SETTINGS.get(chat_id, {})
    feeds = settings.get("rss_feeds", [])
    if not feeds:
        await query.edit_message_text(
            "Нет RSS-лент для удаления.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data=f"manage_rss_{chat_id}")]])
        )
        return
    keyboard = []
    for idx, feed in enumerate(feeds):
        keyboard.append([InlineKeyboardButton(feed[:50] + "...", callback_data=f"remove_rss_confirm_{chat_id}_{idx}")])
    keyboard.append([InlineKeyboardButton("Назад", callback_data=f"manage_rss_{chat_id}")])
    reply_markup = InlineKeyboardMarkup(keyboard)
    await query.edit_message_text("Выберите RSS для удаления:", reply_markup=reply_markup)

async def remove_rss_feed(query: Update, context: ContextTypes.DEFAULT_TYPE, chat_id: str, rss_index: int) -> None:
    """Удаление RSS-ленты"""
    settings = CHANNEL_SETTINGS.get(chat_id, {})
    feeds = settings.get("rss_feeds", [])
    if 0 <= rss_index < len(feeds):
        removed = feeds.pop(rss_index)
        settings["rss_feeds"] = feeds
        CHANNEL_SETTINGS[chat_id] = settings
        save_config()
        await query.edit_message_text(
            f"Удалена лента: {removed}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data=f"manage_rss_{chat_id}")]])
        )
    else:
        await query.edit_message_text(
            "Неверный индекс.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data=f"manage_rss_{chat_id}")]])
        )

async def prompt_link_channel(query: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Запрос ID канала для подключения"""
    context.user_data["awaiting_channel_id"] = True
    await query.edit_message_text(
        "Отправьте ID канала (формат: -100xxxxxxxxxx). Убедитесь, что бот — администратор канала.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data="back_to_main")]])
    )
async def try_capture_text_inputs(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Обработка текстовых входов (RSS URL или Channel ID)"""
    if context.user_data.get("awaiting_rss_url_for_channel"):
        await add_rss_feed(update, context)
        return

    if context.user_data.pop("awaiting_channel_id", None):
        channel_id_text = update.message.text.strip()
        if channel_id_text.startswith("-100") and channel_id_text[4:].isdigit():
            chat_id = channel_id_text
            try:
                chat = await context.bot.get_chat(chat_id)
                member = await context.bot.get_chat_member(chat_id, context.bot.id)
                if member.status in ["administrator", "creator"]:
                    if chat_id not in CHANNEL_SETTINGS:
                        CHANNEL_SETTINGS[chat_id] = {
                            "name": chat.title or chat_id,
                            "username": (chat.username or ""),   # ✅ сохраняем username
                            "auto_posting": False,
                            "rss_feeds": []
                        }
                        save_config()
                        await update.message.reply_text(
                            f"Канал '{CHANNEL_SETTINGS[chat_id]['name']}' подключён.",
                            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data="back_to_main")]])
                        )
                        logger.info(f"Канал подключен вручную: {chat_id} (username={CHANNEL_SETTINGS[chat_id]['username']})")
                    else:
                        # Обновим username на всякий случай
                        CHANNEL_SETTINGS[chat_id]["username"] = chat.username or CHANNEL_SETTINGS[chat_id].get("username", "")
                        save_config()
                        await update.message.reply_text(
                            "Этот канал уже подключён.",
                            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data="back_to_main")]])
                        )
                else:
                    await update.message.reply_text(
                        "Бот не является администратором этого канала. Добавьте бота администратором.",
                        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data="back_to_main")]])
                    )
            except Exception as e:
                logger.error(f"Ошибка подключения канала {chat_id}: {e}")
                await update.message.reply_text(
                    f"Не удалось получить доступ к каналу: {e}",
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data="back_to_main")]])
                )
        else:
            await update.message.reply_text(
                "Неверный формат ID. Пример: -1002972138316",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Назад", callback_data="back_to_main")]])
            )
        return

    await show_main_menu(update, context)

async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Обработчик ошибок"""
    err = context.error
    if any(x in str(err) for x in ["httpx.ReadError", "httpx.ConnectError", "NetworkError", "TimedOut"]):
        return
    try:
        logger.error(f"Необработанная ошибка: {err}")
    except Exception:
        pass

def is_valid_article(article: dict) -> bool:
    """
    Проверяем, что у статьи есть название, описание и картинка.
    """
    return bool(article.get("title")) and bool(article.get("description")) and bool(article.get("image_url"))

async def my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.my_chat_member.chat
    logger.info("my_chat_member: chat_id=%s type=%s new_status=%s", chat.id, chat.type, update.my_chat_member.new_chat_member.status)
    if chat.type != "channel":
        return
    new_status = update.my_chat_member.new_chat_member.status
    chat_id = str(chat.id)
    if new_status in ["administrator", "creator"]:
        if chat_id not in CHANNEL_SETTINGS:
            CHANNEL_SETTINGS[chat_id] = {
                "name": chat.title or f"Channel {chat_id}",
                "username": chat.username or "",   # ✅
                "auto_posting": False,
                "rss_feeds": []
            }
            save_config()
            try:
                await context.bot.send_message(chat_id=chat.id, text=f"Канал '{CHANNEL_SETTINGS[chat_id]['name']}' подключён к автопостингу!")
                logger.info(f"Канал автоматически зарегистрирован: {chat_id}")
            except Exception as e:
                logger.error(f"Не удалось отправить сообщение в канал {chat_id}: {e}")
        else:
            # Обновим username, если он пустой
            if not CHANNEL_SETTINGS[chat_id].get("username"):
                CHANNEL_SETTINGS[chat_id]["username"] = chat.username or ""
                save_config()
    elif new_status in ["left", "kicked"]:
        if chat_id in CHANNEL_SETTINGS:
            del CHANNEL_SETTINGS[chat_id]
            save_config()
            logger.info(f"Канал удален из настроек: {chat_id}")

async def sync_channel_usernames(context: ContextTypes.DEFAULT_TYPE):
    updated = 0
    for chat_id, s in list(CHANNEL_SETTINGS.items()):
        if not s.get("username"):
            try:
                chat = await context.bot.get_chat(int(chat_id))
                s["username"] = chat.username or ""
                CHANNEL_SETTINGS[chat_id] = s
                updated += 1
            except Exception as e:
                logger.warning(f"Не получил username для {chat_id}: {e}")
    if updated:
        save_config()
        logger.info("Обновлены username для %s каналов", updated)

async def show_main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Главное меню бота"""
    keyboard = [
        [InlineKeyboardButton("Мои каналы", callback_data="list_channels")],
        [InlineKeyboardButton("Подключить канал", callback_data="link_channel")],
        [InlineKeyboardButton("Инструкция", callback_data="how_to")]
    ]
    text = "🤖 Главное меню бота автопостинга\n\n"
    text += f"📢 Подключено каналов: {len(CHANNEL_SETTINGS)}\n"
    active_channels = sum(1 for s in CHANNEL_SETTINGS.values() if s.get('auto_posting', False))
    text += f"✅ Активных каналов: {active_channels}"
    reply_markup = InlineKeyboardMarkup(keyboard)
    if hasattr(update, 'callback_query') and update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=reply_markup)
    else:
        await update.message.reply_text(text, reply_markup=reply_markup)

async def private_text_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Маршрутизатор текстовых сообщений в приватном чате"""
    if not update.message:
        return
    logger.info("private text from %s: %s", update.effective_user.id if update.effective_user else None, update.message.text[:100] if update.message.text else None)
    if context.user_data.get("awaiting_rss_url_for_channel") or context.user_data.get("awaiting_channel_id"):
        await try_capture_text_inputs(update, context)
        return
    await show_main_menu(update, context)

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Команда /start"""
    logger.info("/start from chat_id=%s type=%s", update.effective_chat.id if update.effective_chat else None, update.effective_chat.type if update.effective_chat else None)
    if update.effective_chat and update.effective_chat.type == "channel":
        await handle_channel_start(update, context)
        return
    if update.message:
        await show_main_menu(update, context)

async def cmd_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Команда /menu"""
    await show_main_menu(update, context)

async def post_single_channel(context: ContextTypes.DEFAULT_TYPE, chat_id_str: str) -> bool:
    """Опубликовать один пост в канал"""
    settings = CHANNEL_SETTINGS.get(chat_id_str)
    if not settings or not settings.get("rss_feeds"):
        return False
    chat_id = int(chat_id_str)
    for rss_url in settings["rss_feeds"]:
        try:
            feed = fetch_rss_feed(rss_url)
            if not feed or not hasattr(feed, 'entries') or not feed.entries:
                continue
            for entry in feed.entries[:10]:
                try:
                    parsed_data = parse_feed_entry(entry)
                    if not parsed_data.get("link"):
                        continue
                    if not is_valid_article(parsed_data):   # 🔥 фильтрация
                        continue
                    if is_article_posted(chat_id_str, parsed_data["link"]):
                        continue
                    content = parsed_data.get("full_content", "")
                    if content:
                        try:
                            rephrased_content = rephrase_text_with_ai(content)
                        except Exception as e:
                            logger.warning(f"Ошибка перефразирования: {e}")
                            rephrased_content = content[:2000] if len(content) > 2000 else content
                    else:
                        rephrased_content = parsed_data.get("description", "")[:2000]
                    post_text = format_telegram_post(parsed_data.get("title", "Без названия"), rephrased_content, settings["name"], chat_id_str)
                    await context.bot.send_photo(chat_id=chat_id, photo=parsed_data["image_url"], caption=post_text[:1024], parse_mode="HTML")
                    mark_article_posted(chat_id_str, parsed_data["link"])
                    logger.info(f"Пост опубликован вручную в канале {chat_id_str}")
                    return True
                except Exception as e:
                    logger.error(f"Ошибка обработки записи: {e}")
                    continue
        except Exception as e:
            logger.error(f"Ошибка обработки RSS {rss_url}: {e}")
            continue
    return False

def _clean_text(html: str) -> str:
    """Убираем HTML, неразрывные пробелы и схлопываем пустоты."""
    if not html:
        return ""
    txt = BeautifulSoup(html, 'html.parser').get_text(separator=' ', strip=True)
    txt = txt.replace('\u00a0', ' ')
    txt = re.sub(r'\s+', ' ', txt).strip()
    return txt

def parse_feed_entry(entry):
    """Парсинг записи RSS. Описание берём ТОЛЬКО из RSS (description/summary)."""
    title = _clean_text(getattr(entry, 'title', '') or '') or "Без названия"
    link = getattr(entry, 'link', '') or ''

    # Описание — строго из RSS (description/summary). Никаких подгрузок с сайта.
    raw_desc = ""
    if hasattr(entry, 'description') and entry.description:
        raw_desc = entry.description
    elif hasattr(entry, 'summary') and entry.summary:
        raw_desc = entry.summary
    description = _clean_text(raw_desc)

    # Теги (необязательно)
    tags = [getattr(t, 'term', '').lower() for t in getattr(entry, 'tags', [])] if hasattr(entry, 'tags') else []

    # Картинка: media, enclosure, link[type=image]
    image_url = None
    if hasattr(entry, 'media_content') and entry.media_content:
        for media in entry.media_content:
            if str(media.get('type', '')).startswith('image'):
                image_url = media.get('url')
                break
    if not image_url and hasattr(entry, 'enclosures') and entry.enclosures:
        for enc in entry.enclosures:
            if str(enc.get('type', '')).startswith('image'):
                image_url = enc.get('url')
                break
    if not image_url and hasattr(entry, 'links'):
        for li in entry.links:
            if 'image' in str(li.get('type', '')) and li.get('href'):
                image_url = li['href']
                break

    # Флаг «описание действительно есть и оно не пустое»
    has_meaningful_desc = bool(description and len(description) >= 15)  # можно подправить порог

    return {
        "title": title,
        "description": description,
        "has_rss_description": has_meaningful_desc,  # <-- этим полем будем фильтровать
        "link": link,
        "image_url": image_url,
        "tags": tags
    }

def is_valid_article(article: dict) -> bool:
    """
    Берём только новости, у которых есть:
    - заголовок,
    - ОПИСАНИЕ ИЗ RSS (не пустое, не один пробел),
    - картинка.
    """
    return bool(article.get("title")) and bool(article.get("image_url")) and bool(article.get("has_rss_description"))


def main():
    """Запуск бота"""
    load_config()
    load_posted_articles()
    logger.info("Запуск бота...")

    request_kwargs = {}
    if PROXY_URL:
        request_kwargs["proxy"] = PROXY_URL
        logger.info("Используется прокси: %s", PROXY_URL)

    req = HTTPXRequest(**request_kwargs)
    application = Application.builder().token(BOT_TOKEN).request(req).build()

    # Автопостинг каждые 90 минут, но первый запуск тоже через 90 минут (не через 30 сек!)
    application.job_queue.run_repeating(send_post_to_channel, interval=5400, first=5400)
    logger.info("Планировщик автопостинга настроен (каждые 90 минут)")

    # Очистка старых статей каждые 24 часа
    application.job_queue.run_repeating(lambda context: cleanup_old_articles(), interval=86400, first=3600)
    logger.info("Планировщик очистки настроен (каждые 24 часа)")

    application.add_handler(ChatMemberHandler(my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    application.add_handler(CommandHandler("start", cmd_start))
    application.add_handler(CommandHandler("menu", cmd_menu))
    application.add_handler(CallbackQueryHandler(button_handler))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, private_text_router))
    application.add_error_handler(on_error)

    application.run_polling()

if __name__ == "__main__":
    main()