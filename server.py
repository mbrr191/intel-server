import os
import json
import time
import hashlib
import threading
import feedparser
import anthropic
from datetime import datetime, timezone
from flask import Flask, jsonify
from flask_cors import CORS

app = Flask(__name__)
CORS(app)

client = anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY", ""))

# ══ RSS SOURCES ══
RSS_SOURCES = [
    {"name": "الجزيرة",       "url": "https://www.aljazeera.net/xml/rss/all.xml",              "lang": "ar", "region": "gulf"},
    {"name": "العربية",        "url": "https://www.alarabiya.net/tools/rss",                    "lang": "ar", "region": "gulf"},
    {"name": "سكاي نيوز عربية","url": "https://www.skynewsarabia.com/rss.xml",                 "lang": "ar", "region": "gulf"},
    {"name": "BBC عربي",       "url": "https://feeds.bbci.co.uk/arabic/rss.xml",               "lang": "ar", "region": "mideast"},
    {"name": "France24 عربي",  "url": "https://www.france24.com/ar/rss",                       "lang": "ar", "region": "mideast"},
    {"name": "RT عربي",        "url": "https://arabic.rt.com/rss/",                            "lang": "ar", "region": "global"},
    {"name": "Reuters",        "url": "https://feeds.reuters.com/reuters/topNews",              "lang": "en", "region": "global"},
    {"name": "Reuters MidEast","url": "https://feeds.reuters.com/reuters/MideastNews",         "lang": "en", "region": "mideast"},
    {"name": "Al Jazeera EN",  "url": "https://www.aljazeera.com/xml/rss/all.xml",             "lang": "en", "region": "mideast"},
    {"name": "BBC World",      "url": "https://feeds.bbci.co.uk/news/world/rss.xml",           "lang": "en", "region": "global"},
    {"name": "AP News",        "url": "https://feeds.apnews.com/rss/topnews",                  "lang": "en", "region": "global"},
    {"name": "Bloomberg ME",   "url": "https://feeds.bloomberg.com/markets/news.rss",          "lang": "en", "region": "economy"},
]

# ══ KEYWORDS ══
CRITICAL_KEYWORDS = ["هجوم","اغتيال","انفجار","حرب","غارة","missile","attack","killed","explosion","strike","war","invasion"]
HIGH_KEYWORDS     = ["توتر","أزمة","تحذير","عقوبات","مفاوضات","nuclear","sanctions","tension","crisis","threat","warning"]
ECONOMY_KEYWORDS  = ["نفط","أوبك","اقتصاد","دولار","تضخم","oil","opec","gdp","inflation","economy","market"]
SECURITY_KEYWORDS = ["أمن","سيبراني","استخبارات","عسكري","security","military","cyber","intelligence","defense"]

# ══ CACHE ══
news_cache = []
last_fetch  = 0
FETCH_INTERVAL = 1800

def classify_priority(title, summary=""):
    text = (title + " " + summary).lower()
    for kw in CRITICAL_KEYWORDS:
        if kw.lower() in text: return "critical"
    for kw in HIGH_KEYWORDS:
        if kw.lower() in text: return "high"
    for kw in ECONOMY_KEYWORDS + SECURITY_KEYWORDS:
        if kw.lower() in text: return "medium"
    return "low"

def classify_topic(title, summary=""):
    text = (title + " " + summary).lower()
    if any(k in text for k in ["نفط","oil","اقتصاد","economy","market","gdp","opec","أوبك","بورصة"]):
        return "اقتصاد"
    if any(k in text for k in ["سيبراني","cyber","hack","malware","security"]):
        return "أمن سيبراني"
    if any(k in text for k in ["عسكري","military","حرب","war","جيش","غارة","strike","missile"]):
        return "أمن"
    if any(k in text for k in ["سياسة","politics","election","وزير","رئيس","president","انتخاب","حكومة"]):
        return "سياسة"
    return "عام"

def fake_news_score(title, summary=""):
    text = (title + " " + summary).lower()
    score = 5
    vague = ["مصادر خاصة","يُقال","أشارت مصادر","sources say","reportedly","unconfirmed","rumored"]
    extreme = ["انهيار كامل","نهاية","حرب عالمية","نووي الآن","imminent","breaking: world war"]
    for v in vague:
        if v in text: score += 15
    for e in extreme:
        if e in text: score += 10
    return min(score, 95)

def analyze_with_ai(title, summary, source):
    if not client.api_key:
        return "محرك AI غير مُفعَّل. أضف ANTHROPIC_API_KEY في متغيرات البيئة."
    try:
        msg = client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=300,
            messages=[{
                "role": "user",
                "content": f"""حلل هذا الخبر الاستخباراتي في جملتين أو ثلاث:
العنوان: {title}
الملخص: {summary}
المصدر: {source}

أعطني: الأهمية الاستراتيجية، السيناريو الأرجح، ونسبة تقديرية للتطور خلال 24 ساعة.
الرد بالعربية فقط، موجز ومباشر."""
            }]
        )
        return msg.content[0].text
    except Exception as e:
        return f"تعذّر التحليل: {str(e)[:80]}"

