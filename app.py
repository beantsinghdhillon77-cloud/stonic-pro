import os, uuid, sqlite3, hmac, hashlib, subprocess, requests
from functools import wraps
from flask import Flask, request, jsonify, session, send_from_directory, render_template_string, g
from werkzeug.security import generate_password_hash, check_password_hash

# ================= सेटिंग (environment variables) =================
HF_TOKEN = os.environ.get("HF_TOKEN", "")
VIDEO_PROVIDER = os.environ.get("HF_VIDEO_PROVIDER", "fal-ai")
VIDEO_MODEL = os.environ.get("HF_MODEL", "Wan-AI/Wan2.2-T2V-A14B")
TEXT_MODEL = os.environ.get("HF_TEXT_MODEL", "Qwen/Qwen2.5-72B-Instruct")
RZP_KEY = os.environ.get("RAZORPAY_KEY_ID", "")
RZP_SECRET = os.environ.get("RAZORPAY_KEY_SECRET", "")
PRICE_PAISE, PACK_CREDITS, FREE_CREDITS = 9900, 10, 3   # ₹99 = 10 credits
UNLIMITED = os.environ.get("UNLIMITED", "1") == "1"      # 1 = unlimited credits (0 करने पर credits लगेंगे)
# ===================================================================

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "videos"); os.makedirs(OUT, exist_ok=True)
DB = os.path.join(BASE, "stonic.db")
app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "badlo-is-key-ko")

AGENTS = {
    "idea": "तुम एक YouTube कार्टून चैनल के लिए आइडिया एजेंट हो। 5 नए, मज़ेदार वीडियो आइडिया हिंदी में दो।",
    "script": "तुम स्क्रिप्ट राइटर एजेंट हो। दिए गए विषय पर बच्चों के कार्टून की छोटी हिंदी स्क्रिप्ट (सीन और डायलॉग) लिखो।",
    "title": "तुम टाइटल एजेंट हो। इस वीडियो के लिए 8 आकर्षक हिंदी YouTube टाइटल और 10 hashtags दो।",
    "thumbnail": "तुम थंबनेल एजेंट हो। इस वीडियो के लिए 3 थंबनेल आइडिया और उनके अंग्रेज़ी image prompts दो।",
    "videoprompt": "तुम वीडियो-prompt एजेंट हो। इस आइडिया को AI वीडियो जनरेटर के लिए एक विस्तृत अंग्रेज़ी prompt में बदलो।",
}

def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB); g.db.row_factory = sqlite3.Row
    return g.db

@app.teardown_appcontext
def close_db(e):
    d = g.pop("db", None)
    if d: d.close()

def init_db():
    c = sqlite3.connect(DB)
    c.executescript("""
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, email TEXT UNIQUE, pw TEXT, credits INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS videos(id INTEGER PRIMARY KEY, user_id INTEGER, prompt TEXT, file TEXT, parent INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS payments(id INTEGER PRIMARY KEY, user_id INTEGER, order_id TEXT UNIQUE, payment_id TEXT, amount INTEGER, status TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS agent_logs(id INTEGER PRIMARY KEY, user_id INTEGER, agent TEXT, input TEXT, output TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
    """); c.commit(); c.close()

def me():
    uid = session.get("uid")
    return db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone() if uid else None

def need_login(f):
    @wraps(f)
    def w(*a, **k):
        if not me(): return jsonify(error="पहले Login करें"), 401
        return f(*a, **k)
    return w

# ---------- Auth ----------
@app.post("/api/signup")
def signup():
    d = request.get_json(silent=True) or {}
    email, pw = d.get("email", "").strip().lower(), d.get("password", "")
    if "@" not in email or len(pw) < 6:
        return jsonify(error="सही email और कम से कम 6 अक्षर का password दें"), 400
    try:
        cur = db().execute("INSERT INTO users(email,pw,credits) VALUES(?,?,?)", (email, generate_password_hash(pw), FREE_CREDITS))
        db().commit()
    except sqlite3.IntegrityError:
        return jsonify(error="यह email पहले से है"), 400
    session["uid"] = cur.lastrowid
    return jsonify(ok=True)

@app.post("/api/login")
def login():
    d = request.get_json(silent=True) or {}
    u = db().execute("SELECT * FROM users WHERE email=?", (d.get("email", "").strip().lower(),)).fetchone()
    if not u or not check_password_hash(u["pw"], d.get("password", "")):
        return jsonify(error="email या password गलत है"), 401
    session["uid"] = u["id"]
    return jsonify(ok=True)

@app.post("/api/logout")
def logout():
    session.clear(); return jsonify(ok=True)

