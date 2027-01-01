# -*- coding: utf-8 -*-
"""
군산남성교회 - 유튜브 새 영상을 홈페이지에 올리는 프로그램 (누구나 쓰는 창 버전)
홈페이지올리기.bat 을 더블클릭해서 실행합니다.

유튜브 계정은 필요 없고, 홈페이지 관리자(교회사랑넷) 아이디·비밀번호만 입력합니다.
이미 올린 영상인지는 홈페이지 글의 유튜브 영상 주소로 판단하고, 주소를 못 읽으면 제목과 날짜로 판단합니다.
"""
import base64, contextlib, ctypes, datetime as dt, json, os, queue, re, tempfile, threading, time
from ctypes import wintypes
from pathlib import Path

import requests

import home_core as core

ACCOUNT_PATH = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "NamsungHomepageUploader" / "account.json"
HEADLESS = True
PUBLIC = "https://www.namsungch.com"


class UserError(Exception):
    """화면에 그대로 보여 줄 안내"""


# ---------------------------------------------------------------- 계정 저장 (이 PC의 이 윈도우 사용자만 풀 수 있게 암호화)
class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def _dpapi(name, raw):
    buf = ctypes.create_string_buffer(raw, len(raw))
    src, dst = _Blob(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), _Blob()
    if not getattr(ctypes.windll.crypt32, name)(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(dst)):
        raise OSError("Windows 암호화 실패")
    try:
        return ctypes.string_at(dst.data, dst.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(dst.data, ctypes.c_void_p))


def load_account():
    try:
        d = json.loads(ACCOUNT_PATH.read_text("utf-8"))
        pw = _dpapi("CryptUnprotectData", base64.b64decode(d["pw"])).decode("utf-8") if d.get("pw") else ""
        return d.get("id", ""), pw
    except (OSError, ValueError, KeyError):
        return "", ""


def save_account(uid, pw, keep):
    if not keep:
        ACCOUNT_PATH.unlink(missing_ok=True)
        return
    ACCOUNT_PATH.parent.mkdir(parents=True, exist_ok=True)
    enc = base64.b64encode(_dpapi("CryptProtectData", pw.encode("utf-8"))).decode()
    ACCOUNT_PATH.write_text(json.dumps({"id": uid, "pw": enc}), "utf-8")


# ---------------------------------------------------------------- 홈페이지
def open_browser(p):
    for channel in ("chrome", "msedge"):
        try:
            return p.chromium.launch(channel=channel, headless=HEADLESS)
        except Exception:
            continue
    raise UserError("크롬이나 엣지를 열지 못했습니다. 둘 중 하나를 설치한 뒤 다시 실행해 주세요.")


def login(page, dialogs, uid, pw):
    page.goto(core.ADMIN + "/")
    page.wait_for_selector("form[name=loginForm]", timeout=30000)
    page.wait_for_load_state("load")
    page.fill("form[name=loginForm] [name=id]", uid)
    page.fill("form[name=loginForm] [name=password]", pw)
    dialogs.clear()
    page.evaluate("() => { loginCheck(); }")
    end = time.time() + 20
    while time.time() < end and not dialogs and "/login/" in page.url:
        page.wait_for_timeout(300)
    if dialogs:
        raise UserError("로그인하지 못했습니다: " + " / ".join(d.strip() for d in dialogs))
    try:
        page.wait_for_load_state("load", timeout=15000)
    except Exception:
        pass
    core.open_list(page, 8)
    if page.locator("text=등록하기").count() == 0:
        raise UserError("로그인이 확인되지 않았습니다. 아이디·비밀번호와 게시판 관리 권한을 확인해 주세요.")


# 수정 화면 전체에서 유튜브 영상 주소를 찾는다 (입력칸에 없을 수도 있어서). vids: 이번에 찾은 영상들
JS_IDS = r"""
async ([pc, nums, vids]) => {
  const out = {}; let i = 0;
  await Promise.all(Array.from({length: 4}, async () => { while (i < nums.length) {
    const n = nums[i++];
    try {
      const h = await (await fetch(`/core/admin/vod/write.php?page=1&num=${n}&pageCode=${pc}`)).text();
      const hit = vids.find(v => h.includes(v));
      const m = h.match(/(?:embed\/|[?&;]v=|youtu\.be\/|shorts\/|\/vi\/)([\w-]{11})(?![\w-])/);
      out[n] = hit || (m ? m[1] : null);
    } catch (e) { out[n] = null; }
  } }));
  return out;
}"""