def time_ago(published):
    try:
        if hasattr(published, 'tm_year'):
            dt = datetime(*published[:6], tzinfo=timezone.utc)
        else:
            return "منذ قليل"
        diff = datetime.now(timezone.utc) - dt
        mins = int(diff.total_seconds() / 60)
        if mins < 1:   return "الآن"
        if mins < 60:  return f"منذ {mins} دقيقة"
        hours = mins // 60
        if hours < 24: return f"منذ {hours} ساعة"
        return f"منذ {hours//24} يوم"
    except:
        return "منذ قليل"

def fetch_news():
    global news_cache, last_fetch
    print(f"[{datetime.now().strftime('%H:%M:%S')}] جاري جلب الأخبار...")
    items = []
    seen  = set()

    for src in RSS_SOURCES:
        try:
            feed = feedparser.parse(src["url"])
            for entry in feed.entries[:8]:
                title   = getattr(entry, 'title',   '').strip()
                summary = getattr(entry, 'summary', '').strip()[:400]
                link    = getattr(entry, 'link',    '')

                if not title or len(title) < 10:
                    continue

                uid = hashlib.md5(title.encode()).hexdigest()[:12]
                if uid in seen:
                    continue
                seen.add(uid)

                priority = classify_priority(title, summary)
                topic    = classify_topic(title, summary)
                fake     = fake_news_score(title, summary)
                ago      = time_ago(getattr(entry, 'published_parsed', None))

                analysis = ""
                if priority in ("critical", "high") and client.api_key:
                    analysis = analyze_with_ai(title, summary, src["name"])
                    time.sleep(0.5)

                items.append({
                    "id":       uid,
                    "priority": priority,
                    "title":    title,
                    "summary":  summary[:300] if summary else title,
                    "source":   src["name"],
                    "lang":     src["lang"],
                    "region":   src["region"],
                    "topic":    topic,
                    "link":     link,
                    "time":     ago,
                    "fake":     fake,
                    "analysis": analysis,
                    "sentiment": 30 if priority=="critical" else 50 if priority=="high" else 65,
                    "sentLabel": "سلبي" if priority in ("critical","high") else "محايد",
                    "sentColor": "var(--red)" if priority=="critical" else "var(--amber)" if priority=="high" else "var(--cyan)",
                    "reliability": 5 if src["lang"]=="en" else 4,
                    "arab": "",
                    "west":  "",
                })
        except Exception as e:
            print(f"  خطأ في {src['name']}: {e}")

    order = {"critical":0,"high":1,"medium":2,"low":3}
    items.sort(key=lambda x: order.get(x["priority"], 4))

    news_cache = items[:60]
    last_fetch = time.time()
    print(f"  ✅ تم جلب {len(news_cache)} خبر")

def auto_refresh():
    while True:
        fetch_news()
        time.sleep(FETCH_INTERVAL)

@app.route("/")
def index():
    return jsonify({"status": "INTEL OS Server v3 — يعمل", "news_count": len(news_cache)})

@app.route("/api/news")
def get_news():
    global last_fetch
    if not news_cache or (time.time() - last_fetch) > FETCH_INTERVAL:
        fetch_news()
    return jsonify({"news": news_cache, "count": len(news_cache), "last_updated": int(last_fetch)})

@app.route("/api/news/<priority>")
def get_by_priority(priority):
    filtered = [n for n in news_cache if n["priority"] == priority]
    return jsonify({"news": filtered, "count": len(filtered)})

@app.route("/api/stats")
def get_stats():
    if not news_cache:
        return jsonify({"critical":0,"high":0,"medium":0,"low":0,"total":0})
    return jsonify({
        "critical": sum(1 for n in news_cache if n["priority"]=="critical"),
        "high":     sum(1 for n in news_cache if n["priority"]=="high"),
        "medium":   sum(1 for n in news_cache if n["priority"]=="medium"),
        "low":      sum(1 for n in news_cache if n["priority"]=="low"),
        "total":    len(news_cache),
        "last_updated": int(last_fetch),
    })

@app.route("/api/analyze/<news_id>")
def analyze_item(news_id):
    item = next((n for n in news_cache if n["id"] == news_id), None)
    if not item:
        return jsonify({"error": "خبر غير موجود"}), 404
    analysis = analyze_with_ai(item["title"], item["summary"], item["source"])
    item["analysis"] = analysis
    return jsonify({"analysis": analysis})

@app.route("/health")
def health():
    return jsonify({"status": "ok", "uptime": int(time.time() - start_time)})

start_time = time.time()

if __name__ == "__main__":
    t = threading.Thread(target=auto_refresh, daemon=True)
    t.start()
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)
