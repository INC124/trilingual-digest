import os
import re
import sys
import json
import random
import asyncio
import datetime
import pytz
import requests
from bs4 import BeautifulSoup
import google.generativeai as genai
import edge_tts

# ==========================================
# 1. 基本環境與 API 設定
# ==========================================
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
if not GEMINI_API_KEY:
    raise ValueError("找不到 GEMINI_API_KEY 環境變數，請確認 GitHub Secrets 設定！")

genai.configure(api_key=GEMINI_API_KEY)

TZ = pytz.timezone("Asia/Taipei")
NOW = datetime.datetime.now(TZ)
TODAY_STR = NOW.strftime("%Y-%m-%d")

WEEKDAY_ZH_MAP = {
    0: "一",
    1: "二",
    2: "三",
    3: "四",
    4: "五",
    5: "六",
    6: "日",
}
TODAY_DISPLAY_DATE = f"{NOW.strftime('%Y.%m.%d')} ({WEEKDAY_ZH_MAP[NOW.weekday()]})"

# 試閱/版本後綴：例如傳入 "v1" 會產出 2026-11-20v1，且不覆蓋正式版 latest.json 與首頁清單
VERSION_SUFFIX = os.environ.get("VERSION_SUFFIX", "").strip()
ARTICLE_ID = f"{TODAY_STR}{VERSION_SUFFIX}"
IS_TEST_VERSION = bool(VERSION_SUFFIX)

# 若需強制重產已存在的今日正式版，可設 FORCE_REGENERATE=true
FORCE_REGENERATE = os.environ.get("FORCE_REGENERATE", "").strip().lower() in {"1", "true", "yes"}

MONTH_DAY_ZH = f"{NOW.month}月{NOW.day}日"
MONTH_DAY_EN = NOW.strftime("%B %d")

# 與 GitHub Pages (/ root) 對齊的根目錄輸出路徑
OUTPUT_DIR = "."
AUDIO_DIR = os.path.join(OUTPUT_DIR, "audio")
ARCHIVE_DIR = os.path.join(OUTPUT_DIR, "archive")
RSS_POOL_FILE = os.path.join(OUTPUT_DIR, "rss_pool.json")
os.makedirs(AUDIO_DIR, exist_ok=True)
os.makedirs(ARCHIVE_DIR, exist_ok=True)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
}

# ==========================================
# 2. 三語多來源 RSS 設定池
# ==========================================
RSS_SOURCES = {
    "en": [
        {"name": "BBC World", "url": "https://feeds.bbci.co.uk/news/world/rss.xml"},
        {"name": "AP News", "url": "https://feedx.net/rss/ap.xml"},
        {"name": "The Japan Times", "url": "https://www.japantimes.co.jp/feed/"},
        {"name": "The Japan News", "url": "https://japannews.yomiuri.co.jp/feed/"},
        {"name": "SoraNews24", "url": "https://soranews24.com/feed/"},
        {"name": "Unseen Japan", "url": "https://unseen-japan.com/feed/"},
        {"name": "Tokyo Weekender", "url": "https://www.tokyoweekender.com/japan-life/news-and-opinion/feed/"},
        {"name": "Spoon & Tamago", "url": "https://spoon-tamago.com/feed/"},
        {"name": "Vietnam News Society", "url": "https://vietnamnews.vn/rss/society.rss"},
        {"name": "FluentU Japanese", "url": "https://www.fluentu.com/blog/japanese/feed/"},
    ],
    "ja": [
        {"name": "NHK News 主要", "url": "https://www3.nhk.or.jp/rss/news/cat0.xml"},
        {"name": "NHK 社会", "url": "https://www3.nhk.or.jp/rss/news/cat1.xml"},
        {"name": "NHK 科学・文化", "url": "https://www3.nhk.or.jp/rss/news/cat3.xml"},
        {"name": "NHK 暮らし・生活", "url": "https://www3.nhk.or.jp/rss/news/cat5.xml"},
        {"name": "苫小牧民報", "url": "https://www.tomamin.co.jp/feed"},
        {"name": "KBS World 日文今日新聞", "url": "http://world.kbs.co.kr/rss/rss_news.htm?lang=j&today=Y"},
        {"name": "KBS World 日文文化", "url": "http://world.kbs.co.kr/rss/rss_news.htm?lang=j&id=Cu"},
    ],
    "vi": [
        {"name": "Tuổi Trẻ", "url": "https://tuoitre.vn/rss/tin-moi-nhat.rss"},
        {"name": "Người Việt", "url": "https://www.nguoi-viet.com/feed/"},
        {"name": "Thanh Niên", "url": "https://thanhnien.vn/rss/home.rss"},
        {"name": "Gia đình & Xã hội", "url": "https://giadinh.suckhoedoisong.vn/rss/home.rss"},
    ],
}

# 每日內容切角（結合當天真實新聞、歷史同月同日、生活文化與節慶小故事）
ANGLE_POOL = [
    {
        "name": "當日真實新聞與生活影響",
        "instruction": (
            "從下方素材中挑選一則具體真實事件，寫出明確的人事時地物與它對一般人日常生活的影響，"
            "避免空泛的總結或口號。"
        ),
    },
    {
        "name": "歷史上同月同日（{md_zh} / {md_en}）的真實事件或文化里程碑",
        "instruction": (
            f"優先結合「歷史上 {MONTH_DAY_ZH}（{MONTH_DAY_EN}）曾發生的真實事件、發明、文化作品或生活變遷」"
            f"（若素材中無直接關聯，可獨立選取歷史上 {MONTH_DAY_ZH} 確有記載的真實故事），"
            f"寫出當時的具體場景與細節，並點出它與現代生活的連結。"
        ),
    },
    {
        "name": "貼近日常的生活文化與飲食小故事",
        "instruction": (
            "從素材或在地文化脈絡中，聚焦一個具體的生活細節、街頭飲食、地方習慣或工藝設計，"
            "描述人們實際怎麼做、在哪裡發生、有什麼獨特之處，讓讀者有身歷其境的畫面感。"
        ),
    },
    {
        "name": "節慶習俗、季節更迭與地方風情",
        "instruction": (
            f"結合 {MONTH_DAY_ZH} 前後的季節氛圍、傳統節慶習俗或素材中的地方活動，"
            f"具體描寫當地人如何準備、吃什麼、做什麼活動，避免只用形容詞讚美。"
        ),
    },
]

