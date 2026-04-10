#!/usr/bin/env python3
"""
fetch_summaries.py
抓取 YouTube 財經頻道最新影片字幕，透過 Groq 產生財經摘要，儲存為 summaries.json
執行方式：python fetch_summaries.py
"""

import os
import json
import re
import sys
from datetime import datetime, timedelta, timezone

import requests
from dotenv import load_dotenv
from groq import Groq
from youtube_transcript_api import (
    YouTubeTranscriptApi,
    NoTranscriptFound,
    TranscriptsDisabled,
)

# ── 載入設定 ──────────────────────────────────────────────────
load_dotenv()

YT_API_KEY     = os.getenv('YOUTUBE_API_KEY', '')
GROQ_API_KEY   = os.getenv('GROQ_API_KEY', '')
MAX_VIDEOS     = int(os.getenv('MAX_VIDEOS', '3'))
KEEP_DAYS      = int(os.getenv('KEEP_DAYS', '30'))
SUMMARIES_FILE = os.getenv('SUMMARIES_FILE', 'summaries.json')
LIVE_CHANNELS_FILE = 'live_channels.json'

# 財經摘要頻道清單（handle, 顯示名稱）
FINANCE_CHANNELS = [
    {'handle': os.getenv('CHANNEL_HANDLE', 'leon888'), 'name': 'Leon888 李永年'},
    {'handle': 'ustvbiz',        'name': '非凡商業台'},
    {'handle': 'ustvstockonline','name': '非凡股市現場'},
]

# 財經播放清單（playlist_id, 顯示名稱）
FINANCE_PLAYLISTS = [
    {'playlist_id': 'PLKFtWHNRC24QO4lx-I3Ajsscg5eiibJ8-', 'name': '風傳媒財經'},
]

# 頻道 key 對應表（供 channel_latest.json 使用）
CH_KEY_MAP = {
    'Leon888 李永年': 'leon',
    '非凡商業台':     'biz',
    '非凡股市現場':   'stock',
    '風傳媒財經':     'storm',
}

CHANNEL_LATEST_FILE = 'channel_latest.json'
NEWS_TICKER_FILE    = 'news_ticker.json'

# RSS 財經新聞來源（直接抓，不經外部 API）
RSS_FEEDS = [
    ('Yahoo 股市',  'https://tw.stock.yahoo.com/rss'),
    ('經濟日報',    'https://money.udn.com/rssfeed/news/1001?ch=money'),
    ('聯合新聞網',  'https://udn.com/rssfeed/news/2/6645?ch=news'),
]

# 三立 / TVBS 直播頻道 ID 與備用 Video ID
SET_CHANNEL_ID       = os.getenv('SET_CHANNEL_ID',       'UC2TuODJhC03pLgd6MpWP0iw')  # @setnews 三立LIVE新聞
TVBS_CHANNEL_ID      = os.getenv('TVBS_CHANNEL_ID',      'UCIicAlXlv874Rp9LVfGOJfA')
TVBS_LIVE_FALLBACK   = os.getenv('TVBS_LIVE_FALLBACK',   'm_dhMSvUCIc')

YT_BASE = 'https://www.googleapis.com/youtube/v3'


def check_env():
    missing = []
    if not YT_API_KEY:   missing.append('YOUTUBE_API_KEY')
    if not GROQ_API_KEY: missing.append('GROQ_API_KEY')
    if missing:
        print(f'[錯誤] .env 缺少以下設定：{", ".join(missing)}')
        sys.exit(1)


# ── YouTube 相關 ──────────────────────────────────────────────
def get_channel_id(handle: str) -> str | None:
    """透過頻道 handle 取得 Channel ID"""
    handle = handle.lstrip('@')

    r = requests.get(f'{YT_BASE}/channels', params={
        'part': 'id',
        'forHandle': handle,
        'key': YT_API_KEY,
    }, timeout=10)
    data = r.json()

    if data.get('items'):
        return data['items'][0]['id']

    # fallback：舊版 forUsername
    print(f'  forHandle 找不到，嘗試 forUsername...')
    r2 = requests.get(f'{YT_BASE}/channels', params={
        'part': 'id',
        'forUsername': handle,
        'key': YT_API_KEY,
    }, timeout=10)
    data2 = r2.json()
    if data2.get('items'):
        return data2['items'][0]['id']

    return None