def scan_board(page, pc, days, vids=()):
    """최근 글들의 수정 화면을 읽어 영상 주소까지 가져온다."""
    core.open_list(page, pc)
    rows = page.evaluate(core.JS_ROWS, [pc, 3 + days // 10])
    since = (dt.date.today() - dt.timedelta(days=days + 45)).isoformat()
    rows_near = [r for r in rows if r["date"] >= since]
    scan = {x["num"]: x for x in page.evaluate(core.JS_SCAN, [pc, [r["num"] for r in rows_near]])}
    ids = page.evaluate(JS_IDS, [pc, [r["num"] for r in rows_near], list(vids)])
    posts = []
    for r in rows_near:
        x = dict(scan.get(r["num"], {"num": r["num"], "ok": False}))
        m = core.VID_RE.search(x.get("vod") or "")
        x.update(date=r["date"], text=r["text"], vid=m.group(1) if m else ids.get(r["num"]))
        posts.append(x)
    return len(rows), posts


def gap_days(a, b):
    try:
        return abs((dt.date.fromisoformat(a) - dt.date.fromisoformat(b)).days)
    except ValueError:
        return 9999


def same_title(item, post):
    return core.norm_title(item["subject"]) in core.norm_title(post["text"] + " " + (post.get("subject") or ""))


def judge(item, total, posts):
    """(상태, 기본 선택 여부). 상태가 None 이면 이미 올라간 영상."""
    if any(x["vid"] == item["vid"] for x in posts):
        return None, False
    if not total:
        return "게시판을 읽지 못함 - 직접 확인", False
    near = [x for x in posts if gap_days(x["date"], item["date"]) <= 7]
    twins = [x for x in near if same_title(item, x)]
    if any(not x["vid"] for x in twins):        # 영상 주소를 못 읽었지만 제목과 날짜가 맞는 글
        return None, False
    if twins or (item["use_verses"] and any(core.is_dup(item["subject"], x.get("subject") or x["text"]) for x in near)):
        return "비슷한 글 있음 - 직접 확인", False
    if any(not x["vid"] and x["date"] == item["date"] for x in near):
        return "같은 날짜 글 있음 - 직접 확인", False
    return "새 영상", True


def find_doubles(posts):
    """날짜와 제목이 똑같은 글 묶음에서 먼저 올린 글만 남기고 나머지를 돌려준다."""
    first, drop = {}, []
    for x in sorted(posts, key=lambda x: int(x["num"])):
        # 수정 화면에서 제목을 못 읽을 수 있으므로 늘 목록에 보이는 글자(제목·본문)로 비교한다. 끝의 '조회수 수정 삭제'는 뺀다.
        k = (x["date"], core.norm_title(re.sub(r"\s*\d*\s*수정\s*삭제\s*$", "", x["text"])))
        if not k[1]:
            continue
        old = first.setdefault(k, x)
        if old is not x and not (old["vid"] and x["vid"] and old["vid"] != x["vid"]):
            drop.append(x)
    return drop


def collect(cfg, days):
    only = [w.strip() for w in cfg["실행"].get("올릴게시판", "전체").split(",") if w.strip()]
    items, lives = [], []
    for v in core.recent_videos(cfg, days):
        c = core.classify(cfg, v)
        if not c or not c["board"]:
            continue
        if c["live"]:
            lives.append(c)
        elif "전체" in only or c["board"] in only:
            items.append(c)
    core.borrow_from_live(items, lives)
    return items


def post_one(page, dialogs, it, tmp):
    dialogs.clear()
    page.goto(f"{core.ADMIN}/core/admin/vod/write.php?1=1&pageCode={it['pageCode']}")
    page.wait_for_load_state("load")
    res = page.evaluate(core.JS_FILL, dict(it, refs=it["refs"] if it["use_verses"] else []))
    if res != "ok":
        raise RuntimeError(res)
    tf = core.thumb_file(it["vid"], tmp)
    if tf:
        page.evaluate(core.JS_SETFILE, [base64.b64encode(tf.read_bytes()).decode(), tf.name])
        page.wait_for_timeout(1000)
    with page.expect_navigation(timeout=60000):
        page.evaluate("() => { checkValue(); }")
    page.wait_for_load_state("load")
    if dialogs:
        raise RuntimeError("경고창: " + " / ".join(dialogs))


@contextlib.contextmanager
def admin_page(uid, pw, log, on_login):
    from playwright.sync_api import sync_playwright
    core.say = lambda msg="": log(str(msg).strip())
    with sync_playwright() as p:
        browser = open_browser(p)
        try:
            page = browser.new_page(viewport={"width": 1300, "height": 900})
            dialogs = []
            page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
            log("홈페이지에 로그인하는 중입니다...")
            login(page, dialogs, uid, pw)
            on_login()
            yield page, dialogs
        finally:
            browser.close()


def run_session(uid, pw, days, log, show_list, wait_choice, on_login=lambda: None):
    """로그인 → 새 영상 찾기 → (사람이 고름) → 올리기 → 정말 올라갔는지 확인. (성공 수, 실패 수)를 돌려준다."""
    log("유튜브에서 최근 영상을 읽는 중입니다...")
    items = collect(core.load_cfg(), days)
    vids = [i["vid"] for i in items]
    with admin_page(uid, pw, log, on_login) as (page, dialogs):
        log("로그인했습니다. 이미 올라간 영상인지 확인하는 중입니다...")
        boards = {pc: scan_board(page, pc, days, vids) for pc in sorted({i["pageCode"] for i in items})}
        unread = sum(1 for _, posts in boards.values() for x in posts if not x["vid"])
        if unread:
            log(f"(영상 주소를 읽지 못한 글 {unread}개는 제목과 날짜로 비교했습니다)")
        new = []
        for it in items:
            status, checked = judge(it, *boards[it["pageCode"]])
            if status:
                new.append(dict(it, status=status, checked=checked))
        show_list(new)
        chosen = wait_choice() if new else []
        if not chosen:
            return 0, 0
        posted, fail = [], 0
        with tempfile.TemporaryDirectory(prefix="thumb_") as tmp:
            for n, it in enumerate(chosen, 1):
                log(f"올리는 중 {n}/{len(chosen)}: {it['subject']}")
                try:
                    post_one(page, dialogs, it, tmp)
                    posted.append(it)
                except Exception as e:
                    fail += 1
                    log(f"✗ 실패: {it['subject']} - {str(e)[:200]}")
                page.wait_for_timeout(1000)
        log("정말 올라갔는지 확인하는 중입니다...")
        ok = 0
        for pc in {i["pageCode"] for i in posted}:
            before = {x["num"] for x in boards[pc][1]}
            fresh = [x for x in scan_board(page, pc, days, vids)[1] if x["num"] not in before]
            need = []
            for it in (i for i in posted if i["pageCode"] == pc):
                x = next((x for x in fresh if x["vid"] == it["vid"]), None) or next(
                    (x for x in fresh if not x["vid"] and x["date"] == it["date"] and same_title(it, x)), None)
                if not x:
                    fail += 1
                    log(f"? 저장했지만 확인하지 못했습니다. 다시 올리지 말고 홈페이지를 먼저 봐 주세요: {it['subject']}")
                    continue
                ok += 1
                log(f"✓ [{it['board']}] {it['subject']}")
                if x.get("has") is False or x.get("broken"):
                    need.append((it["board"], pc, dict(x, vod="https://www.youtube.com/embed/" + it["vid"])))
            if need:
                core.fill_thumbs(page, need)
        return ok, fail


# 이미 올린 글의 수정 화면을 열어 빈칸(설교자·본문·사진)만 채운다. 내용이 제대로 안 열리면 저장하지 않는다.
JS_REPAIR = r"""
async ([pc, num, it, photo, save]) => {
  const sleep = ms => new Promise(r => setTimeout(r, ms)), norm = s => (s || '').replace(/[^0-9A-Za-z가-힣]/g, '');
  const f = document.createElement('iframe');
  f.style.cssText = 'position:fixed;left:-3000px;top:0;width:1200px;height:900px';
  document.body.appendChild(f);
  try {
    const first = new Promise(r => f.onload = r);
    f.src = `/core/admin/vod/write.php?page=1&num=${num}&pageCode=${pc}`;
    await first;
    const w = f.contentWindow, d = f.contentDocument, ed = () => w.CKEDITOR && w.CKEDITOR.instances.boardContent;
    for (let i = 0; i < 75; i++) { if (ed() && ed().status === 'ready') break; await sleep(200); }
    await sleep(500);
    const F = d.Write_Form; if (!F) return {err: '수정 화면을 불러오지 못함'};
    const vf = [...F.elements].find(e => /^vodFile_\d+$/.test(e.name));
    const body = ed() ? ed().getData().replace(/<[^>]+>|&nbsp;|\s/g, '').length : 0;
    const info = {title: F.subject.value, day: [F.year, F.month, F.day].map(s => String(s.value).padStart(2, '0')).join('-'),
                  preacher: F.preacher ? F.preacher.value : null, word: F.word ? F.word.value : null, video: vf ? vf.value : null, body};
    if (norm(info.title) !== norm(it.title)) return {err: '수정 화면의 제목이 다르거나 비어 있음', info};
    if (info.day !== it.date) return {err: '수정 화면의 날짜가 다름', info};
    if (it.verses && !body) return {err: '수정 화면의 본문 내용이 비어 있음', info};
    if (!vf || !vf.value.includes(it.vid)) return {err: '수정 화면의 영상 주소가 다르거나 비어 있음', info};
    if (!save) return {ok: true, info};
    if (F.preacher && !F.preacher.value.trim()) F.preacher.value = it.preacher;
    if (F.word && !F.word.value.trim()) F.word.value = it.word;
    if (photo) {
      const bin = atob(photo), u = Uint8Array.from(bin, c => c.charCodeAt(0)), dt = new DataTransfer();
      if (!F.thumbnail) return {err: '사진 칸 없음', info};
      dt.items.add(new File([u], it.vid + '.jpg', {type: 'image/jpeg'})); F.thumbnail.files = dt.files;
    }
    let alerted = null; w.alert = m => { alerted = m; }; w.confirm = () => true;
    const nav = new Promise(r => f.onload = r);
    w.checkValue();
    const done = await Promise.race([nav.then(() => true), sleep(30000).then(() => false)]);
    return alerted ? {err: '경고창: ' + alerted, info} : done ? {ok: true, info} : {err: '응답 없음(30초)', info};
  } finally { f.remove(); }
}"""


def public_rows(pc, pages):
    """공개 게시판 목록에서 글 번호·날짜·제목·설교자·사진 유무를 읽는다."""
    clean = lambda h: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h).replace("&nbsp;", " ")).strip()
    rows = {}
    for p in range(1, pages + 1):
        r = requests.get(f"{PUBLIC}/main/sub.html?pageCode={pc}&page={p}", timeout=20, headers={"Cache-Control": "no-cache"})
        r.encoding = "utf-8"
        for b in re.findall(r'(?s)<p class="number">\d+</p>(.*?<p class="date">[\d.]+</p>)', r.text):
            num = re.search(r"num=(\d+)", b)
            subj = re.search(r'(?s)<p class="subject".*?</p>', b)
            person = re.search(r'(?s)<p class="person">(.*?)</p>', b)
            if num and subj:
                rows[num.group(1)] = {"num": num.group(1), "date": re.search(r'class="date">([\d.]+)</p>', b).group(1).replace(".", "-"),
                                      "text": clean(re.sub(r"(?s)<i[ >].*?</i>", "", subj.group(0))),
                                      "preacher": clean(person.group(1)) if person else "", "photo": f"/{num.group(1)}_thum" in b}
    return list(rows.values())


