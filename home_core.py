# -*- coding: utf-8 -*-
"""
군산남성교회 - 유튜브 새 영상을 교회사랑넷 홈페이지 게시판에 올리는 프로그램
홈페이지올리기.bat 을 더블클릭해서 실행합니다.
"""
import configparser, csv, datetime as dt, json, os, re, sys, tempfile, time
from pathlib import Path

import base64
import requests

HERE = Path(__file__).resolve().parent
CFG_PATH = HERE / "설정.ini"
LOG_PATH = HERE / "홈페이지등록기록.csv"
KST = dt.timezone(dt.timedelta(hours=9))
ADMIN = "https://admin.namsungch.com"

BOOKS = ("창세기 출애굽기 레위기 민수기 신명기 여호수아 사사기 룻기 사무엘상 사무엘하 열왕기상 열왕기하 역대상 역대하 "
         "에스라 느헤미야 에스더 욥기 시편 잠언 전도서 아가 이사야 예레미야 예레미야애가 에스겔 다니엘 호세아 요엘 아모스 "
         "오바댜 요나 미가 나훔 하박국 스바냐 학개 스가랴 말라기 마태복음 마가복음 누가복음 요한복음 사도행전 로마서 "
         "고린도전서 고린도후서 갈라디아서 에베소서 빌립보서 골로새서 데살로니가전서 데살로니가후서 디모데전서 디모데후서 "
         "디도서 빌레몬서 히브리서 야고보서 베드로전서 베드로후서 요한일서 요한이서 요한삼서 유다서 요한계시록").split()
ABBR = dict(zip(("창 출 레 민 신 수 삿 룻 삼상 삼하 왕상 왕하 대상 대하 스 느 에 욥 시 잠 전 아 사 렘 애 겔 단 호 욜 암 "
                 "옵 욘 미 나 합 습 학 슥 말 마 막 눅 요 행 롬 고전 고후 갈 엡 빌 골 살전 살후 딤전 딤후 딛 몬 히 약 "
                 "벧전 벧후 요일 요이 요삼 유 계").split(), BOOKS))
ABBR.update({"시편": "시편", "계시록": "요한계시록", "애가": "예레미야애가"})
_names = sorted(list(BOOKS) + list(ABBR), key=len, reverse=True)
REF_RE = re.compile(r"(%s)\s*(\d+)\s*[:장]\s*(\d+)\s*(?:절)?\s*(?:[-~∼–]\s*(\d+))?" % "|".join(map(re.escape, _names)))


def say(msg=""):
    print(msg, flush=True)


def load_cfg():
    cfg = configparser.ConfigParser()
    cfg.read(CFG_PATH, encoding="utf-8-sig")
    return cfg


# ---------------------------------------------------------------- 유튜브
def yt(cfg, path, **params):
    params["key"] = cfg["유튜브"]["API키"].strip()
    r = requests.get("https://www.googleapis.com/youtube/v3/" + path, params=params, timeout=20,
                     headers={"Referer": cfg["유튜브"].get("리퍼러", ADMIN + "/")})
    if r.status_code != 200:
        raise SystemExit(f"유튜브 API 오류 ({r.status_code}): {r.text[:300]}")
    return r.json()