# ==========================================
# 3. RSS 素材抓取、累積池與歷史關鍵字硬過濾
# ==========================================
def clean_html_text(raw_html: str, max_len: int = 280) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()
    if len(text) > max_len:
        text = text[:max_len].rstrip() + "..."
    return text


def fetch_single_rss(source_name: str, url: str, per_source_limit: int = 8) -> list:
    items = []
    try:
        resp = requests.get(url, headers=HEADERS, timeout=12)
        resp.raise_for_status()
        resp.encoding = resp.apparent_encoding or "utf-8"

        soup = BeautifulSoup(resp.text, "xml")
        entries = soup.find_all("item")
        if not entries:
            entries = soup.find_all("entry")

        for entry in entries[:per_source_limit]:
            title_tag = entry.find("title")
            desc_tag = entry.find("description") or entry.find("summary") or entry.find("content")
            title = clean_html_text(title_tag.get_text() if title_tag else "", max_len=140)
            desc = clean_html_text(desc_tag.get_text() if desc_tag else "", max_len=280)
            if title:
                items.append({
                    "source": source_name,
                    "title": title,
                    "summary": desc,
                })
    except Exception as e:
        print(f"⚠️ RSS 抓取略過 [{source_name}]: {e}")
    return items


def load_rss_pool() -> dict:
    empty = {"en": [], "ja": [], "vi": []}
    if not os.path.exists(RSS_POOL_FILE):
        return empty
    try:
        with open(RSS_POOL_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {k: list(data.get(k) or []) for k in ("en", "ja", "vi")}
    except Exception as e:
        print(f"⚠️ 讀取 {RSS_POOL_FILE} 失敗，改用空池：{e}")
    return empty


def save_rss_pool(pool_by_lang: dict) -> None:
    try:
        with open(RSS_POOL_FILE, "w", encoding="utf-8") as f:
            json.dump(pool_by_lang, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"⚠️ 儲存 {RSS_POOL_FILE} 失敗：{e}")


def load_recent_published_titles(limit_issues: int = 12) -> dict:
    """從 archive/*.json 與 latest.json 蒐集近期已出刊的各語系標題，供避重參考。"""
    recent_titles = {"en": [], "ja": [], "vi": []}
    files = []

    if os.path.isdir(ARCHIVE_DIR):
        json_files = sorted(
            [f for f in os.listdir(ARCHIVE_DIR) if f.endswith(".json")],
            reverse=True,
        )
        files.extend(os.path.join(ARCHIVE_DIR, f) for f in json_files[:limit_issues])

    latest_path = os.path.join(OUTPUT_DIR, "latest.json")
    if os.path.exists(latest_path):
        files.append(latest_path)

    seen_keys = set()
    for fp in files:
        try:
            with open(fp, "r", encoding="utf-8") as f:
                data = json.load(f)
            records = (
                data.get("articles")
                if isinstance(data, dict) and isinstance(data.get("articles"), list)
                else [data]
            )
            for rec in records:
                if not isinstance(rec, dict):
                    continue
                key = str(rec.get("article_id") or rec.get("date") or fp)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                for lang in ("en", "ja", "vi"):
                    sec = rec.get(lang)
                    if isinstance(sec, dict):
                        t = (sec.get("title") or "").strip()
                        zt = (sec.get("zh_title") or "").strip()
                        label = f"{t}（{zt}）" if (t and zt) else (t or zt)
                        if label and label not in recent_titles[lang]:
                            recent_titles[lang].append(label)
        except Exception as e:
            print(f"⚠️ 讀取歷史文章略過 [{fp}]: {e}")

    return recent_titles


def extract_blocked_keywords(recent_titles: list) -> set:
    """從近期已出刊標題中萃取出具辨識度的核心詞彙（漢字詞、片假名長詞、英文/越文長單字）。"""
    stopwords = {
        "日本", "韓国", "世界", "発表", "開催", "開始", "決定", "調査", "地域", "生活", "文化",
        "伝統", "伝統的", "登録", "延長", "協定", "金融", "安定",
        "ニュース", "について", "する", "なる", "ある", "いる", "こと", "ため", "など",
        "Tokyo", "Japan", "World", "Daily", "News", "Public", "Winter", "During",
        "across", "from", "with", "into", "over", "after", "before",
    }
    keywords = set()
    for title in recent_titles:
        # 日文/中文漢字詞（2字以上）與片假名詞（3字以上）
        for w in re.findall(r"[\u4e00-\u9fff]{2,}|[\u30a0-\u30ff]{3,}", title):
            if w not in stopwords:
                keywords.add(w)
        # 英文與越南文實詞（4字母以上）
        for w in re.findall(r"[A-Za-zÀ-ỹ]{4,}", title):
            if w not in stopwords and w.lower() not in stopwords:
                keywords.add(w.lower())
    return keywords


def is_topic_repeated(item: dict, blocked_keywords: set) -> bool:
    """只要候選新聞的標題或摘要命中近期已出刊核心詞彙，直接視為重複題材。"""
    text = f"{item.get('title', '')} {item.get('summary', '')}"
    text_lower = text.lower()
    hits = 0
    for kw in blocked_keywords:
        if kw in text or kw in text_lower:
            hits += 1
            # 只要命中 1 個高辨識度日/中專有名詞（如 韓紙、ユネスコ、無形文化遺産）直接剔除
            if len(kw) >= 2 and re.search(r"[\u4e00-\u9fff\u30a0-\u30ff]", kw):
                return True
            # 英文/越文命中 2 個以上核心字彙即剔除
            if hits >= 2:
                return True
    return False


def gather_rss_seeds() -> dict:
    """合併新抓與舊累積的 RSS 素材（允許使用較舊條目），並硬性過濾掉近期已寫過的主題關鍵字。"""
    seeds = {"en": [], "ja": [], "vi": []}
    saved_pool = load_rss_pool()
    recent_published = load_recent_published_titles(limit_issues=12)

    for lang, source_list in RSS_SOURCES.items():
        fresh_items = []
        for src in source_list:
            fetched = fetch_single_rss(src["name"], src["url"], per_source_limit=8)
            for item in fetched:
                item["first_seen"] = TODAY_STR
                item["used_count"] = 0
            fresh_items.extend(fetched)

        merged_map = {}
        for old in saved_pool.get(lang, []):
            k = (old.get("source", ""), old.get("title", ""))
            if k[1]:
                merged_map[k] = old
        for new_item in fresh_items:
            k = (new_item.get("source", ""), new_item.get("title", ""))
            if k[1] and k not in merged_map:
                merged_map[k] = new_item

        # 保留近 120 筆較新條目 + 隨機留存 30 筆較舊素材（不一定要抓最新，舊資訊也可留存備用）
        all_items = list(merged_map.values())
        if len(all_items) > 150:
            recent_part = all_items[-120:]
            older_part = all_items[:-120]
            random.shuffle(older_part)
            all_items = older_part[:30] + recent_part

        saved_pool[lang] = all_items

        # 硬性過濾掉包含近期已出刊關鍵字的條目（例如「韓紙」「ユネスコ」會被直接剔除）
        blocked = extract_blocked_keywords(recent_published.get(lang, []))
        filtered_items = [x for x in all_items if not is_topic_repeated(x, blocked)]
        pool_to_sample = filtered_items if len(filtered_items) >= 6 else all_items

        unused = [x for x in pool_to_sample if int(x.get("used_count", 0)) == 0]
        candidates = unused if len(unused) >= 10 else pool_to_sample
        seeds[lang] = random.sample(candidates, k=min(10, len(candidates)))
        print(
            f"✅ [{lang.upper()}] 素材庫 {len(all_items)} 筆 → 過濾重複後剩 {len(filtered_items)} 筆，"
            f"抽樣 {len(seeds[lang])} 則供寫作參考"
        )

    save_rss_pool(saved_pool)
    return seeds


# ==========================================
# 4. 語言清洗、日文假名防呆與格式檢查
# ==========================================
KANJI_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
RUBY_BLOCK_RE = re.compile(r"<ruby>.*?</ruby>", flags=re.DOTALL)


def clean_ja_spacing(text: str) -> str:
    """清理日文漢字與假名之間意外出現的多餘空白（保留換行與正常標點後空白）"""
    if not text:
        return ""

    def _clean_ruby_match(m):
        block = m.group(0)
        return re.sub(r"[ \u3000]+", "", block)

    text = RUBY_BLOCK_RE.sub(_clean_ruby_match, text)
    text = re.sub(
        r"(?<=[\u3400-\u4dbf\u4e00-\u9fff])[ \u3000]+(?=[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff])",
        "",
        text,
    )
    text = re.sub(
        r"(?<=[\u3040-\u30ff])[ \u3000]+(?=[\u3400-\u4dbf\u4e00-\u9fff])",
        "",
        text,
    )
    return text


def get_missing_kanji(ruby_html: str) -> list:
    """找出日文 HTML 中尚未被 <ruby>...</ruby> 包覆的漢字"""
    without_ruby = RUBY_BLOCK_RE.sub("", ruby_html or "")
    return KANJI_RE.findall(without_ruby)


def ensure_complete_ja_ruby(ruby_html: str, model_names: list, max_retries: int = 2) -> str:
    """確保日文內容中的常用漢字皆有 <ruby>漢字<rt>ふりがな</rt></ruby> 標音，並移除多餘空白"""
    current = clean_ja_spacing(ruby_html or "")
    if not current:
        return current

    for attempt in range(1, max_retries + 1):
        missing = get_missing_kanji(current)
        if not missing:
            return current

        unique_missing = list(dict.fromkeys(missing))
        print(f"⚠️ [JA] 第 {attempt} 次假名檢查發現漏標漢字：{', '.join(unique_missing)}")

        fix_prompt = (
            "請幫以下日文內容補齊所有尚未加上注音的漢字，使用 <ruby>漢字<rt>ふりがな</rt></ruby> 格式。\n"
            "嚴格規則：\n"
            "1. 只能針對尚未加上 <ruby> 的漢字加上 <ruby>漢字<rt>...</rt></ruby>，不可擅自改寫原本的句子、詞彙或段落換行（\\n\\n）。\n"
            "2. 已存在的 <ruby>...</ruby> 標籤請完整保留，不要拆散或改動。\n"
            "3. 若某個詞的部分漢字已加 ruby 但另一部分漏標（例如詞幹或複合詞），請合併為正確完整的 <ruby>詞彙<rt>...</rt></ruby> 或補齊漏標漢字。\n"
            "4. 片假名、平假名、標點符號與數字不需加 <ruby>。\n"
            "5. 只輸出處理後的日文內容，不要加任何說明文字或 Markdown 程式碼區塊。\n\n"
            f"內容：\n{current}"
        )

        updated = ""
        for m_name in model_names:
            try:
                m = genai.GenerativeModel(
                    model_name=m_name,
                    generation_config={"temperature": 0.2},
                )
                res = m.generate_content(fix_prompt)
                cand = (res.text or "").strip()
                cand = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", cand, flags=re.IGNORECASE).strip()
                if cand:
                    updated = clean_ja_spacing(cand)
                    break
            except Exception as e:
                print(f"⚠️ [JA] 補標模型 {m_name} 呼叫失敗：{e}")
                continue

        if not updated:
            break
        current = updated

    remain = get_missing_kanji(current)
    if remain:
        print(f"⚠️ [JA] 補標後仍有少數漢字未標註：{', '.join(dict.fromkeys(remain))}")
    return current


def clean_vi_text(text: str) -> str:
    if not text:
        return ""
    text = re.sub(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]+", "", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text


def sanitize_vi_data(vi_obj: dict) -> dict:
    if not isinstance(vi_obj, dict):
        return vi_obj
    for key in ["title", "content", "audio_text"]:
        if key in vi_obj and isinstance(vi_obj[key], str):
            vi_obj[key] = clean_vi_text(vi_obj[key])
    if "vocab" in vi_obj and isinstance(vi_obj["vocab"], list):
        cleaned_vocab = []
        for item in vi_obj["vocab"]:
            if not isinstance(item, dict):
                continue
            item["word"] = clean_vi_text(item.get("word", ""))
            item["example"] = clean_vi_text(item.get("example", ""))
            cleaned_vocab.append(item)
        vi_obj["vocab"] = cleaned_vocab
    return vi_obj


def strip_ruby_tags(html_text: str) -> str:
    if not html_text:
        return ""
    soup = BeautifulSoup(html_text, "html.parser")
    for rt in soup.find_all(["rt", "rp"]):
        rt.decompose()
    return re.sub(r"\s+", " ", soup.get_text()).strip()


def has_enough_zh(text: str, min_chars: int = 25) -> bool:
    if not text:
        return False
    zh_chars = re.findall(r"[\u4e00-\u9fff]", text)
    return len(zh_chars) >= min_chars


def translate_to_zh_tw(source_text: str, lang_name: str, model_names: list) -> str:
    if not source_text.strip():
        return ""
    trans_prompt = (
        f"請將以下{lang_name}短文翻譯成自然流暢的「繁體中文」，"
        f"保留原本段落結構，只輸出繁體中文譯文，不要加任何說明或原文：\n\n{source_text}"
    )
    for m_name in model_names:
        try:
            m = genai.GenerativeModel(
                model_name=m_name,
                generation_config={"temperature": 0.3},
            )
            res = m.generate_content(trans_prompt)
            out = (res.text or "").strip()
            out = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", out).strip()
            if has_enough_zh(out, min_chars=20):
                return out
        except Exception as e:
            print(f"⚠️ [{lang_name}] 補翻模型 {m_name} 失敗：{e}")
            continue
    return ""


def summarize_zh_subtitle(section: dict, fallback_lang_label: str) -> str:
    explicit_sub = (section.get("zh_title") or section.get("subtitle") or "").strip()
    if explicit_sub:
        return explicit_sub

    trans = (section.get("translation") or "").strip()
    first_line = trans.splitlines()[0].strip() if trans else ""
    first_sent = re.split(r"[。！？!?]", first_line)[0].strip()
    candidate = first_sent or first_line
    if len(candidate) > 36:
        candidate = candidate[:35].rstrip() + "…"
    return candidate or f"{fallback_lang_label}精選短文"


# ==========================================
# 5. Gemini 文章生成（已整合歷史避重、新舊素材與分級規範）
# ==========================================
def generate_trilingual_digest(seeds: dict) -> dict:
    day_index = NOW.toordinal()
    angle = ANGLE_POOL[day_index % len(ANGLE_POOL)]
    angle_name = angle["name"].format(md_zh=MONTH_DAY_ZH, md_en=MONTH_DAY_EN)
    angle_instruction = angle["instruction"]
    recent_published = load_recent_published_titles(limit_issues=12)

    cross_inspiration = [
        s for s in seeds["en"]
        if s["source"] in {
            "SoraNews24", "Unseen Japan", "Tokyo Weekender",
            "Spoon & Tamago", "FluentU Japanese", "Vietnam News Society"
        }
    ][:3]

    prompt = f"""
你是一位擅長說故事、觀察細膩的多語專欄作家與語言教練。今天是 {TODAY_STR}（{MONTH_DAY_ZH} / {MONTH_DAY_EN}）。
請為「Daily Trilingual Digest（每日三語精選）」撰寫今天的 **英文（en）、日文（ja）、越南文（vi）** 三篇短文。

### 今日寫作切角：{angle_name}
{angle_instruction}

### 近期已出刊主題（務必避開相同事件、相同主軸或高度重複的題材，即使是不同媒體的報導也請跳過）：
- **英文近期已出刊**：{json.dumps(recent_published["en"], ensure_ascii=False)}
- **日文近期已出刊**：{json.dumps(recent_published["ja"], ensure_ascii=False)}
- **越南文近期已出刊**：{json.dumps(recent_published["vi"], ensure_ascii=False)}

### 核心寫作要求（務必嚴格遵守）：
1. **避免重複與空泛**：
   - 素材池包含近期與較舊的條目（舊資訊也可使用），請優先挑選與「近期已出刊主題」**完全不同事件／不同題材**的一則來寫（特別注意：若歷史清單中已有韓紙、無形文化遺產或相同活動，絕對不可再選）。
   - 絕對不要寫「這展現了文化之美」「隨著時代變遷」「令人深思」這類空洞套話。
   - 每篇必須鎖定 **單一具體事件、歷史同月同日真實故事、或具體的生活/飲食/節慶場景**，寫出清楚的「誰、在哪裡、做了什麼、有什麼具體細節或有趣轉折」。
   - 若引用歷史上 {MONTH_DAY_ZH} 的事件，必須是真實確切的歷史事件，不可杜撰年份或虛構人物。
2. **三語難度分級規範（降低閱讀負擔，提升學習成就感）**：
   - **英文（en）— 目標約「全民英檢 GEPT 中級」**：
     - 句長適中、主從句結構清楚，避免過度複雜的倒裝、艱深分詞構句或冗長修飾語堆疊。
     - 詞彙以常見新聞與日常／職場核心字彙為主；遇到較難詞彙或專有名詞時，透過自然上下文或簡短同位語帶出意思，不硬塞艱澀學術字。
     - 精選詞彙（`vocab`）也以 GEPT 中級左右實用單字／片語為主。
   - **日文（ja）— 目標約「JLPT N3」**：
     - 文法與句型以 N4～N3 常見表現為主（如原因理由、對比、傳聞、假設、輕微推測等），減少 N1/N2 偏書面或硬派敬語的文言結構。
     - 詞彙與漢字貼近日常與基礎新聞閱讀，避免冷僻生硬的抽象詞彙；段落節奏明快。
     - 精選詞彙（`vocab`）以 N3 程度常用詞彙為主。
   - **越南文（vi）— 目標約「CEFR B1」**：
     - 句型自然連貫，能清楚交代事件背景、因果關係與人物行動／觀點，避免過度口語碎念或過於艱深的文言／專業術語。
     - 詞彙聚焦在生活、社會、文化與日常時事的中階核心詞彙；遇到較專業或抽象的詞彙時，用簡單說明句帶出重點。
     - 精選詞彙（`vocab`）以 B1 程度實用詞彙為主。
3. **篇幅設定（約 150 字左右）**：
   - **英文（en）`content`**：約 **130～165 個英文單字（words）**，分成 2 個自然段落，敘事流暢、有畫面感。
   - **日文（ja）`content`**：約 **160～220 個日文字元（含標點，不含 `<ruby>` 標籤字元）**，自然道地的書面生活敘事，分成 2 個段落。
   - **越南文（vi）`content`**：約 **130～170 個越南文詞（words）**，自然道地、貼近日常，分成 2 個段落。
   - **繁體中文全譯 `translation`**：每篇皆附通順自然的繁體中文翻譯，約 **150～200 個中文字**。**`translation` 欄位必須是繁體中文，絕對不可照抄原文（尤其是越南文篇的全譯必須翻成繁體中文，不可留成越南文）**。
4. **三語題材互補、不要三篇寫同一件事**：
   - 英文篇可從英文素材池挑選國際新聞、設計藝術或跨文化故事（也可結合今日切角）。
   - 日文篇從日文素材池（或結合日本季節/生活/歷史同月同日切角）撰寫純正日文短文。
   - 越南文篇從越南文素材池（或結合越南生活飲食/節慶/歷史同月同日切角）撰寫純正越南文短文。
5. **日文標音規則（ja）**：
   - 日文 `content` 中的**每一個漢字**都必須加上 `<ruby>漢字<rt>ふりがな</rt></ruby>` 標音，不可漏標任何一個漢字，也不可只標一半（片假名、平假名、標點與數字不需加 ruby；漢字之間不要多加空白）。
   - `audio_text` 則提供「完全不含 HTML 標籤」的純日文文本供 TTS 朗讀。
6. **越南文純淨度規則（vi）**：
   - 越南文 `title`、`content`、`audio_text`、`vocab.word`、`vocab.example` **必須 100% 為純正越南文**，嚴禁夾雜任何中文字、日文假名或無關英文單字；而 `vi.translation`、`vocab.meaning`、`vocab.example_zh` 則必須為**繁體中文**。
7. **精選詞彙（vocab）**：
   - 每種語言挑出 **4 個** 最值得學習的關鍵詞彙或片語，附上詞性（`pos`：如 n. / v. / adj. / adv. / phr.）、繁體中文釋義（`meaning`），以及一句與本文情境相關的短例句（`example`）與例句中文翻譯（`example_zh`）。

### 參考素材池（請從中挑選最具體且不重複的一則發揮，勿將多則硬湊成大雜燴）：
- **英文素材（EN Seeds）**：
{json.dumps(seeds["en"], ensure_ascii=False, indent=2)}

- **日文素材（JA Seeds）**：
{json.dumps(seeds["ja"], ensure_ascii=False, indent=2)}

- **越南文素材（VI Seeds）**：
{json.dumps(seeds["vi"], ensure_ascii=False, indent=2)}

- **亞洲生活文化補充靈感（僅供題材參考，請轉寫為對應目標語言）**：
{json.dumps(cross_inspiration, ensure_ascii=False, indent=2)}

### 輸出格式（必須為合法 JSON，勿加 Markdown 程式碼區塊以外的多餘說明）：
{{
  "date": "{ARTICLE_ID}",
  "angle": "{angle_name}",
  "en": {{
    "level": "GEPT Intermediate",
    "source_note": "參考來源名稱或歷史主題",
    "title": "具體有吸引力的英文標題（GEPT 中級程度）",
    "zh_title": "12～24 字的繁體中文標題摘要",
    "content": "約 130-165 英文單字的正文（GEPT 中級程度，可用 \\n\\n 分兩段）",
    "audio_text": "供朗讀的純英文正文",
    "translation": "約 150-200 字的流暢繁體中文全譯（必須為繁體中文）",
    "vocab": [
      {{
        "word": "單字或片語",
        "pos": "n.",
        "meaning": "繁體中文釋義",
        "example": "英文例句",
        "example_zh": "例句繁體中文翻譯"
      }}
    ]
  }},
  "ja": {{
    "level": "JLPT N3",
    "source_note": "參考來源名稱或歷史主題",
    "title": "具體有吸引力的日文標題（JLPT N3 程度，純文字，不加 ruby）",
    "zh_title": "12～24 字的繁體中文標題摘要",
    "content": "約 160-220 字元的日文正文（JLPT N3 程度，每個漢字皆附 <ruby>漢<rt>かん</rt></ruby> 標音，可用 \\n\\n 分兩段）",
    "audio_text": "供朗讀的純日文正文（不含任何 HTML 標籤）",
    "translation": "約 150-200 字的流暢繁體中文全譯（必須為繁體中文）",
    "vocab": [
      {{
        "word": "日文單字（可附假名讀音）",
        "pos": "名詞",
        "meaning": "繁體中文釋義",
        "example": "日文例句（純文字）",
        "example_zh": "例句繁體中文翻譯"
      }}
    ]
  }},
  "vi": {{
    "level": "CEFR B1",
    "source_note": "參考來源名稱或歷史主題",
    "title": "具體有吸引力的純正越南文標題（CEFR B1 程度）",
    "zh_title": "12～24 字的繁體中文標題摘要",
    "content": "約 130-170 詞的純正越南文正文（CEFR B1 程度，可用 \\n\\n 分兩段）",
    "audio_text": "供朗讀的純正越南文正文",
    "translation": "約 150-200 字的流暢繁體中文全譯（必須為繁體中文，不可照抄越南文）",
    "vocab": [
      {{
        "word": "純正越南文單字或片語",
        "pos": "n.",
        "meaning": "繁體中文釋義",
        "example": "純正越南文例句",
        "example_zh": "例句繁體中文翻譯"
      }}
    ]
  }}
}}
"""

    candidate_models = [
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
        "gemini-3.0-flash",
    ]
    response = None
    last_err = None
    for m_name in candidate_models:
        try:
            model = genai.GenerativeModel(
                model_name=m_name,
                generation_config={
                    "temperature": 0.75,
                    "response_mime_type": "application/json",
                },
            )
            response = model.generate_content(prompt)
            print(f"✅ 成功使用模型：{m_name}")
            break
        except Exception as e:
            print(f"⚠️ 模型 {m_name} 呼叫失敗，嘗試下一個：{e}")
            last_err = e

    if response is None:
        raise RuntimeError(f"所有候選 Gemini 模型皆無法使用：{last_err}")

    raw_text = response.text.strip()
    raw_text = re.sub(r"^```json\s*|\s*```$", "", raw_text, flags=re.IGNORECASE).strip()
    data = json.loads(raw_text)

    if "ja" in data and isinstance(data["ja"], dict):
        data["ja"]["content"] = ensure_complete_ja_ruby(
            data["ja"].get("content", ""),
            candidate_models,
            max_retries=2,
        )
        if not data["ja"].get("audio_text"):
            data["ja"]["audio_text"] = strip_ruby_tags(data["ja"].get("content", ""))
        else:
            data["ja"]["audio_text"] = clean_ja_spacing(strip_ruby_tags(data["ja"]["audio_text"]))

    if "vi" in data and isinstance(data["vi"], dict):
        data["vi"] = sanitize_vi_data(data["vi"])
        if not data["vi"].get("audio_text"):
            data["vi"]["audio_text"] = clean_vi_text(data["vi"].get("content", ""))

    # 全譯防呆：若未翻成足夠繁體中文，自動補翻一次
    lang_label_map = {"en": "英文", "ja": "日文", "vi": "越南文"}
    for k, zh_label in lang_label_map.items():
        if k in data and isinstance(data[k], dict):
            sec = data[k]
            if not has_enough_zh(sec.get("translation", ""), min_chars=25):
                plain_src = strip_ruby_tags(sec.get("content", "")) if k == "ja" else sec.get("content", "")
                fixed_zh = translate_to_zh_tw(plain_src, zh_label, candidate_models)
                if fixed_zh:
                    sec["translation"] = fixed_zh
                    print(f"🛠️ [{k.upper()}] 全譯缺漏或未轉繁體中文，已自動補翻完成。")
            sec["zh_title"] = summarize_zh_subtitle(sec, zh_label)

    return data


# ==========================================
# 6. Edge-TTS 語音生成
# ==========================================
VOICE_MAP = {
    "en": "en-US-JennyNeural",
    "ja": "ja-JP-NanamiNeural",
    "vi": "vi-VN-HoaiMyNeural",
}


async def synthesize_all_audio(data: dict):
    for lang, voice in VOICE_MAP.items():
        lang_obj = data.get(lang, {})
        text = lang_obj.get("audio_text") or strip_ruby_tags(lang_obj.get("content", ""))
        if not text:
            continue
        out_path = os.path.join(AUDIO_DIR, f"{ARTICLE_ID}_{lang}.mp3")
        try:
            communicate = edge_tts.Communicate(text, voice, rate="-5%")
            await communicate.save(out_path)
            print(f"🔊 語音生成完成: {out_path}")
        except Exception as e:
            print(f"⚠️ 語音生成失敗 [{lang}]: {e}")


# ==========================================
# 7. HTML 頁面與互動模組渲染
# ==========================================
ENGAGEMENT_SNIPPET = """
<!-- Firestore 讀者互動與熱門統計模組 -->
<script type="module">
  import { initializeApp } from "https://www.gstatic.com/firebasejs/10.12.2/firebase-app.js";
  import { getFirestore, doc, getDoc, setDoc, increment } from "https://www.gstatic.com/firebasejs/10.12.2/firebase-firestore.js";

  const firebaseConfig = window.__FIREBASE_CONFIG__ || null;
  if (firebaseConfig) {
    const app = initializeApp(firebaseConfig);
    const db = getFirestore(app);
    const articleId = document.body.dataset.articleDate;
    if (articleId) {
      const ref = doc(db, "digest_stats", articleId);
      const viewKey = `viewed_${articleId}`;
      if (!localStorage.getItem(viewKey)) {
        localStorage.setItem(viewKey, "1");
        setDoc(ref, { views: increment(1), date: articleId }, { merge: true }).catch(() => {});
      }
      getDoc(ref).then((snap) => {
        if (snap.exists()) {
          const d = snap.data();
          const vEl = document.getElementById("stat-views");
          const lEl = document.getElementById("stat-likes");
          if (vEl) vEl.textContent = d.views || 0;
          if (lEl) lEl.textContent = d.likes || 0;
        }
      }).catch(() => {});

      const likeBtn = document.getElementById("btn-like");
      if (likeBtn) {
        const likeKey = `liked_${articleId}`;
        if (localStorage.getItem(likeKey)) likeBtn.classList.add("liked");
        likeBtn.addEventListener("click", async () => {
          if (localStorage.getItem(likeKey)) return;
          localStorage.setItem(likeKey, "1");
          likeBtn.classList.add("liked");
          const lEl = document.getElementById("stat-likes");
          if (lEl) lEl.textContent = (parseInt(lEl.textContent || "0", 10) + 1);
          await setDoc(ref, { likes: increment(1), date: articleId }, { merge: true }).catch(() => {});
        });
      }
    }
  }
</script>
"""


def format_paragraphs(text: str) -> str:
    parts = [p.strip() for p in text.split("\n") if p.strip()]
    return "".join(f"<p>{p}</p>" for p in parts)


def render_lang_section(lang_code: str, lang_label: str, section: dict, audio_rel_path: str) -> str:
    vocab_html = ""
    for v in section.get("vocab", []):
        vocab_html += (
            "<li>"
            '<div class="vocab-head">'
            f'<span class="vocab-word">{v.get("word", "")}</span>'
            f'<span class="vocab-pos">{v.get("pos", "")}</span>'
            f'<span class="vocab-meaning">{v.get("meaning", "")}</span>'
            "</div>"
            f'<div class="vocab-ex">{v.get("example", "")}</div>'
            f'<div class="vocab-ex-zh">{v.get("example_zh", "")}</div>'
            "</li>"
        )

    level_badge = (
        f"<span class='level-tag'>{section.get('level', '')}</span>"
        if section.get("level")
        else ""
    )
    source_badge = (
        f"<span class='source-tag'>素材：{section.get('source_note', '')}</span>"
        if section.get("source_note")
        else ""
    )

    return f"""
    <section class="lang-card" id="sec-{lang_code}">
      <div class="lang-header">
        <div class="lang-header-left">
          <span class="lang-badge">{lang_label}</span>
          {level_badge}
        </div>
        {source_badge}
      </div>
      <h2>{section.get('title', '')}</h2>
      <audio controls preload="none" src="{audio_rel_path}"></audio>
      <div class="article-body">
        {format_paragraphs(section.get('content', ''))}
      </div>
      <details class="translation-box" open>
        <summary>繁體中文全譯</summary>
        <div class="translation-text">
          {format_paragraphs(section.get('translation', ''))}
        </div>
      </details>
      <div class="vocab-box">
        <h3>重點詞彙</h3>
        <ul class="vocab-list">{vocab_html}</ul>
      </div>
    </section>
    """


def build_article_html(data: dict, is_archive: bool = False) -> str:
    audio_prefix = "../audio" if is_archive else "audio"
    home_link = "../index.html" if is_archive else "index.html"

    en_html = render_lang_section("en", "English 英文", data["en"], f"{audio_prefix}/{ARTICLE_ID}_en.mp3")
    ja_html = render_lang_section("ja", "日本語 日文", data["ja"], f"{audio_prefix}/{ARTICLE_ID}_ja.mp3")
    vi_html = render_lang_section("vi", "Tiếng Việt 越南文", data["vi"], f"{audio_prefix}/{ARTICLE_ID}_vi.mp3")

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Daily Trilingual Digest - {ARTICLE_ID}</title>
  <style>
    :root {{
      --bg: #f8f9fa; --card: #ffffff; --text: #1f2937; --muted: #6b7280;
      --accent: #2563eb; --border: #e5e7eb; --vocab-bg: #f3f4f6;
    }}
    @media (prefers-color-scheme: dark) {{
      :root {{
        --bg: #111827; --card: #1f2937; --text: #f3f4f6; --muted: #9ca3af;
        --accent: #60a5fa; --border: #374151; --vocab-bg: #273244;
      }}
    }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Noto Sans TC", sans-serif;
      background: var(--bg); color: var(--text); margin: 0; padding: 16px; line-height: 1.75;
    }}
    .container {{ max-width: 780px; margin: 0 auto; }}
    header {{ margin-bottom: 20px; border-bottom: 1px solid var(--border); padding-bottom: 12px; }}
    .top-nav {{ display: flex; justify-content: space-between; align-items: center; font-size: 0.92rem; }}
    .top-nav a {{ color: var(--accent); text-decoration: none; }}
    h1 {{ font-size: 1.5rem; margin: 8px 0 4px; }}
    .meta {{ color: var(--muted); font-size: 0.9rem; display: flex; flex-wrap: wrap; gap: 12px; align-items: center; }}
    .lang-card {{
      background: var(--card); border: 1px solid var(--border); border-radius: 12px;
      padding: 20px; margin-bottom: 20px; box-shadow: 0 1px 3px rgba(0,0,0,0.05);
    }}
    .lang-header {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }}
    .lang-header-left {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
    .lang-badge {{
      background: var(--accent); color: #fff; font-size: 0.8rem; font-weight: 600;
      padding: 2px 10px; border-radius: 999px;
    }}
    .level-tag {{
      font-size: 0.78rem; color: var(--muted); border: 1px solid var(--border);
      padding: 1px 8px; border-radius: 999px;
    }}
    .source-tag {{ font-size: 0.8rem; color: var(--muted); }}
    h2 {{ font-size: 1.25rem; margin: 12px 0; }}
    audio {{ width: 100%; margin: 8px 0 14px; height: 38px; }}
    .article-body p {{ margin: 0 0 12px; font-size: 1.05rem; }}
    ruby rt {{ font-size: 0.62em; color: var(--muted); }}
    .translation-box {{
      background: var(--vocab-bg); border-radius: 8px; padding: 10px 14px; margin: 14px 0;
    }}
    .translation-box summary {{ cursor: pointer; font-weight: 600; font-size: 0.95rem; }}
    .translation-text p {{ margin: 8px 0 0; color: var(--text); font-size: 0.96rem; }}
    .vocab-box h3 {{ font-size: 1rem; margin: 14px 0 8px; }}
    .vocab-list {{ list-style: none; padding: 0; margin: 0; display: grid; gap: 10px; }}
    .vocab-list li {{ background: var(--vocab-bg); padding: 10px 12px; border-radius: 8px; }}
    .vocab-head {{ display: flex; gap: 8px; align-items: baseline; flex-wrap: wrap; }}
    .vocab-word {{ font-weight: 700; color: var(--accent); }}
    .vocab-pos {{ font-size: 0.8rem; color: var(--muted); }}
    .vocab-meaning {{ font-weight: 600; }}
    .vocab-ex {{ font-size: 0.92rem; margin-top: 4px; }}
    .vocab-ex-zh {{ font-size: 0.86rem; color: var(--muted); }}
    .engage-bar {{
      display: flex; gap: 14px; align-items: center; justify-content: flex-end;
      padding: 12px 0 24px; font-size: 0.92rem; color: var(--muted);
    }}
    #btn-like {{
      border: 1px solid var(--border); background: var(--card); color: var(--text);
      padding: 6px 14px; border-radius: 999px; cursor: pointer; font-size: 0.92rem;
    }}
    #btn-like.liked {{ border-color: #ef4444; color: #ef4444; font-weight: 600; }}
  </style>