def find_blanks(items):
    """유튜브 영상과 짝이 맞는 글 가운데 설교자나 사진이 빠진 글"""
    out, pages = [], {}
    for it in items:
        pc = it["pageCode"]
        if pc not in pages:
            pages[pc] = public_rows(pc, 9 if pc == 14 else 3)
        same = [x for x in pages[pc] if x["date"] == it["date"] and core.norm_title(x["text"]) == core.norm_title(it["subject"])]
        if len(same) != 1:
            continue
        need = [n for n, on in (("설교자", not same[0]["preacher"] and it["use_verses"] and it["preacher_from_desc"]), ("사진", not same[0]["photo"])) if on]
        if need:
            out.append((it, same[0], need))
    return out


def run_repair(uid, pw, days, log, save):
    """빠진 설교자와 사진을 채운다. save=False 면 고치지 않고 점검만 한다. (고친 수, 못 고친 수)"""
    blanks = find_blanks(collect(core.load_cfg(), days))
    log(f"빠진 것이 있는 글 {len(blanks)}개")
    ok = fail = 0
    if not blanks:
        return ok, fail
    with admin_page(uid, pw, log, lambda: None) as (page, _dialogs), tempfile.TemporaryDirectory(prefix="thumb_") as tmp:
        for it, row, need in blanks:
            label = f"[{it['board']}] {it['date']} {it['subject']} ({'·'.join(need)}{' ' + it['preacher'] if '설교자' in need else ''})"
            try:
                photo = core.thumb_file(it["vid"], tmp) if "사진" in need else None
                if "사진" in need and not photo:
                    raise RuntimeError("유튜브 썸네일을 받지 못함")
                core.open_list(page, it["pageCode"])
                res = page.evaluate(JS_REPAIR, [it["pageCode"], row["num"], dict(title=row["text"], date=it["date"], vid=it["vid"], preacher=it["preacher"],
                                                word=it["word"], verses=it["use_verses"]), base64.b64encode(photo.read_bytes()).decode() if photo else "", save])
                if res.get("err"):
                    raise RuntimeError(f"{res['err']} {json.dumps(res.get('info') or {}, ensure_ascii=False)}")
                ok += 1
                log(("✓ 채움: " if save else "고칠 수 있음: ") + label)
            except Exception as e:
                fail += 1
                log(f"✗ 그대로 둠: {label} - {str(e)[:300]}")
    if save and ok:
        left = len(find_blanks([b[0] for b in blanks]))
        log(f"홈페이지에서 다시 확인: 아직 빠진 글 {left}개")
    return ok, fail


