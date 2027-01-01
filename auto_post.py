# -*- coding: utf-8 -*-
"""GitHub에서 사람 없이 실행되는 부분. 새 영상을 찾아 홈페이지에 올리고 결과를 status.json 에 남긴다."""
import datetime as dt, json, os, re, sys
from pathlib import Path

import app
import home_core as core

HERE = Path(__file__).resolve().parent
STATUS = HERE / "status.json"
LIMIT = 8      # 한 번에 이보다 많으면 중복 확인이 잘못됐을 수 있으므로 올리지 않고 사람에게 묻는다
DAYS = 10


def main():
    core.CFG_PATH = HERE / "settings.ini"
    load = core.load_cfg

    def load_cfg():
        cfg = load()
        cfg["유튜브"]["API키"] = os.environ["YOUTUBE_API_KEY"]
        return cfg
    core.load_cfg = load_cfg

    picked = set(re.findall(r"[\w-]{11}", os.environ.get("VIDS", "")))     # 웹앱에서 직접 고른 영상
    found, chosen, logs = [], [], []

    def log(msg):
        print(msg, flush=True)
        if msg[:1] in "✓✗?":
            logs.append(msg)

    def choose():
        if picked:
            chosen.extend(i for i in found if i["vid"] in picked)
        else:
            auto = [i for i in found if i["checked"]]
            if len(auto) > LIMIT:
                for i in auto:
                    i["status"] = f"새 영상이 {LIMIT}개를 넘어 멈춤 - 직접 확인"
            else:
                chosen.extend(auto)
        return chosen

    ok = fail = 0
    error = ""
    try:
        for k in ("YOUTUBE_API_KEY", "ADMIN_ID", "ADMIN_PW"):
            if not os.environ.get(k):
                raise app.UserError(f"GitHub Secrets에 {k} 가 없습니다.")
        ok, fail = app.run_session(os.environ["ADMIN_ID"], os.environ["ADMIN_PW"], DAYS, log, found.extend, choose)
    except (app.UserError, SystemExit) as e:
        error = str(e)
    except Exception as e:
        error = f"{type(e).__name__}: {str(e)[:200]}"
    for k in ("ADMIN_PW", "ADMIN_ID", "YOUTUBE_API_KEY"):
        if os.environ.get(k):
            error = error.replace(os.environ[k], "***")
    done = {i["vid"] for i in chosen}
    old = {}
    try:
        old = json.loads(STATUS.read_text("utf-8"))
    except (OSError, ValueError):
        pass
    now = dt.datetime.now(core.KST).strftime("%Y-%m-%d %H:%M")
    waiting = [{k: i[k] for k in ("vid", "board", "date", "subject", "word", "status")} for i in found if i["vid"] not in done]
    state = {"checked": now, "ok": ok, "fail": fail, "error": error, "logs": logs,
             "waiting": old.get("waiting", []) if error else waiting,
             "history": ([{"at": now, "text": m} for m in logs] + old.get("history", []))[:30]}
    STATUS.write_text(json.dumps(state, ensure_ascii=False, indent=1), "utf-8")
    if error:
        print("[중단]", error)
    return 1 if error or fail else 0


def repair(save):
    core.CFG_PATH = HERE / "settings.ini"
    load = core.load_cfg

    def load_cfg():
        cfg = load()
        cfg["유튜브"]["API키"] = os.environ["YOUTUBE_API_KEY"]
        return cfg
    core.load_cfg = load_cfg
    ok, fail = app.run_repair(os.environ["ADMIN_ID"], os.environ["ADMIN_PW"], 120, lambda m: print(m, flush=True), save)
    print(f"끝: {'채움' if save else '고칠 수 있음'} {ok}개, 안 됨 {fail}개")
    return 1 if fail else 0


if __name__ == "__main__":
    mode = os.environ.get("REPAIR", "")
    sys.exit(repair(mode == "fix") if mode in ("check", "fix") else main())