def get_latest_videos(channel_id: str, max_results: int = 3) -> list[dict]:
    """取得頻道最新影片列表"""
    r = requests.get(f'{YT_BASE}/search', params={
        'part': 'id,snippet',
        'channelId': channel_id,
        'maxResults': max_results,
        'order': 'date',
        'type': 'video',
        'key': YT_API_KEY,
    }, timeout=10)
    data = r.json()

    if 'error' in data:
        print(f'  [YT API 錯誤] {data["error"]["message"]}')
        return []

    videos = []
    for item in data.get('items', []):
        videos.append({
            'video_id':     item['id']['videoId'],
            'title':        item['snippet']['title'],
            'published_at': item['snippet']['publishedAt'],
        })
    return videos


def get_live_video_id(channel_id: str, prefer_keyword: str = '') -> str | None:
    """抓取頻道目前進行中的直播 Video ID。
    prefer_keyword：優先選標題含該字串的直播（應對同頻道多路直播）。
    """
    r = requests.get(f'{YT_BASE}/search', params={
        'part': 'id,snippet',
        'channelId': channel_id,
        'type': 'video',
        'eventType': 'live',
        'key': YT_API_KEY,
    }, timeout=10)
    data = r.json()
    if 'error' in data:
        print(f'  [YT API 錯誤] {data["error"]["message"]}')
        return None
    items = data.get('items', [])
    if not items:
        return None
    # 多路直播時，優先選標題符合關鍵字的
    if prefer_keyword:
        kw = prefer_keyword.lower()
        for item in items:
            if kw in item['snippet']['title'].lower():
                return item['id']['videoId']
    return items[0]['id']['videoId']


def get_playlist_videos(playlist_id: str, max_results: int = 3) -> list[dict]:
    """取得播放清單最新影片列表"""
    r = requests.get(f'{YT_BASE}/playlistItems', params={
        'part': 'snippet',
        'playlistId': playlist_id,
        'maxResults': max_results,
        'key': YT_API_KEY,
    }, timeout=10)
    data = r.json()
    if 'error' in data:
        print(f'  [YT API 錯誤] {data["error"]["message"]}')
        return []
    videos = []
    for item in data.get('items', []):
        sn = item['snippet']
        vid = sn['resourceId']['videoId']
        if not vid or sn['title'] == 'Private video':
            continue
        videos.append({
            'video_id':     vid,
            'title':        sn['title'],
            'published_at': sn['publishedAt'],
        })
    return videos


def update_live_channels():
    """更新三立 / TVBS 直播 Video ID，寫入 live_channels.json"""
    print('\n[直播] 查詢三立 / TVBS 當前直播 ID...')
    result = {}
    # prefer_kw：同頻道多路直播時優先選標題含該字的（三立同時有新聞/法庭/特別節目直播）
    for name, ch_id, key, fallback, prefer_kw in [
        ('三立新聞', SET_CHANNEL_ID,  'set',  None,               '24hrs'),
        ('TVBS 新聞', TVBS_CHANNEL_ID, 'tvbs', TVBS_LIVE_FALLBACK, ''),
    ]:
        vid = get_live_video_id(ch_id, prefer_kw)
        if vid:
            print(f'  {name}: {vid}')
        elif fallback:
            vid = fallback
            print(f'  {name}: API 無直播，使用備用 {vid}')
        else:
            print(f'  {name}: 目前無直播')
        result[key] = {'video_id': vid, 'channel_id': ch_id, 'name': name}

    with open(LIVE_CHANNELS_FILE, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f'  → 已寫入 {LIVE_CHANNELS_FILE}')


def _items_to_text(items) -> str:
    """相容新舊版 youtube-transcript-api（dict 或物件兩種格式）"""
    return ' '.join(i['text'] if isinstance(i, dict) else i.text for i in items)