def run_cleanup(uid, pw, days, log, confirm, on_login=lambda: None):
    """날짜와 제목이 똑같이 두 번 올라간 글을 찾아, 확인을 받은 뒤 나중에 올린 쪽만 지운다. (지운 수, 못 지운 수)"""
    cfg = core.load_cfg()
    boards = [(s.split(":", 1)[1], int(cfg[s]["pageCode"])) for s in cfg.sections() if s.startswith("게시판:")]
    with admin_page(uid, pw, log, on_login) as (page, _dialogs):
        log("두 번 올라간 글을 찾는 중입니다...")
        drop = [(name, pc, x, f"{x['date']} {x.get('subject') or x['text']}") for name, pc in boards
                for x in find_doubles(scan_board(page, pc, days)[1])]
        if not drop:
            log("두 번 올라간 글이 없습니다.")
            return 0, 0
        for name, _pc, _x, label in drop:
            log(f"중복: [{name}] {label}")
        if not confirm([f"[{name}] {label}" for name, _pc, _x, label in drop]):
            log("지우지 않았습니다.")
            return 0, 0
        core.delete_posts(page, drop)
        left = 0
        for pc in {d[1] for d in drop}:
            still = {x["num"] for x in scan_board(page, pc, days)[1]}
            left += sum(1 for d in drop if d[1] == pc and d[2]["num"] in still)
        return len(drop) - left, left