</head>
<body data-article-date="{ARTICLE_ID}">
  <div class="container">
    <header>
      <div class="top-nav">
        <a href="{home_link}">← 返回首頁與歷史總覽</a>
        <span>{ARTICLE_ID}</span>
      </div>
      <h1>Daily Trilingual Digest 每日三語精選</h1>
      <div class="meta">
        <span>今日切角：{data.get('angle', '')}</span>
        <span>• 閱讀 <strong id="stat-views">-</strong></span>
      </div>
    </header>

    {en_html}
    {ja_html}
    {vi_html}

    <div class="engage-bar">
      <button id="btn-like" type="button">❤️ 喜歡這篇 (<span id="stat-likes">0</span>)</button>
    </div>
  </div>
  {ENGAGEMENT_SNIPPET}
</body>
</html>
"""


def build_index_card_html(data: dict) -> str:
    en_sec = data.get("en", {})
    ja_sec = data.get("ja", {})
    vi_sec = data.get("vi", {})

    en_title = en_sec.get("title", "")
    ja_title = ja_sec.get("title", "")
    vi_title = vi_sec.get("title", "")

    en_zh = summarize_zh_subtitle(en_sec, "英文")
    ja_zh = summarize_zh_subtitle(ja_sec, "日文")
    vi_zh = summarize_zh_subtitle(vi_sec, "越南文")

    return (
        f'<a href="{ARTICLE_ID}.html" class="digest-item">'
        f'<div class="item-header"><span class="item-date">{TODAY_DISPLAY_DATE}</span><span class="item-arrow">閱讀全文 →</span></div>'
        f'<ul class="topic-list">'
        f'<li><span class="lang-badge bg-en">EN</span><div class="title-group"><span class="orig-title">{en_title}</span><span class="zh-title">{en_zh}</span></div></li>'
        f'<li><span class="lang-badge bg-ja">JA</span><div class="title-group"><span class="orig-title">{ja_title}</span><span class="zh-title">{ja_zh}</span></div></li>'
        f'<li><span class="lang-badge bg-vi">VI</span><div class="title-group"><span class="orig-title">{vi_title}</span><span class="zh-title">{vi_zh}</span></div></li>'
        f'</ul></a>'
    )


def inject_card_into_index(index_html_path: str, card_html: str) -> None:
    if not os.path.exists(index_html_path):
        print(f"⚠️ 找不到 {index_html_path}，略過首頁卡片插入。")
        return

    with open(index_html_path, "r", encoding="utf-8") as f:
        html = f.read()

    start_marker = "<!-- ====== 每天新增的日期卡片請貼在下方這一行之後 ====== -->"
    end_marker = "<!-- ====== 每天新增的日期卡片請貼在上方這一行之前 ====== -->"

    if start_marker not in html or end_marker not in html:
        print("⚠️ index.html 找不到新增卡片標記註解，略過插入。")
        return

    s_idx = html.index(start_marker) + len(start_marker)
    e_idx = html.index(end_marker)
    list_body = html[s_idx:e_idx]

    card_pattern = re.compile(
        rf'\s*<a\s+href="{re.escape(ARTICLE_ID)}\.html"\s+class="digest-item">.*?</a>\s*',
        flags=re.DOTALL,
    )
    list_body_cleaned = re.sub(card_pattern, "\n\n", list_body).strip()

    new_list_body = f"\n{card_html}\n\n{list_body_cleaned}\n\n      " if list_body_cleaned else f"\n{card_html}\n\n      "
    updated_html = html[:s_idx] + new_list_body + html[e_idx:]

    with open(index_html_path, "w", encoding="utf-8") as f:
        f.write(updated_html)
    print(f"✅ 已將 {ARTICLE_ID} 卡片更新至 {index_html_path}")


def update_manifest_and_pages(data: dict):
    data["article_id"] = ARTICLE_ID
    data["is_test"] = IS_TEST_VERSION

    # 1. 儲存歸檔 JSON 與 HTML
    archive_json_path = os.path.join(ARCHIVE_DIR, f"{ARTICLE_ID}.json")
    with open(archive_json_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    archive_html_path = os.path.join(ARCHIVE_DIR, f"{ARTICLE_ID}.html")
    with open(archive_html_path, "w", encoding="utf-8") as f:
        f.write(build_article_html(data, is_archive=True))

    # 2. 只有正式版（非試閱）才更新 manifest.json、latest.json、today.html、根目錄文章頁與 index.html
    if not IS_TEST_VERSION:
        root_article_html_path = os.path.join(OUTPUT_DIR, f"{ARTICLE_ID}.html")
        with open(root_article_html_path, "w", encoding="utf-8") as f:
            f.write(build_article_html(data, is_archive=False))

        manifest_path = os.path.join(OUTPUT_DIR, "manifest.json")
        manifest = []
        if os.path.exists(manifest_path):
            try:
                with open(manifest_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, list):
                        manifest = loaded
            except Exception as e:
                print(f"⚠️ 讀取 {manifest_path} 失敗：{e}")

        manifest = [item for item in manifest if item.get("date") != ARTICLE_ID]
        manifest.insert(0, {
            "date": ARTICLE_ID,
            "display_date": TODAY_DISPLAY_DATE,
            "angle": data.get("angle", ""),
            "en_title": data.get("en", {}).get("title", ""),
            "ja_title": data.get("ja", {}).get("title", ""),
            "vi_title": data.get("vi", {}).get("title", ""),
        })
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)

        latest_path = os.path.join(OUTPUT_DIR, "latest.json")
        with open(latest_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

        today_html_path = os.path.join(OUTPUT_DIR, "today.html")
        with open(today_html_path, "w", encoding="utf-8") as f:
            f.write(build_article_html(data, is_archive=False))

        card_html = build_index_card_html(data)
        inject_card_into_index(os.path.join(OUTPUT_DIR, "index.html"), card_html)


def main():
    archive_json_path = os.path.join(ARCHIVE_DIR, f"{ARTICLE_ID}.json")
    if os.path.exists(archive_json_path) and not IS_TEST_VERSION and not FORCE_REGENERATE:
        print(f"ℹ️ {ARTICLE_ID} 已存在於 {ARCHIVE_DIR}，略過重複生成（如需重產請設 FORCE_REGENERATE=true）。")
        return

    seeds = gather_rss_seeds()
    data = generate_trilingual_digest(seeds)
    asyncio.run(synthesize_all_audio(data))
    update_manifest_and_pages(data)
    print(f"🎉 {ARTICLE_ID} 三語文章與相關檔案產出完成！")


if __name__ == "__main__":
    main()