@app.get("/api/me")
def api_me():
    u = me()
    return jsonify(user=None if not u else {"email": u["email"], "credits": "Unlimited ∞" if UNLIMITED else u["credits"]})

# ---------- वीडियो बनाना ----------
@app.post("/api/generate")
@need_login
def generate():
    u = me(); prompt = (request.get_json(silent=True) or {}).get("prompt", "").strip()
    if not prompt: return jsonify(error="Prompt खाली है"), 400
    if not UNLIMITED and u["credits"] < 1: return jsonify(error="Credits खत्म। Credits खरीदें।"), 402
    if not HF_TOKEN: return jsonify(error="HF_TOKEN सेट नहीं है"), 400
    try:
        from huggingface_hub import InferenceClient
        client = InferenceClient(provider=VIDEO_PROVIDER, api_key=HF_TOKEN, timeout=600)
        video = client.text_to_video(prompt, model=VIDEO_MODEL)
    except Exception as e:
        return jsonify(error=f"Video error: {str(e)[:300]}"), 502
    name = uuid.uuid4().hex + ".mp4"
    open(os.path.join(OUT, name), "wb").write(video)
    db().execute("INSERT INTO videos(user_id,prompt,file) VALUES(?,?,?)", (u["id"], prompt, name))
    if not UNLIMITED:
        db().execute("UPDATE users SET credits=credits-1 WHERE id=?", (u["id"],))
    db().commit()
    return jsonify(ok=True)

@app.get("/api/videos")
@need_login
def my_videos():
    rows = db().execute("SELECT id,prompt,file FROM videos WHERE user_id=? ORDER BY id DESC", (me()["id"],)).fetchall()
    return jsonify(videos=[dict(r) for r in rows])

@app.get("/videos/<name>")
@need_login
def serve(name):
    if not db().execute("SELECT 1 FROM videos WHERE file=? AND user_id=?", (name, me()["id"])).fetchone():
        return "not found", 404
    return send_from_directory(OUT, name, as_attachment=bool(request.args.get("dl")), download_name="stonic_video.mp4")

# ---------- Multiple AI Agents ----------
@app.post("/api/agent")
@need_login
def agent():
    d = request.get_json(silent=True) or {}
    a, text = d.get("agent"), d.get("text", "").strip()
    if a not in AGENTS or not text: return jsonify(error="एजेंट चुनें और विषय लिखें"), 400
    if not HF_TOKEN: return jsonify(error="HF_TOKEN सेट नहीं है"), 400
    try:
        r = requests.post("https://router.huggingface.co/v1/chat/completions",
                          headers={"Authorization": f"Bearer {HF_TOKEN}"}, timeout=120,
                          json={"model": TEXT_MODEL, "max_tokens": 900,
                                "messages": [{"role": "system", "content": AGENTS[a]}, {"role": "user", "content": text}]})
        out = r.json()["choices"][0]["message"]["content"]
    except Exception as e:
        return jsonify(error=f"एजेंट error: {e}"), 502
    db().execute("INSERT INTO agent_logs(user_id,agent,input,output) VALUES(?,?,?,?)", (me()["id"], a, text, out)); db().commit()
    return jsonify(output=out)

# ---------- Payment (Razorpay) ----------
@app.post("/api/pay/order")
@need_login
def pay_order():
    if not (RZP_KEY and RZP_SECRET): return jsonify(error="Razorpay keys सेट नहीं हैं"), 400
    r = requests.post("https://api.razorpay.com/v1/orders", auth=(RZP_KEY, RZP_SECRET), timeout=30,
                      json={"amount": PRICE_PAISE, "currency": "INR", "receipt": uuid.uuid4().hex[:20]})
    if r.status_code != 200: return jsonify(error="Order नहीं बन सका: " + r.text[:150]), 502
    oid = r.json()["id"]
    db().execute("INSERT INTO payments(user_id,order_id,amount,status) VALUES(?,?,?,'created')", (me()["id"], oid, PRICE_PAISE)); db().commit()
    return jsonify(key=RZP_KEY, order_id=oid, amount=PRICE_PAISE)