# ---------------------------------------------------------------- 창
class App:
    def __init__(self, root):
        import tkinter as tk
        from tkinter import ttk
        self.root, self.q, self.choice = root, queue.Queue(), queue.Queue()
        self.items, self.picked, self.waiting = [], set(), False
        root.title("군산남성교회 홈페이지 올리기")
        root.geometry("980x660")
        root.minsize(760, 520)
        root.option_add("*Font", ("맑은 고딕", 11))
        st = ttk.Style()
        st.configure(".", font=("맑은 고딕", 11))
        st.configure("Treeview", rowheight=30)

        top = ttk.Frame(root, padding=14)
        top.pack(fill="x")
        uid, pw = load_account()
        self.uid, self.pw = tk.StringVar(value=uid), tk.StringVar(value=pw)
        self.keep, self.days = tk.BooleanVar(value=bool(uid)), tk.IntVar(value=14)
        ttk.Label(top, text="홈페이지 관리자 아이디").grid(row=0, column=0, sticky="w")
        e1 = ttk.Entry(top, textvariable=self.uid, width=20)
        e1.grid(row=0, column=1, padx=8, pady=3)
        ttk.Label(top, text="비밀번호").grid(row=1, column=0, sticky="w")
        e2 = ttk.Entry(top, textvariable=self.pw, width=20, show="●")
        e2.grid(row=1, column=1, padx=8, pady=3)
        e2.bind("<Return>", lambda _e: self.start())
        ttk.Checkbutton(top, text="이 PC에 계정 저장 (여럿이 쓰는 PC에서는 끄세요)", variable=self.keep).grid(
            row=0, column=2, columnspan=3, sticky="w", padx=10)
        ttk.Label(top, text="최근").grid(row=1, column=2, sticky="e", padx=(10, 4))
        ttk.Spinbox(top, from_=1, to=60, textvariable=self.days, width=4, state="readonly").grid(row=1, column=3)
        ttk.Label(top, text="일 영상 확인").grid(row=1, column=4, sticky="w", padx=4)
        self.b_find = ttk.Button(top, text="1. 새 영상 찾기", command=self.start)
        self.b_find.grid(row=0, column=5, rowspan=2, sticky="ns", padx=14)
        (e2 if uid and not pw else e1).focus_set()

        bottom = ttk.Frame(root, padding=(14, 0, 14, 14))
        bottom.pack(side="bottom", fill="x")
        self.logbox = tk.Text(bottom, height=8, state="disabled", wrap="word")
        self.logbox.pack(fill="x", pady=(8, 0))
        bar = ttk.Frame(root, padding=(14, 8))
        bar.pack(side="bottom", fill="x")
        ttk.Label(bar, text="줄을 누르면 선택이 바뀝니다. ☑ 표시한 것만 올라갑니다.").pack(side="left")
        self.b_post = ttk.Button(bar, text="2. 선택한 영상 올리기", command=self.post, state="disabled")
        self.b_post.pack(side="right")
        self.b_clean = ttk.Button(bar, text="중복 글 정리", command=self.clean)
        self.b_clean.pack(side="right", padx=8)

        cols = (("pick", "선택", 50), ("board", "게시판", 90), ("date", "날짜", 100), ("subject", "제목", 290),
                ("word", "본문", 190), ("status", "상태", 180))
        self.tree = ttk.Treeview(root, columns=[c[0] for c in cols], show="headings", selectmode="none")
        for c, t, w in cols:
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="center" if c == "pick" else "w")
        self.tree.pack(fill="both", expand=True, padx=14)
        self.tree.bind("<Button-1>", self.toggle)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.busy = False
        root.after(100, self.pump)

    def log(self, msg):
        self.logbox.configure(state="normal")
        self.logbox.insert("end", msg + "\n")
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def clean(self):
        self.start(clean=True)

    def start(self, clean=False):
        from tkinter import messagebox
        if self.waiting:            # 목록을 보다가 다시 찾기
            self.waiting = False
            self.choice.put([])
            self.b_post.configure(state="disabled")
            self.root.after(300, lambda: self.start(clean))
            return
        if self.busy:
            if str(self.b_find["state"]) == "normal":
                self.root.after(300, lambda: self.start(clean))
            return
        uid, pw = self.uid.get().strip(), self.pw.get()
        if not uid or not pw:
            messagebox.showinfo("계정 입력", "홈페이지 관리자 아이디와 비밀번호를 입력해 주세요.")
            return
        self.busy = True
        self.b_find.configure(state="disabled")
        self.b_clean.configure(state="disabled")
        self.b_post.configure(state="disabled")
        self.tree.delete(*self.tree.get_children())
        self.choice = queue.Queue()
        threading.Thread(target=self.work, args=(uid, pw, self.days.get(), self.keep.get(), self.choice, clean), daemon=True).start()

    def work(self, uid, pw, days, keep, choice, clean):
        put = self.q.put
        remember = lambda: save_account(uid, pw, keep)
        try:
            if clean:
                def confirm(lines):
                    put(("confirm", lines))
                    return choice.get()
                put(("cleaned", run_cleanup(uid, pw, max(days, 30), lambda m: put(("log", m)), confirm, remember)))
                return
            ok, fail = run_session(uid, pw, days, lambda m: put(("log", m)), lambda i: put(("list", i)), choice.get,
                                   on_login=remember)
            put(("done", (ok, fail)))
        except (UserError, SystemExit) as e:
            put(("error", str(e)))
        except Exception as e:
            put(("error", f"{type(e).__name__}: {str(e)[:300]}"))

    def pump(self):
        from tkinter import messagebox
        while not self.q.empty():
            kind, val = self.q.get()
            if kind == "log":
                self.log(val)
            elif kind == "list":
                self.show(val)
            elif kind == "confirm":
                more = f"\n… 외 {len(val) - 20}개" if len(val) > 20 else ""
                self.choice.put(messagebox.askyesno(
                    "중복 글 지우기", f"나중에 올라간 중복 글 {len(val)}개를 지울까요?\n먼저 올린 글은 남습니다. 지우면 되돌릴 수 없습니다.\n\n"
                    + "\n".join(val[:20]) + more, icon="warning", default="no"))
            elif kind == "cleaned":
                self.finish()
                if sum(val):
                    self.log(f"끝났습니다. 지움 {val[0]}개, 못 지움 {val[1]}개")
                    messagebox.showinfo("완료", f"지움 {val[0]}개, 못 지움 {val[1]}개")
            elif kind == "done":
                self.finish()
                if sum(val):
                    self.log(f"끝났습니다. 등록 {val[0]}개, 실패 {val[1]}개")
                    messagebox.showinfo("완료", f"등록 {val[0]}개, 실패 {val[1]}개")
            else:
                self.finish()
                self.log("[중단] " + val)
                messagebox.showerror("중단", val)
        self.root.after(100, self.pump)

    def finish(self):
        self.busy = self.waiting = False
        self.b_find.configure(state="normal")
        self.b_clean.configure(state="normal")
        self.b_post.configure(state="disabled")

    def show(self, items):
        self.items = items
        self.picked = {i for i, it in enumerate(items) if it["checked"]}
        for i, it in enumerate(items):
            self.tree.insert("", "end", iid=str(i), values=("☑" if it["checked"] else "☐", it["board"], it["date"],
                                                          it["subject"], it["word"], it["status"]))
        if items:
            self.waiting = True
            self.b_find.configure(state="normal")
            self.b_clean.configure(state="normal")
            self.b_post.configure(state="normal")
            self.log(f"홈페이지에 없는 영상 {len(items)}개를 찾았습니다. 확인하고 [2. 선택한 영상 올리기]를 눌러 주세요.")
        else:
            self.log("새로 올릴 영상이 없습니다.")

    def toggle(self, e):
        row = self.tree.identify_row(e.y)
        if not row or not self.waiting:
            return
        i = int(row)
        self.picked ^= {i}
        self.tree.set(row, "pick", "☑" if i in self.picked else "☐")

    def post(self):
        from tkinter import messagebox
        chosen = [self.items[i] for i in sorted(self.picked)]
        if not chosen:
            messagebox.showinfo("선택", "올릴 영상을 하나 이상 선택해 주세요.")
            return
        if not messagebox.askyesno("확인", f"선택한 영상 {len(chosen)}개를 홈페이지에 올릴까요?"):
            return
        self.waiting = False
        self.b_find.configure(state="disabled")
        self.b_clean.configure(state="disabled")
        self.b_post.configure(state="disabled")
        self.choice.put(chosen)

    def close(self):
        from tkinter import messagebox
        if self.busy and not self.waiting and not messagebox.askyesno("닫기", "아직 작업 중입니다. 그래도 닫을까요?"):
            return
        self.choice.put([])
        self.root.destroy()


if __name__ == "__main__":
    import tkinter as tk
    root = tk.Tk()
    App(root)
    root.mainloop()