def recent_videos(cfg, days):
    ch = cfg["유튜브"]["채널핸들"].strip().lstrip("@")
    info = yt(cfg, "channels", part="contentDetails", forHandle=ch)
    if not info.get("items"):
        raise SystemExit(f"채널 @{ch} 을 찾지 못했습니다. 설정.ini 의 채널핸들을 확인해 주세요.")
    uploads = info["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    since = dt.datetime.now(KST) - dt.timedelta(days=days)
    ids, token = [], None
    while True:
        res = yt(cfg, "playlistItems", part="contentDetails", playlistId=uploads, maxResults=50,
                 **({"pageToken": token} if token else {}))
        stop = False
        for it in res.get("items", []):
            pub = it["contentDetails"].get("videoPublishedAt")
            if not pub:
                continue
            if dt.datetime.fromisoformat(pub.replace("Z", "+00:00")) < since:
                stop = True
                continue
            ids.append(it["contentDetails"]["videoId"])
        token = res.get("nextPageToken")
        if stop or not token:
            break
    vids = []
    for i in range(0, len(ids), 50):
        res = yt(cfg, "videos", part="snippet,contentDetails,status", id=",".join(ids[i:i + 50]))
        for v in res.get("items", []):
            if v["status"].get("privacyStatus") != "public":
                continue
            vids.append(v)
    vids.sort(key=lambda v: v["snippet"]["publishedAt"])
    return vids


def iso_seconds(d):
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", d or "")
    return sum(int(x or 0) * k for x, k in zip(m.groups(), (3600, 60, 1))) if m else 0


# ---------------------------------------------------------------- 분류
def parse_refs(text):
    refs = []
    for m in REF_RE.finditer(text or ""):
        book = ABBR.get(m.group(1), m.group(1))
        s = int(m.group(3)); e = int(m.group(4) or s)
        r = [book, int(m.group(2)), s, max(e, s)]
        if r not in refs:
            refs.append(r)
    return refs


def ref_str(refs):
    out, prev = [], None
    for b, c, s, e in refs:
        v = f"{c}:{s}" + (f"-{e}" if e != s else "")
        out.append(v if b == prev else f"{b} {v}")
        prev = b
    return ", ".join(out)


def field(desc, names):
    for n in names:
        m = re.search(rf"{n}\s*[:：]\s*(.+)", desc or "")
        if m:
            return m.group(1).strip()
    return ""


# "설교자:" 없이 "이학진 목사" 처럼 이름과 직분만 줄 끝에 적힌 경우
NAME_RE = re.compile(r"(?:^|/)[ \t]*([가-힣]{2,4})[ \t]*(담임목사|부목사|목사|전도사|강도사|선교사)[ \t]*$", re.M)


def preacher_name(desc):
    m = NAME_RE.search((desc or "").replace("\r", ""))
    return f"{m.group(1)} {m.group(2)}" if m else ""


DATE_RE = re.compile(r"(20\d\d|(?<!\d)\d\d)\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})(?!\d)\s*[.일]?")
HASH_RE = re.compile(r"\s*#\S+")


def parse_date(m):
    y, mo, d = map(int, m.groups())
    if y < 100:
        y += 2000
    try:
        return dt.date(y, mo, d).isoformat()
    except ValueError:
        return None


def words_all(cfg):
    ws = []
    for sec in cfg.sections():
        if sec.startswith("게시판:"):
            ws += [w.strip() for w in cfg[sec].get("제목키워드", "").split(",") if w.strip()]
    return ws


def pick_subject(title, keywords):
    t = re.sub(r"^\s*[\[(【][^\])】]*[\])】]\s*", "", title)          # 앞의 [주일오전예배] 같은 머리말
    parts = [x.strip() for x in re.split(r"\s+[-|ㅣ/]\s+", t) if x.strip()]
    def noise(x):
        y = DATE_RE.sub("", x)
        for w in keywords + ["예배", "설교", "주일", "군산남성교회", "남성교회"]:
            y = y.replace(w, "")
        return len(re.sub(r"[\s.\-·()\[\]]", "", y)) < 2
    good = [x for x in parts if not noise(x)] or parts or [title]
    sub = DATE_RE.sub("", good[0]).strip(" -·|")
    return sub or title


def classify(cfg, v):
    sn = v["snippet"]; title = HASH_RE.sub("", sn["title"]).strip(); desc = sn.get("description", "")
    if "#shorts" in (sn["title"] + desc).lower() or iso_seconds(v["contentDetails"].get("duration")) <= 70:
        return None
    pub = dt.datetime.fromisoformat(sn["publishedAt"].replace("Z", "+00:00")).astimezone(KST)
    board = None
    for key in ("성경읽기", "찬양대", "수요저녁", "주일오후", "주일오전"):
        sec = cfg["게시판:" + key]
        words = [w.strip() for w in sec.get("제목키워드", "").split(",") if w.strip()]
        if any(w in title for w in words):
            board = key
            break
    if not board:
        return {"board": None, "title": title, "vid": v["id"], "date": pub.date().isoformat()}
    sec = cfg["게시판:" + board]
    m = DATE_RE.search(title)
    date = parse_date(m) if m else None
    if not date:
        m2 = re.search(r"(?<!\d)(\d{1,2})\s*월\s*(\d{1,2})\s*일", title)
        if m2:
            mo, d = int(m2.group(1)), int(m2.group(2))
            y = pub.year - (1 if mo > pub.month else 0)
            try:
                date = dt.date(y, mo, d).isoformat()
            except ValueError:
                date = None
    date = date or pub.date().isoformat()
    live_pat = cfg["실행"].get("실황영상패턴", "").strip()
    is_live = bool(live_pat and re.search(live_pat, title))
    subject = title if board == "성경읽기" else pick_subject(title, words_all(cfg))
    p_desc = field(desc, ["설교자", "설교", "말씀"]) if board != "성경읽기" else ""
    p_desc = re.sub(r"\s*(목사|부목사|전도사)$", r" \1", p_desc).strip()
    if board not in ("성경읽기", "찬양대") and not re.search(r"(목사|전도사|강도사|선교사)$", p_desc):
        p_desc = preacher_name(desc) or p_desc
    preacher = p_desc or sec.get("기본설교자", "").strip()
    if board == "성경읽기":
        word = HASH_RE.sub("", (desc.strip().splitlines() or [""])[0]).strip()
        refs = []
    else:
        btxt = field(desc, ["본문", "성경본문", "말씀본문"]) or title
        refs = parse_refs(btxt) or parse_refs(desc)
        word = ref_str(refs) if refs else HASH_RE.sub("", field(desc, ["본문"])).strip()
    return {"board": board, "pageCode": int(sec["pageCode"]), "date": date, "subject": subject[:100],
            "preacher": preacher[:40], "preacher_from_desc": bool(p_desc), "word": word[:100],
            "refs": refs, "use_verses": sec.getboolean("성경본문넣기", True),
            "vid": v["id"], "title": title, "live": is_live}


def borrow_from_live(items, lives):
    """설교만 자른 영상에 본문·설교자가 없으면, 같은 날 같은 예배 실황 영상의 설명란에서 가져온다."""
    for it in items:
        lv = next((l for l in lives if l["board"] == it["board"] and l["date"] == it["date"]), None)
        if not lv:
            continue
        if not it["refs"] and lv["refs"]:
            it["refs"], it["word"] = lv["refs"], lv["word"]
        if not it["preacher_from_desc"] and lv["preacher_from_desc"]:
            it["preacher"] = lv["preacher"]
            it["preacher_from_desc"] = True


# ---------------------------------------------------------------- 기록
def load_log():
    if not LOG_PATH.exists():
        return set()
    with open(LOG_PATH, encoding="utf-8-sig") as f:
        return {r["영상ID"] for r in csv.DictReader(f)}


def write_log(item):
    new = not LOG_PATH.exists()
    with open(LOG_PATH, "a", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["등록시각", "게시판", "날짜", "제목", "영상ID"])
        w.writerow([dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M"), item["board"], item["date"], item["subject"], item["vid"]])


# ---------------------------------------------------------------- 홈페이지(브라우저)
JS_EXISTING = r"""
async (pc) => {
  const rows = [];
  for (let p = 1; p <= 40; p++) {
    const h = await (await fetch(`/core/admin/vod/list.php?pageCode=${pc}&page=${p}`)).text();
    const d = new DOMParser().parseFromString(h, 'text/html');
    const rs = [...d.querySelectorAll('table tr')].map(r => r.textContent.replace(/\s+/g,' ').trim()).filter(s => /^\d+ \d{4}-\d{2}-\d{2}/.test(s));
    if (!rs.length) break; rows.push(...rs);
  }
  return rows;
}"""

JS_SETFILE = r"""
([b64, name]) => {
  const F = document.Write_Form; if (!F || !F.thumbnail) return 0;
  const bin = atob(b64); const u = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);
  const dt = new DataTransfer(); dt.items.add(new File([u], name, {type: 'image/jpeg'}));
  F.thumbnail.files = dt.files; return F.thumbnail.files.length;
}"""

JS_FILL = r"""
async (it) => {
  const BOOKS = %s;
  const esc = s => s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
  const F = document.Write_Form; if (!F) return '글쓰기 화면이 아닙니다';
  for (let i = 0; i < 75; i++) { if (window.CKEDITOR && CKEDITOR.instances.boardContent && CKEDITOR.instances.boardContent.status === 'ready') break; await new Promise(r => setTimeout(r, 200)); }
  const [y, m, d] = it.date.split('-');
  for (const [n, v] of [['year', y], ['month', m], ['day', d]]) {
    const s = F[n]; const o = [...s.options].find(o => o.value == v || o.value == String(+v)); if (!o) return '날짜 선택 불가 ' + it.date; s.value = o.value;
  }
  F.subject.value = it.subject;
  if (F.preacher) F.preacher.value = it.preacher;
  if (F.word) F.word.value = it.word;
  const vf = [...F.elements].find(e => /^vodFile_\d+$/.test(e.name)); if (!vf) return '영상 칸 없음';
  vf.value = 'https://www.youtube.com/embed/' + it.vid;
  let html = '';
  for (const [b, c, s, e] of it.refs) {
    const code = BOOKS.indexOf(b) + 1; if (!code) continue;
    const t = await (await fetch('/core/xml/admin/bibleSearch.xml.html', {method:'POST', headers:{'Content-Type':'application/x-www-form-urlencoded'}, body:`code=julInfo&bibleKind=B_GAE&bookCode=${code}&jangCode=${c}&julS=${s}&julE=${e}`})).text();
    const x = new DOMParser().parseFromString(t, 'text/xml');
    const vs = [...x.querySelectorAll('julList')].map(l => [+l.querySelector('jul').textContent, l.querySelector('word').textContent]).filter(([j]) => j >= s && j <= e);
    if (!vs.length) continue;
    html += `<p><strong>${esc(b)} ${c}:${s}${e != s ? '-' + e : ''} (개역개정)</strong></p><p>` + vs.map(([j, w]) => `${j} ${esc(w)}`).join('<br>') + '</p>';
  }
  if (window.CKEDITOR && CKEDITOR.instances.boardContent) CKEDITOR.instances.boardContent.setData(html);
  return 'ok';
}""" % json.dumps(BOOKS, ensure_ascii=False)


def thumb_file(vid, folder):
    for q in ("maxresdefault", "sddefault", "hqdefault"):
        try:
            r = requests.get(f"https://i.ytimg.com/vi/{vid}/{q}.jpg", timeout=20)
            if r.ok and len(r.content) > 3000:
                p = Path(folder) / f"{vid}.jpg"
                p.write_bytes(r.content)
                return p
        except requests.RequestException:
            pass
    return None


def ensure_login(page):
    page.goto(ADMIN + "/core/admin/vod/list.php?pageCode=8")
    page.wait_for_load_state("domcontentloaded")
    if "list.php" in page.url and page.locator("text=등록하기").count() > 0:
        return
    page.goto(ADMIN)
    say()
    say("  ▶ 열린 엣지 창에서 교회사랑넷 관리자로 로그인해 주세요.")
    say("    (처음 한 번만 하면 다음부터는 로그인된 상태로 시작합니다. '로그인 유지'가 있으면 체크해 주세요.)")
    input("    로그인을 마쳤으면 이 창에서 Enter 를 누르세요...")
    page.goto(ADMIN + "/core/admin/vod/list.php?pageCode=8")
    if page.locator("text=등록하기").count() == 0:
        raise SystemExit("관리자 로그인이 확인되지 않았습니다. 다시 실행해 주세요.")


def already_there(it, rows):
    """같은 게시판에 제목 앞부분이 같고 날짜가 7일 이내인 글이 있으면 이미 있는 것으로 본다."""
    key = re.sub(r"\s+", "", it["subject"])[:8]
    d0 = dt.date.fromisoformat(it["date"])
    m = re.search(r"(\d+)\s*회차", it["subject"])
    if m:   # 성경읽기처럼 회차가 있는 글은 회차 번호가 같아야만 이미 있는 것으로 본다
        n = m.group(1)
        return any(re.search(rf"(?<!\d){n}\s*회차", r) for r in rows)
    for r in rows:
        parts = r.split(" ")
        try:
            d = dt.date.fromisoformat(parts[1])
        except (IndexError, ValueError):
            continue
        rest = " ".join(parts[2:])
        if abs((d - d0).days) <= 7 and key and key in re.sub(r"\s+", "", rest):
            return True
        if abs((d - d0).days) <= 7 and it.get("use_verses") and is_dup(it["subject"], rest):
            return True
    return False


def post_all(items):
    from playwright.sync_api import sync_playwright
    profile = Path(os.environ.get("LOCALAPPDATA", str(HERE))) / "NamsungHomepageEdge"
    tmp = tempfile.mkdtemp(prefix="thumb_")
    ok = fail = 0
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(profile), channel="msedge", headless=False,
                                                   viewport={"width": 1300, "height": 900})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        dialogs = []
        page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
        ensure_login(page)
        existing = {}
        touched = {}
        for it in items:
            pc = it["pageCode"]
            if pc not in existing:
                page.goto(f"{ADMIN}/core/admin/vod/list.php?pageCode={pc}")
                existing[pc] = page.evaluate(JS_EXISTING, pc)
            if already_there(it, existing[pc]):
                say(f"  – 이미 있음, 건너뜀: [{it['board']}] {it['date']} {it['subject']}")
                write_log(it)
                continue
            try:
                dialogs.clear()
                page.goto(f"{ADMIN}/core/admin/vod/write.php?1=1&pageCode={pc}")
                page.wait_for_load_state("load")
                res = page.evaluate(JS_FILL, dict(it, refs=it["refs"] if it.get("use_verses", True) else []))
                if res != "ok":
                    raise RuntimeError(res)
                tf = thumb_file(it["vid"], tmp)
                if tf:
                    n = page.evaluate(JS_SETFILE, [base64.b64encode(tf.read_bytes()).decode(), tf.name])
                    if not n:
                        say("    (사진 칸을 찾지 못했습니다 — 끝난 뒤 다시 확인합니다)")
                    time.sleep(1)
                else:
                    say(f"    (썸네일을 받지 못했습니다: {it['vid']} — 나중에 정리하기.bat 으로 다시 채울 수 있습니다)")
                time.sleep(0.5)
                with page.expect_navigation(timeout=60000):
                    page.evaluate("checkValue()")
                page.wait_for_load_state("load")
                if dialogs:
                    raise RuntimeError("경고창: " + " / ".join(dialogs))
                write_log(it)
                ok += 1
                touched[pc] = it["board"]
                say(f"  ✓ [{it['board']}] {it['date']} {it['subject']}")
            except Exception as e:
                fail += 1
                say(f"  ✗ [{it['board']}] {it['date']} {it['subject']} — {str(e)[:200]}")
            time.sleep(1)
        if touched:
            try:
                check_recent_thumbs(page, [(n, pc) for pc, n in touched.items()])
            except Exception as e:
                say(f"  (썸네일 다시 확인 중 문제: {str(e)[:120]})")
        ctx.close()
    return ok, fail


# ---------------------------------------------------------------- 정리 (실황 글 지우기 + 겹친 글 지우기 + 빠진 썸네일 채우기)
JS_ROWS = r"""
async ([pc, maxp]) => {
  const out = [], seen = new Set();
  for (let p = 1; p <= maxp; p++) {
    const h = await (await fetch(`/core/admin/vod/list.php?pageCode=${pc}&page=${p}`)).text();
    const d = new DOMParser().parseFromString(h, 'text/html');
    let n = 0;
    for (const tr of d.querySelectorAll('table tr')) {
      const t = tr.textContent.replace(/\s+/g, ' ').trim();
      const m = t.match(/^\d+ (\d{4}-\d{2}-\d{2}) (.*)$/); if (!m) continue;
      const k = tr.innerHTML.match(/num=(\d+)&(?:amp;)?pageCode=/); if (!k || seen.has(k[1])) continue;
      seen.add(k[1]); n++;
      out.push({num: k[1], date: m[1], text: m[2]});
    }
    if (!n) break;
  }
  return out;
}"""

# 글 수정 화면을 (화면 이동 없이) 읽어서 제목·영상주소·사진 등록 여부를 확인
JS_SCAN = r"""
async ([pc, nums]) => {
  const imgOk = src => new Promise(res => {
    const im = new Image(); const t = setTimeout(() => res(null), 15000);
    im.onload = () => { clearTimeout(t); res(im.naturalWidth > 1); };
    im.onerror = () => { clearTimeout(t); res(false); };
    im.src = new URL(src, location.href).href;
  });
  const one = async num => {
    try {
      const h = await (await fetch(`/core/admin/vod/write.php?page=1&num=${num}&pageCode=${pc}`)).text();
      const d = new DOMParser().parseFromString(h, 'text/html');
      const F = d.querySelector('form[name=Write_Form]');
      if (!F) return {num, ok: false};
      const subj = F.querySelector('[name=subject]');
      const vf = [...F.querySelectorAll('[name]')].find(e => /^vodFile_\d+$/.test(e.name));
      const th = F.querySelector('input[name=thumbnail]');
      const tr = th ? th.closest('tr') : null;
      const has = tr ? /등록한 사진이 있습니다/.test(tr.textContent) : null;
      let src = '';
      if (tr) {
        const im = tr.querySelector('img');
        const a = [...tr.querySelectorAll('a')].find(x => /\.(jpe?g|png|gif|webp)(\?|$)/i.test(x.getAttribute('href') || ''));
        src = im ? (im.getAttribute('src') || '') : (a ? a.getAttribute('href') : '');
      }
      let broken = false;
      if (has && src) broken = (await imgOk(src)) === false;
      return {num, ok: true, subject: subj ? subj.value : '', vod: vf ? (vf.value || vf.textContent || '') : '',
              has, broken, src};
    } catch (e) { return {num, ok: false, err: String(e)}; }
  };
  const out = []; let i = 0;
  await Promise.all(Array.from({length: 4}, async () => { while (i < nums.length) out.push(await one(nums[i++])); }));
  return out;
}"""

# 예전에 썸네일 249개를 잘 넣었던 방식 그대로: 목록 화면 안에서 수정 화면을 열어 사진만 넣고 저장
JS_ADDTHUMB = r"""
async ([pc, num, vid]) => {
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  let file = null;
  for (const q of ['maxresdefault', 'sddefault', 'hqdefault']) {
    try {
      const r = await fetch(`https://i.ytimg.com/vi/${vid}/${q}.jpg`); if (!r.ok) continue;
      const b = await r.blob(); if (b.size < 3000) continue;
      file = new File([b], `${vid}.jpg`, {type: 'image/jpeg'}); break;
    } catch (e) {}
  }
  if (!file) return '유튜브 썸네일을 받지 못함';
  const f = document.createElement('iframe');
  f.style.cssText = 'position:fixed;left:-3000px;top:0;width:1200px;height:900px';
  document.body.appendChild(f);
  try {
    f.src = `/core/admin/vod/write.php?page=1&num=${num}&pageCode=${pc}`;
    await new Promise(r => f.onload = r);
    const w = f.contentWindow, d = f.contentDocument;
    for (let i = 0; i < 75; i++) { if (w.CKEDITOR && w.CKEDITOR.instances.boardContent && w.CKEDITOR.instances.boardContent.status === 'ready') break; await sleep(200); }
    const F = d.Write_Form; if (!F) return '수정 화면을 불러오지 못함';
    const input = F.thumbnail; if (!input) return '사진 칸 없음';
    const dt = new DataTransfer(); dt.items.add(file); input.files = dt.files;
    let alerted = null; w.alert = m => { alerted = m; }; w.confirm = () => true;
    const nav = new Promise(r => f.onload = r);
    w.checkValue();
    const ok = await Promise.race([nav.then(() => true), sleep(30000).then(() => false)]);
    if (alerted) return '경고창: ' + alerted;
    return ok ? 'ok' : '응답 없음(30초)';
  } finally { f.remove(); }
}"""

JS_DELETE = r"""
(n) => { const f = document.listForm; f.processType.value = 'delete'; f.num.value = n; new cryptSubmit(f, f.cryptKey); }
"""

VID_RE = re.compile(r"(?:embed/|v=|youtu\.be/|shorts/)([\w-]{11})")


def norm_title(t):
    return re.sub(r"[^0-9A-Za-z가-힣]", "", t or "")


def is_dup(a, b):
    """제목이 한쪽에 통째로 들어 있거나, 8글자 이상 똑같이 이어지는 부분이 있으면 같은 설교로 본다."""
    a, b = norm_title(a), norm_title(b)
    if len(a) < 4 or len(b) < 4:
        return False
    s, l = sorted((a, b), key=len)
    if len(s) >= 6 and s in l:
        return True
    return len(s) >= 8 and any(s[i:i + 8] in l for i in range(len(s) - 7))


def sermon_boards(cfg):
    return {int(cfg[sec]["pageCode"]) for sec in cfg.sections()
            if sec.startswith("게시판:") and cfg[sec].get("성경본문넣기", "no").strip().lower() in ("yes", "y", "예", "1", "true")}


def open_list(page, pc):
    page.goto(f"{ADMIN}/core/admin/vod/list.php?pageCode={pc}")
    page.wait_for_load_state("load")


def fill_thumbs(page, targets):
    """targets: [(게시판이름, pageCode, scan결과)] — 사진을 넣고 다시 읽어서 정말 들어갔는지 확인한다."""
    ok = bad = 0
    cur = None
    for name, pc, it in targets:
        m = VID_RE.search(it.get("vod") or "")
        label = f"[{name}] {it.get('subject', '')[:40]}"
        if not m:
            say(f"  – 유튜브 주소가 없어 건너뜀: {label}")
            continue
        try:
            if cur != pc:
                open_list(page, pc)
                cur = pc
            res = page.evaluate(JS_ADDTHUMB, [pc, it["num"], m.group(1)])
            if res != "ok":
                raise RuntimeError(res)
            chk = page.evaluate(JS_SCAN, [pc, [it["num"]]])[0]
            if chk.get("has") and not chk.get("broken"):
                ok += 1
                say(f"  ✓ 썸네일 넣음: {label}")
            else:
                bad += 1
                say(f"  ✗ 저장했는데도 사진이 확인되지 않음: {label}")
        except Exception as e:
            bad += 1
            say(f"  ✗ {label} — {str(e)[:150]}")
            cur = None
        time.sleep(0.8)
    return ok, bad


def delete_posts(page, posts):
    for name, pc, it, label in posts:
        try:
            open_list(page, pc)
            with page.expect_navigation(timeout=60000):
                page.evaluate(JS_DELETE, it["num"])
            page.wait_for_load_state("load")
            say(f"  ✓ 지움: [{name}] {label}")
        except Exception as e:
            say(f"  ✗ 못 지움: [{name}] {label} — {str(e)[:120]}")
        time.sleep(0.8)


def ask_yes(q):
    return input(q).strip().lower() in ("y", "ㅛ", "yes")


def maintenance():
    from playwright.sync_api import sync_playwright
    cfg = load_cfg()
    live_pat = cfg["실행"].get("실황영상패턴", "").strip() or r"^군산남성교회.*예배"
    boards = [(sec.split(":", 1)[1], int(cfg[sec]["pageCode"])) for sec in cfg.sections() if sec.startswith("게시판:")]
    sermon_pcs = sermon_boards(cfg)
    profile = Path(os.environ.get("LOCALAPPDATA", str(HERE))) / "NamsungHomepageEdge"
    say("=" * 64)
    say("  홈페이지 정리: 실황 글 지우기 + 두 번 올라간 글 지우기 + 빠진 썸네일 채우기")
    say("=" * 64)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(profile), channel="msedge", headless=False,
                                                   viewport={"width": 1300, "height": 900})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.on("dialog", lambda d: d.accept())
        ensure_login(page)

        # 0) 모든 글의 수정 화면을 읽어 둔다
        posts = {}   # pc -> (name, [scan + date])
        for name, pc in boards:
            open_list(page, pc)
            rows = page.evaluate(JS_ROWS, [pc, 60])
            scan = {x["num"]: x for x in page.evaluate(JS_SCAN, [pc, [r["num"] for r in rows]])}
            items = []
            for r in rows:
                it = dict(scan.get(r["num"], {"num": r["num"], "ok": False}))
                it["date"] = r["date"]
                if not it.get("subject"):
                    it["subject"] = r["text"]
                items.append(it)
            posts[pc] = (name, items)
            no = sum(1 for x in items if x.get("ok") and x.get("has") is False)
            br = sum(1 for x in items if x.get("broken"))
            un = sum(1 for x in items if not x.get("ok"))
            say(f"  {name}: 글 {len(items)}개 — 사진 없음 {no}" + (f", 사진 깨짐 {br}" if br else "") + (f", 못 읽음 {un}" if un else ""))

        # 1) 실황 영상 글
        lives = [(name, pc, it, f"{it['date']} {it['subject'][:50]}")
                 for pc, (name, items) in posts.items() for it in items if re.search(live_pat, it["subject"])]
        if lives:
            say(f"\n[1] 지울 실황 영상 글 {len(lives)}개")
            for name, pc, it, label in lives:
                say(f"   [{name}] {label}")
            if ask_yes("\n이 글들을 지울까요? 지우면 되돌릴 수 없습니다. (Y = 지우기 / N = 건너뛰기) : "):
                delete_posts(page, lives)
                gone = {(pc, it["num"]) for _, pc, it, _ in lives}
                for pc in posts:
                    posts[pc] = (posts[pc][0], [x for x in posts[pc][1] if (pc, x["num"]) not in gone])
        else:
            say("\n[1] 지울 실황 영상 글이 없습니다.")

        # 2) 같은 설교가 두 번 올라간 글 (예전 홈페이지에서 옮긴 글 + 유튜브에서 올린 글)
        dups = []
        for pc, (name, items) in posts.items():
            if pc not in sermon_pcs:
                continue
            for i, a in enumerate(items):
                for b in items[i + 1:]:
                    try:
                        gap = abs((dt.date.fromisoformat(a["date"]) - dt.date.fromisoformat(b["date"])).days)
                    except ValueError:
                        continue
                    if gap <= 7 and is_dup(a["subject"], b["subject"]):
                        keep, drop = sorted((a, b), key=lambda x: int(x["num"]))   # 먼저 올린 글(옮긴 글)을 남김
                        dups.append((name, pc, keep, drop))
        if dups:
            say(f"\n[2] 같은 설교가 두 번 올라간 것으로 보이는 글 {len(dups)}쌍")
            for name, pc, keep, drop in dups:
                say(f"   [{name}] 남김: {keep['date']} {keep['subject'][:40]}")
                say(f"   {' ' * len(name)}   지움: {drop['date']} {drop['subject'][:40]}")
            if ask_yes("\n'지움' 쪽 글을 지울까요? 되돌릴 수 없습니다. (Y = 지우기 / N = 건너뛰기) : "):
                delete_posts(page, [(n, pc, d, f"{d['date']} {d['subject'][:40]}") for n, pc, _, d in dups])
                gone = {(pc, d["num"]) for _, pc, _, d in dups}
                for pc in posts:
                    posts[pc] = (posts[pc][0], [x for x in posts[pc][1] if (pc, x["num"]) not in gone])
        else:
            say("\n[2] 두 번 올라간 글이 없습니다.")

        # 3) 빠진 썸네일
        need = [(name, pc, it) for pc, (name, items) in posts.items() for it in items
                if it.get("ok") and (it.get("has") is False or it.get("broken"))]
        if not need:
            say("\n[3] 썸네일이 빠진 글이 없습니다.")
        else:
            say(f"\n[3] 썸네일이 빠진 글 {len(need)}개")
            for name, pc, it in need[:40]:
                say(f"   [{name}] {it['date']} {it['subject'][:40]}" + ("  (사진 깨짐)" if it.get("broken") else ""))
            if len(need) > 40:
                say(f"   … 외 {len(need) - 40}개")
            if len(need) <= 30 or ask_yes(f"\n{len(need)}개에 썸네일을 넣을까요? (Y/N) : "):
                ok, bad = fill_thumbs(page, need)
                say(f"\n결과: 썸네일 넣음 {ok}개" + (f" / 실패 {bad}개" if bad else ""))
        unread = [(name, it) for pc, (name, items) in posts.items() for it in items if not it.get("ok")]
        if unread:
            say(f"\n(수정 화면을 읽지 못한 글 {len(unread)}개: " + ", ".join(f"[{n}] {it['subject'][:20]}" for n, it in unread[:5]) + ")")
        ctx.close()


def check_recent_thumbs(page, boards_touched):
    """올린 뒤 각 게시판 첫 2쪽을 다시 읽어 썸네일이 빠진 글이 있으면 바로 채운다."""
    need = []
    for name, pc in boards_touched:
        open_list(page, pc)
        rows = page.evaluate(JS_ROWS, [pc, 2])
        for it in page.evaluate(JS_SCAN, [pc, [r["num"] for r in rows]]):
            if it.get("ok") and (it.get("has") is False or it.get("broken")):
                need.append((name, pc, it))
    if need:
        say(f"\n썸네일이 빠진 글 {len(need)}개를 찾아 다시 넣습니다...")
        fill_thumbs(page, need)


# ---------------------------------------------------------------- 실행
def main():
    if not CFG_PATH.exists():
        raise SystemExit("설정.ini 파일이 없습니다. 프로그램과 같은 폴더에 두세요.")
    cfg = load_cfg()
    days = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else int(cfg["실행"].get("확인할날수", "10"))
    say("=" * 64)
    say(f"  군산남성교회 유튜브 → 홈페이지 올리기   (최근 {days}일 영상 확인)")
    say("=" * 64)
    vids = recent_videos(cfg, days)
    done = load_log()
    only = [w.strip() for w in cfg["실행"].get("올릴게시판", "전체").split(",") if w.strip()]
    items, skipped, lives = [], [], []
    for v in vids:
        c = classify(cfg, v)
        if c is None:
            continue
        if not c["board"]:
            hide = cfg["실행"].get("숨길영상패턴", "").strip()
            if v["id"] not in done and not (hide and re.search(hide, c["title"])):
                skipped.append(c)
            continue
        if c["live"]:
            lives.append(c)
            continue
        if v["id"] in done or ("전체" not in only and c["board"] not in only):
            continue
        items.append(c)
    borrow_from_live(items, lives)
    if skipped:
        say("\n[게시판을 정하지 못해 건너뛰는 영상 (예배 실황·설교 외 영상)]")
        for c in skipped:
            say(f"   {c['date']}  {c['title']}")
    if not items:
        say("\n새로 올릴 영상이 없습니다.")
        return
    say(f"\n[홈페이지에 올릴 영상 {len(items)}개]")
    for i, c in enumerate(items, 1):
        extra = " / ".join(x for x in (c["preacher"], c["word"]) if x)
        say(f"  {i:>2}. [{c['board']}] {c['date']}  {c['subject']}" + (f"  ({extra})" if extra else ""))
    say()
    ans = input("이대로 올릴까요? (Y = 올리기 / N = 그만두기) : ").strip().lower()
    if ans not in ("y", "ㅛ", "yes"):
        say("올리지 않고 끝냅니다.")
        return
    ok, fail = post_all(items)
    say()
    say(f"완료: {ok}개 등록" + (f", 실패 {fail}개 (위의 ✗ 줄을 캡처해서 보내 주세요)" if fail else ""))


if __name__ == "__main__":
    try:
        if len(sys.argv) > 1 and sys.argv[1] == "정리":
            maintenance()
        else:
            main()
    except SystemExit as e:
        if e.code not in (None, 0):
            say(f"\n[중단] {e.code}")
    except Exception as e:
        say(f"\n[오류] {type(e).__name__}: {e}")