@app.post("/api/pay/verify")
@need_login
def pay_verify():
    d = request.get_json(silent=True) or {}
    oid, pid, sig = d.get("razorpay_order_id", ""), d.get("razorpay_payment_id", ""), d.get("razorpay_signature", "")
    exp = hmac.new(RZP_SECRET.encode(), f"{oid}|{pid}".encode(), hashlib.sha256).hexdigest()
    p = db().execute("SELECT * FROM payments WHERE order_id=? AND user_id=? AND status='created'", (oid, me()["id"])).fetchone()
    if not p or not hmac.compare_digest(exp, sig): return jsonify(error="Payment verify नहीं हुआ"), 400
    db().execute("UPDATE payments SET status='paid', payment_id=? WHERE id=?", (pid, p["id"]))
    db().execute("UPDATE users SET credits=credits+? WHERE id=?", (PACK_CREDITS, me()["id"])); db().commit()
    return jsonify(ok=True)

# ---------- Video Editor (ffmpeg) ----------
@app.post("/api/edit")
@need_login
def edit():
    d = request.get_json(silent=True) or {}
    v = db().execute("SELECT * FROM videos WHERE id=? AND user_id=?", (d.get("video_id"), me()["id"])).fetchone()
    if not v: return jsonify(error="वीडियो नहीं मिला"), 404
    src, name, op = os.path.join(OUT, v["file"]), uuid.uuid4().hex + ".mp4", d.get("op")
    try:
        if op == "trim": a = ["-ss", str(float(d["start"])), "-to", str(float(d["end"])), "-c:v", "libx264", "-c:a", "aac"]
        elif op == "speed":
            f = min(max(float(d["factor"]), 0.25), 4.0); a = ["-filter:v", f"setpts=PTS/{f}", "-an"]
        elif op == "gray": a = ["-vf", "hue=s=0", "-c:a", "copy"]
        elif op == "mute": a = ["-an", "-c:v", "copy"]
        elif op == "shorts": a = ["-vf", "crop=ih*9/16:ih,scale=720:1280", "-c:a", "copy"]
        else: return jsonify(error="अज्ञात edit"), 400
    except (KeyError, ValueError):
        return jsonify(error="सही संख्या डालें"), 400
    try:
        r = subprocess.run(["ffmpeg", "-y", "-i", src] + a + [os.path.join(OUT, name)], capture_output=True, timeout=300)
    except FileNotFoundError:
        return jsonify(error="ffmpeg install नहीं है (README देखें)"), 500
    if r.returncode != 0: return jsonify(error="Edit fail: " + r.stderr.decode(errors="ignore")[-200:]), 500
    db().execute("INSERT INTO videos(user_id,prompt,file,parent) VALUES(?,?,?,?)", (me()["id"], v["prompt"] + f" [{op}]", name, v["id"])); db().commit()
    return jsonify(ok=True)

# ---------- Dashboard ----------
@app.get("/api/stats")
@need_login
def stats():
    from datetime import datetime, timedelta, timezone
    uid, q = me()["id"], db().execute
    videos = q("SELECT COUNT(*) c FROM videos WHERE user_id=?", (uid,)).fetchone()["c"]
    edits = q("SELECT COUNT(*) c FROM videos WHERE user_id=? AND parent IS NOT NULL", (uid,)).fetchone()["c"]
    agents = q("SELECT COUNT(*) c FROM agent_logs WHERE user_id=?", (uid,)).fetchone()["c"]
    paid = q("SELECT COUNT(*) c, COALESCE(SUM(amount),0) s FROM payments WHERE user_id=? AND status='paid'", (uid,)).fetchone()
    per_day = {r["d"]: r["c"] for r in q(
        "SELECT date(created) d, COUNT(*) c FROM videos WHERE user_id=? AND created >= date('now','-6 days') GROUP BY d", (uid,))}
    today = datetime.now(timezone.utc).date()
    week = []
    for i in range(6, -1, -1):
        d = today - timedelta(days=i)
        week.append({"day": d.strftime("%d/%m"), "count": per_day.get(d.isoformat(), 0)})
    recent = q("SELECT 'video' k, prompt t, created c FROM videos WHERE user_id=? "
               "UNION ALL SELECT agent k, input t, created c FROM agent_logs WHERE user_id=? "
               "ORDER BY c DESC LIMIT 6", (uid, uid)).fetchall()
    return jsonify(videos=videos, edits=edits, agents=agents, payments=paid["c"], spent=paid["s"] / 100,
                   week=week, recent=[{"k": r["k"], "t": r["t"]} for r in recent])