def get_transcript(video_id: str) -> str | None:
    """抓取影片字幕：優先中文，其次英文，最後任何可用字幕（相容 0.6.0+ 實例 API）"""
    api = YouTubeTranscriptApi()
    LANG_PRIORITY = [
        ['zh-TW', 'zh-Hant'],
        ['zh', 'zh-Hans'],
        ['en'],
    ]

    # 帶語言優先順序抓取
    for langs in LANG_PRIORITY:
        try:
            items = api.fetch(video_id, languages=langs)
            return _items_to_text(items)[:5000]
        except Exception:
            continue

    # 列出所有可用字幕，逐一嘗試
    try:
        tlist = api.list(video_id)
        for t in tlist:
            try:
                items = t.fetch()
                return _items_to_text(items)[:5000]
            except Exception:
                continue
    except (NoTranscriptFound, TranscriptsDisabled):
        pass
    except Exception as e:
        print(f'    [字幕錯誤] {e}')

    return None


# ── Groq 摘要 ─────────────────────────────────────────────────
def summarize(title: str, transcript: str) -> str:
    client = Groq(api_key=GROQ_API_KEY)

    prompt = f"""你是一位財經分析師助理。以下是 YouTube 影片「{title}」的字幕內容。
請用繁體中文輸出財經重點摘要，嚴格按照以下格式：

【核心主題】
一到兩句說明本影片主要討論什麼。

【關鍵重點】
• 重點一（30字以內）
• 重點二
• 重點三
（最多五點，每點聚焦一個事實或觀點）

【投資啟示】
一到兩句對投資人的實用觀點或風險注意事項。

字幕內容：
{transcript}

請直接輸出摘要，不要有前言或結語。"""

    resp = client.chat.completions.create(
        model='llama-3.3-70b-versatile',
        messages=[{'role': 'user', 'content': prompt}],
        max_tokens=600,
        temperature=0.3,
    )
    return resp.choices[0].message.content.strip()


# ── 儲存 ─────────────────────────────────────────────────────
def load_summaries() -> list[dict]:
    try:
        with open(SUMMARIES_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return []


def save_summaries(summaries: list[dict]):
    cutoff = datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)

    kept = []
    for s in summaries:
        try:
            pub_str = s.get('published_at', '') or s.get('date', '')
            pub = datetime.fromisoformat(pub_str.replace('Z', '+00:00'))
            if pub > cutoff:
                kept.append(s)
        except Exception:
            kept.append(s)  # 日期解析失敗就保留

    kept.sort(
        key=lambda x: x.get('published_at', x.get('date', '')),
        reverse=True,
    )

    with open(SUMMARIES_FILE, 'w', encoding='utf-8') as f:
        json.dump(kept, f, ensure_ascii=False, indent=2)

    print(f'[儲存] {SUMMARIES_FILE}  共 {len(kept)} 筆')


def fetch_rss_ticker():
    """直接抓 RSS XML，解析標題，存入 news_ticker.json（供跑馬燈使用）"""
    print('\n[RSS 跑馬燈] 抓取財經新聞標題...')
    titles = []
    headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}
    for name, url in RSS_FEEDS:
        try:
            r = requests.get(url, timeout=8, headers=headers)
            # 解析 CDATA 與一般 title 標籤（跳過頻道名稱，只取 item title）
            raw_titles = re.findall(
                r'<item>.*?<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>',
                r.text, re.DOTALL
            )
            count = 0
            for t in raw_titles[:8]:
                t = t.strip()
                if t and len(t) > 4:
                    titles.append({'source': name, 'title': t})
                    count += 1
            print(f'  {name}: {count} 則')
        except Exception as e:
            print(f'  {name}: 失敗 ({e})')

    with open(NEWS_TICKER_FILE, 'w', encoding='utf-8') as f:
        json.dump(titles, f, ensure_ascii=False, indent=2)
    print(f'  → 已寫入 {NEWS_TICKER_FILE}  共 {len(titles)} 則')


# ── 主程式 ────────────────────────────────────────────────────
def process_channel(ch: dict, existing_ids: set) -> tuple[list[dict], dict | None]:
    """處理單一財經頻道，回傳 (新摘要列表, 最新影片資訊)"""
    handle = ch['handle']
    name   = ch['name']
    print(f'\n  ── {name} (@{handle}) ──')

    channel_id = get_channel_id(handle)
    if not channel_id:
        print(f'  [跳過] 找不到頻道 @{handle}')
        return [], None
    print(f'  Channel ID: {channel_id}')

    videos = get_latest_videos(channel_id, MAX_VIDEOS)
    if not videos:
        print('  沒有找到任何影片。')
        return [], None

    latest_vid = {'video_id': videos[0]['video_id'], 'title': videos[0]['title']}

    new_items = []
    for v in videos:
        vid = v['video_id']
        print(f'  {v["published_at"][:10]}  {v["title"][:46]}')

        if vid in existing_ids:
            print('    → 已有摘要，跳過')
            continue

        print('    抓取字幕...')
        transcript = get_transcript(vid)
        if not transcript:
            print('    無可用字幕，跳過。')
            continue

        print(f'    字幕 {len(transcript)} 字，送 Groq 生成摘要...')
        summary = summarize(v['title'], transcript)

        new_items.append({
            'date':         datetime.now().strftime('%Y-%m-%d'),
            'video_id':     vid,
            'title':        v['title'],
            'channel':      name,
            'summary':      summary,
            'url':          f'https://www.youtube.com/watch?v={vid}',
            'published_at': v['published_at'],
        })
        existing_ids.add(vid)
        print('    ✓ 完成')

    return new_items, latest_vid


def process_playlist(pl: dict, existing_ids: set) -> tuple[list[dict], dict | None]:
    """處理播放清單，回傳 (新摘要列表, 最新影片資訊)"""
    playlist_id = pl['playlist_id']
    name        = pl['name']
    print(f'\n  ── {name} (playlist) ──')

    videos = get_playlist_videos(playlist_id, MAX_VIDEOS)
    if not videos:
        print('  沒有找到任何影片。')
        return [], None

    latest_vid = {'video_id': videos[0]['video_id'], 'title': videos[0]['title']}

    new_items = []
    for v in videos:
        vid = v['video_id']
        print(f'  {v["published_at"][:10]}  {v["title"][:46]}')

        if vid in existing_ids:
            print('    → 已有摘要，跳過')
            continue

        print('    抓取字幕...')
        transcript = get_transcript(vid)
        if not transcript:
            print('    無可用字幕，跳過。')
            continue

        print(f'    字幕 {len(transcript)} 字，送 Groq 生成摘要...')
        summary = summarize(v['title'], transcript)

        new_items.append({
            'date':         datetime.now().strftime('%Y-%m-%d'),
            'video_id':     vid,
            'title':        v['title'],
            'channel':      name,
            'summary':      summary,
            'url':          f'https://www.youtube.com/watch?v={vid}',
            'published_at': v['published_at'],
        })
        existing_ids.add(vid)
        print('    ✓ 完成')

    return new_items, latest_vid


def main():
    channels_str = ', '.join(f'@{c["handle"]}' for c in FINANCE_CHANNELS)
    print('=' * 52)
    print('  財經摘要抓取器')
    print(f'  頻道：{channels_str}')
    print(f'  最新 {MAX_VIDEOS} 支 / 頻道  |  保留 {KEEP_DAYS} 天')
    print('=' * 52)

    check_env()
    update_live_channels()

    existing     = load_summaries()
    existing_ids = {s['video_id'] for s in existing}

    fetch_rss_ticker()

    print(f'\n[處理財經頻道]')
    all_new      = []
    ch_latest    = {}

    for ch in FINANCE_CHANNELS:
        new, latest = process_channel(ch, existing_ids)
        all_new.extend(new)
        if latest:
            key = CH_KEY_MAP.get(ch['name'], ch['name'])
            ch_latest[key] = latest

    for pl in FINANCE_PLAYLISTS:
        new, latest = process_playlist(pl, existing_ids)
        all_new.extend(new)
        if latest:
            key = CH_KEY_MAP.get(pl['name'], pl['name'])
            ch_latest[key] = latest

    # 寫入各頻道最新影片（供 HTML 直接顯示，不依賴摘要）
    with open(CHANNEL_LATEST_FILE, 'w', encoding='utf-8') as f:
        json.dump(ch_latest, f, ensure_ascii=False, indent=2)
    print(f'\n[頻道最新] 已寫入 {CHANNEL_LATEST_FILE}  共 {len(ch_latest)} 個頻道')

    print(f'\n[儲存]')
    save_summaries(all_new + existing)

    print(f'\n✓ 新增 {len(all_new)} 筆摘要。' if all_new else '\n✓ 沒有新影片需要處理。')


if __name__ == '__main__':
    main()