# ---------- Frontend ----------
PAGE = """<!doctype html><html lang="hi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Stonic AI</title><script src="https://checkout.razorpay.com/v1/checkout.js"></script>
<style>
body{margin:0;font-family:system-ui,sans-serif;background:#0f1220;color:#eef}
nav{display:flex;gap:14px;align-items:center;padding:12px 20px;background:#171b30;flex-wrap:wrap}
nav b{flex:1} .w{max-width:780px;margin:0 auto;padding:24px 16px}
input,textarea,select{width:100%;box-sizing:border-box;margin:6px 0;padding:11px;border-radius:9px;border:0;font-size:1rem}
button{background:#5b7cff;color:#fff;border:0;padding:10px 16px;border-radius:9px;cursor:pointer;margin:3px}
button.g{background:#2a2f4d} .card{background:#171b30;border-radius:12px;padding:14px;margin:12px 0}
video{width:100%;border-radius:10px;background:#000} pre{white-space:pre-wrap;font-family:inherit}
#msg{color:#ffd479;min-height:22px} .hide{display:none}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin:12px 0}
.stat{background:#171b30;border-radius:12px;padding:14px;font-size:.9rem}
.stat b{font-size:1.8rem;display:block;color:#9fb4ff}
.chart{display:flex;align-items:flex-end;gap:8px;min-height:150px}
.col{flex:1;text-align:center;font-size:.75rem}
.bar{background:#5b7cff;border-radius:6px 6px 0 0;min-height:2px}
</style></head><body>
<nav><b>🎬 Stonic AI</b><span id="who"></span><button class="g hide" id="lo" onclick="logout()">Logout</button></nav>
<div class="w"><div id="msg"></div>

<div id="auth" class="card"><h2>Stonic में आपका स्वागत है</h2>
<p>AI से वीडियो बनाइए, एजेंट्स से स्क्रिप्ट लिखवाइए, एडिट कीजिए और शेयर कीजिए। नए यूज़र को 3 फ्री credits।</p>
<input id="em" type="email" placeholder="Email"><input id="pw" type="password" placeholder="Password (6+ अक्षर)">
<button onclick="auth('login')">Login</button><button class="g" onclick="auth('signup')">Signup</button></div>

<div id="app" class="hide">
<div><button onclick="tab('t0')">📊 डैशबोर्ड</button><button onclick="tab('t1')">वीडियो बनाओ</button><button onclick="tab('t2')">AI एजेंट्स</button>
<button onclick="tab('t3')">मेरे वीडियो / Editor</button><button onclick="tab('t4')">Credits</button></div>

<div id="t0" class="tab"><div class="grid" id="stats"></div>
<div class="card"><h3>पिछले 7 दिन में बने वीडियो</h3><div id="chart" class="chart"></div></div>
<div class="card"><h3>हाल की गतिविधि</h3><div id="recent"></div></div></div>

<div id="t1" class="card tab hide"><h3>Prompt से वीडियो</h3>
<textarea id="p" rows="4" placeholder="a cute cartoon elephant dancing in rain, 3D style"></textarea>
<button id="gen" onclick="gen()">वीडियो बनाओ</button></div>

<div id="t2" class="card tab hide"><h3>AI एजेंट्स (फ्री)</h3>
<select id="ag"><option value="idea">आइडिया एजेंट</option><option value="script">स्क्रिप्ट एजेंट</option>
<option value="title">टाइटल एजेंट</option><option value="thumbnail">थंबनेल एजेंट</option><option value="videoprompt">वीडियो-prompt एजेंट</option></select>
<textarea id="at" rows="3" placeholder="विषय लिखें"></textarea><button onclick="runAgent()">चलाओ</button><pre id="ao"></pre></div>

<div id="t3" class="tab hide"><div id="vl"></div></div>

<div id="t4" class="card tab hide"><h3>Credits खरीदें</h3><p>₹99 में 10 credits।</p><button onclick="buy()">₹99 का payment करें</button></div>
</div></div>

<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
async function api(path,body){
  const r=await fetch(path,{method:body?'POST':'GET',headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});
  const d=await r.json().catch(()=>({}));
  if(!r.ok) throw new Error(d.error||'गड़बड़ी हुई');
  return d;
}
function say(t){$('msg').textContent=t}
async function refresh(){
  const d=await api('/api/me');
  $('auth').classList.toggle('hide',!!d.user);$('app').classList.toggle('hide',!d.user);$('lo').classList.toggle('hide',!d.user);
  $('who').textContent=d.user?d.user.email+' | Credits: '+d.user.credits:'';
  if(d.user){loadVideos();loadDash();}
}
function tab(t){document.querySelectorAll('.tab').forEach(e=>e.classList.add('hide'));$(t).classList.remove('hide');if(t==='t3')loadVideos();if(t==='t0')loadDash()}
async function loadDash(){
  const d=await api('/api/stats');
  const s=[['🎬 कुल वीडियो',d.videos],['✂️ Edit किए',d.edits],['🤖 एजेंट रन',d.agents],['💳 Payments',d.payments],['₹ खर्च',d.spent]];
  $('stats').innerHTML=s.map(x=>'<div class="stat"><b>'+x[1]+'</b>'+x[0]+'</div>').join('');
  const mx=Math.max(1,...d.week.map(w=>w.count));
  $('chart').innerHTML=d.week.map(w=>'<div class="col"><div class="bar" style="height:'+(w.count/mx*100)+'px"></div>'+w.count+'<br>'+w.day+'</div>').join('');
  $('recent').innerHTML=d.recent.length?d.recent.map(r=>'<p>'+(r.k==='video'?'🎬 वीडियो':'🤖 '+esc(r.k))+' — '+esc(r.t).slice(0,70)+'</p>').join(''):'<p>अभी कोई गतिविधि नहीं।</p>';
}
async function auth(k){try{await api('/api/'+k,{email:$('em').value,password:$('pw').value});say('');refresh()}catch(e){say(e.message)}}
async function logout(){await api('/api/logout',{});refresh()}
async function gen(){
  const p=$('p').value.trim();if(!p){say('पहले prompt लिखें');return}
  $('gen').disabled=true;say('वीडियो बन रहा है... 1-3 मिनट लग सकते हैं');
  try{await api('/api/generate',{prompt:p});say('तैयार! "मेरे वीडियो" में देखें');await refresh();tab('t3')}catch(e){say('❌ '+e.message)}
  $('gen').disabled=false;
}
async function runAgent(){
  say('एजेंट सोच रहा है...');
  try{const d=await api('/api/agent',{agent:$('ag').value,text:$('at').value});$('ao').textContent=d.output;say('')}catch(e){say('❌ '+e.message)}
}
async function loadVideos(){
  const d=await api('/api/videos');
  $('vl').innerHTML=d.videos.length?d.videos.map(v=>
   '<div class="card"><video controls src="/videos/'+v.file+'"></video><p>'+esc(v.prompt)+'</p>'
   +'<button onclick="ed('+v.id+',\\'trim\\')">Trim</button><button onclick="ed('+v.id+',\\'speed\\')">Speed</button>'
   +'<button onclick="ed('+v.id+',\\'gray\\')">B&amp;W</button><button onclick="ed('+v.id+',\\'mute\\')">Mute</button>'
   +'<button onclick="ed('+v.id+',\\'shorts\\')">Shorts 9:16</button><br>'
   +'<a href="/videos/'+v.file+'?dl=1"><button>⬇ MP4 Download</button></a>'
   +'<button class="g" onclick="share(\\'wa\\',\\''+v.file+'\\')">WhatsApp</button>'
   +'<button class="g" onclick="share(\\'tg\\',\\''+v.file+'\\')">Telegram</button>'
   +'<button class="g" onclick="share(\\'fb\\',\\''+v.file+'\\')">Facebook</button>'
   +'<button class="g" onclick="window.open(\\'https://studio.youtube.com\\')">YouTube Studio</button></div>').join(''):'<div class="card">अभी कोई वीडियो नहीं।</div>';
}
async function ed(id,op){
  const b={video_id:id,op:op};
  if(op==='trim'){b.start=prompt('शुरू (सेकंड)','0');b.end=prompt('अंत (सेकंड)','3')}
  if(op==='speed'){b.factor=prompt('Speed (0.25 से 4)','1.5')}
  say('Edit हो रहा है...');
  try{await api('/api/edit',b);say('Edit पूरा, नया वीडियो जुड़ गया');loadVideos()}catch(e){say('❌ '+e.message)}
}
function share(k,f){
  const u=encodeURIComponent(location.origin+'/videos/'+f);
  const m={wa:'https://wa.me/?text='+u,tg:'https://t.me/share/url?url='+u,fb:'https://www.facebook.com/sharer/sharer.php?u='+u};
  window.open(m[k]);
}
async function buy(){
  try{
    const o=await api('/api/pay/order',{});
    new Razorpay({key:o.key,amount:o.amount,currency:'INR',order_id:o.order_id,name:'Stonic AI',
      handler:async r=>{try{await api('/api/pay/verify',r);say('Payment सफल! Credits जुड़ गए');refresh()}catch(e){say('❌ '+e.message)}}}).open();
  }catch(e){say('❌ '+e.message)}
}
refresh();
</script></body></html>"""

@app.route("/")
def home():
    return render_template_string(PAGE)

init_db()  # gunicorn पर भी टेबल बनें

if __name__ == "__main__":
    app.run(port=int(os.environ.get("PORT", 5000)), debug=os.environ.get("DEBUG", "0") == "1")
