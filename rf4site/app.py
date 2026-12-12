# app.py — RF4 선호 어종 대시보드 (단일 통합 서버)
# 실행: python app.py   →  수집 스레드 + 웹서버가 한 프로세스에서 동작
# 같은 와이파이의 다른 기기에서 http://<태블릿IP>:8000 으로 접속

import csv
import os
import random
import sqlite3
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, unquote

import uvicorn
from fastapi import FastAPI, Request, Form, Body
from fastapi.responses import RedirectResponse, JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

BASE_DIR = Path(__file__).parent
DB_PATH = Path(os.environ.get("RF4_DB", BASE_DIR / "rf4.db"))
TROPHY_CSV = BASE_DIR / "trophy_weights.csv"
STATIC_DIR = BASE_DIR / "static"
# TWA(플레이스토어 앱) 패키지명 — Bubblewrap 기본값(도메인 역순 + .twa). 앱을 이 이름으로 만들어야
# /.well-known/assetlinks.json이 사이트와 앱을 연결한다(D-61).
TWA_PACKAGE = "com.rf4trends.twa"
COLLECT_INTERVAL_MIN = 10
COLLECT_JITTER_MIN = 1               # 실제 대기는 9~11분 사이 무작위 — 정확히 같은 간격으로 두드리지 않게(D-106)
BLOCK_BACKOFF_MIN = (30, 60, 120)    # 403/429로 막히면 연속 횟수만큼 30분 → 60분 → 2시간(이후 계속 2시간) 쉰다
# /me의 1회성 안내 메시지 쿠키(D-52) — 쿼리 파라미터 반사(임의 문구 주입) 대신 짧게 사는 쿠키로 전달.
FLASH_COOKIE = "rf4_flash"
FLASH_MAX_AGE = 60

import collector
import scoring
import auth
import labels as labels_mod
import maintenance
import i18n
import push


def _load_species_master(conn):
    """어종 원천 마스터. 비어있으면 트로피 기준 CSV에서 시드 (최초 1회 자동)."""
    conn.execute("""CREATE TABLE IF NOT EXISTS species_master (
        species TEXT PRIMARY KEY, trophy_g INTEGER, rare_trophy_g INTEGER,
        added_at TEXT NOT NULL DEFAULT (datetime('now')))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS species_waterbodies (
        species TEXT NOT NULL, waterbody TEXT NOT NULL,
        UNIQUE (species, waterbody))""")
    has = conn.execute("SELECT 1 FROM species_master LIMIT 1").fetchone()
    if has or not TROPHY_CSV.exists():
        return
    with open(TROPHY_CSV, encoding="utf-8-sig") as f:
        rows = [(r["species"],
                 int(r["trophy_g"]) if r["trophy_g"] else None,
                 int(r["rare_trophy_g"]) if r["rare_trophy_g"] else None)
                for r in csv.DictReader(f)]
    conn.executemany(
        "INSERT OR REPLACE INTO species_master (species, trophy_g, rare_trophy_g) VALUES (?, ?, ?)",
        rows)
    conn.commit()
    print(f"[초기화] 트로피 기준 {len(rows)}종 로딩")


def _collect_loop(stop_event):
    """백그라운드 수집 루프 — 10분 주기(9~11분 무작위). 서버와 같은 프로세스에서 상시 구동.
    하루에 한 번(자정 이후 첫 사이클) 7일 초과 데이터를 아카이브하고 정리한다."""
    last_prune_day = None
    # 기동 직후엔 첫 수집(30개 게시판, 수 분)이 끝나야 스토어가 차서, 그동안 화면이 집계 중으로만 보였다.
    # 수집 전에 이미 쌓인 데이터로 한 번 먼저 계산해 둔다. 이 점수는 첫 사이클 푸시 비교엔 쓰지 않는다 —
    # 꺼져 있던 동안의 기록이 첫 수집에 한꺼번에 들어오므로 재시작 직후엔 비교를 건너뛰는 D-61 동작 유지.
    boot = True
    blocks = 0   # 연속으로 403/429에 막힌 사이클 수. 막히지 않은 사이클이 한 번 돌면 0으로(D-106)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        print(f"[점수 사전계산] 기동 시 {scoring.refresh_scores(conn)}종 완료")
    except Exception as e:
        print(f"[점수 사전계산 실패] {e}")
    finally:
        conn.close()
    while not stop_event.is_set():
        conn = sqlite3.connect(DB_PATH, timeout=30)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(collector.SCHEMA)
            print(f"\n===== 수집 시작 {datetime.now():%m-%d %H:%M:%S} =====")
            # 이번 사이클에 새로 들어온 기록을 가려내는 기준(푸시 알림, D-61). first_seen과 같은 UTC·공백 포맷.
            cycle_start = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            try:
                blocks = blocks + 1 if collector.collect(conn) else 0
                unknown = [r[0] for r in conn.execute(
                    "SELECT DISTINCT species FROM catches WHERE species NOT IN (SELECT species FROM species_master)")]
                if unknown:
                    # 게임 패치로 생긴 새 어종은 기준값 없이 바로 등록한다 — 기록은 보이고, 활성도는 기준값을 넣어야 계산된다.
                    conn.executemany("INSERT OR IGNORE INTO species_master (species) VALUES (?)",
                                     [(sp,) for sp in unknown])
                    conn.execute(
                        "INSERT OR IGNORE INTO species_waterbodies (species, waterbody) "
                        f"SELECT DISTINCT species, waterbody FROM catches WHERE species IN ({','.join('?' * len(unknown))})",
                        unknown)
                    conn.commit()
                    print(f"[경고] 새 어종 자동 등록: {', '.join(unknown)} — species_master에 트로피·레어 기준 입력 필요")
            except Exception as e:
                print(f"[수집 실패] {e}")

            # 수집 성공 여부와 무관하게 점수 사전계산은 실행 (D-53, 시간창 롤링 신선도 유지)
            prev_scores = {} if boot else scoring._store   # 활성도 임계값 '넘는 순간' 판정용 직전 사이클 점수(D-61)
            try:
                n = scoring.refresh_scores(conn)
                print(f"[점수 사전계산] {n}종 완료")
            except Exception as e:
                print(f"[점수 사전계산 실패] {e}")

            try:
                sent = push.notify_cycle(conn, cycle_start, prev_scores, scoring._store)
                if sent:
                    print(f"[푸시] {sent}건 전송")
            except Exception as e:
                print(f"[푸시 실패] {e}")
        except Exception as e:
            print(f"[수집 준비 실패] {e}")
        finally:
            conn.close()
            boot = False

        # 하루 1회 아카이브 + 정리 (UTC 날짜가 바뀐 첫 사이클에만).
        # maintenance가 UTC(datetime('now')) 기준으로 정리하므로 판단도 UTC로 통일.
        today = datetime.now(timezone.utc).date()
        if last_prune_day != today:
            try:
                archived, pruned = maintenance.archive_and_prune(DB_PATH)
                if pruned:
                    print(f"[정리] 7일 초과 {pruned}건 아카이브 후 삭제")
                last_prune_day = today
            except Exception as e:
                print(f"[정리 실패] {e}")

        # 9~11분 대기(막혔으면 더 길게)하되, 종료 신호가 오면 즉시 빠져나옴
        if blocks:
            wait_min = BLOCK_BACKOFF_MIN[min(blocks, len(BLOCK_BACKOFF_MIN)) - 1]
            print(f"[차단 대기] 연속 {blocks}회 막힘 — {wait_min}분 쉬고 다시 시도")
        else:
            wait_min = random.uniform(COLLECT_INTERVAL_MIN - COLLECT_JITTER_MIN, COLLECT_INTERVAL_MIN + COLLECT_JITTER_MIN)
        stop_event.wait(wait_min * 60)


@asynccontextmanager
async def lifespan(app):
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.executescript(collector.SCHEMA)
    _load_species_master(conn)
    push.init_db(conn)
    conn.close()

    stop_event = threading.Event()
    t = threading.Thread(target=_collect_loop, args=(stop_event,), daemon=True)
    t.start()
    print(f"[수집기] 백그라운드 시작 — {COLLECT_INTERVAL_MIN}분 주기")
    yield
    stop_event.set()


app = FastAPI(title="RF4 선호 어종 대시보드", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"), context_processors=[i18n.context])


def fish_icon(species):
    """어종 아이콘 주소(D-65). 아직 못 받은 어종은 None — 화면은 아이콘 없이 그린다."""
    if (collector.ICON_DIR / f"{species}.png").is_file():
        return f"/fish/{quote(species)}.png"
    return None


templates.env.globals["fish_icon"] = fish_icon
templates.env.globals["score_stamp"] = lambda: scoring.stamp
# tojson 필터가 한글을 \uXXXX로 이스케이프하지 않고 그대로 출력하도록 (HTML 가독성)
templates.env.policies["json.dumps_kwargs"] = {"ensure_ascii": False, "sort_keys": True}


def db():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    auth.init_db(conn)
    labels_mod.init_db(conn)
    push.init_db(conn)
    return conn


def get_favorites(conn, user_id):
    return [r[0] for r in conn.execute(
        "SELECT species FROM favorites WHERE user_id = ? ORDER BY species",
        (user_id,))]


def last_collected(conn):
    row = conn.execute("SELECT MAX(first_seen) FROM catches").fetchone()
    if not (row and row[0]):
        return None
    # first_seen은 UTC 저장 → 헤더엔 KST로 표시
    return scoring._to_kst_str(row[0])


def norm_window(w):
    return w if w in scoring.WINDOWS else "today"


WINDOW_COOKIE = "rf4_window"


def pick_window(request, w):
    """주소에 window가 없으면 마지막에 고른 시간창(쿠키)을 쓴다(D-73)."""
    return norm_window(w or request.cookies.get(WINDOW_COOKIE))


@app.middleware("http")
async def remember_window(request: Request, call_next):
    """?window=로 들어온 GET이면 그 값을 쿠키에 남긴다(D-73) — 앱을 다시 열거나 주소에 window가 없는 화면을 거쳐도 유지."""
    resp = await call_next(request)
    w = request.query_params.get("window")
    if request.method == "GET" and w in scoring.WINDOWS and request.cookies.get(WINDOW_COOKIE) != w:
        resp.set_cookie(WINDOW_COOKIE, w, max_age=365 * 24 * 60 * 60,
                        httponly=True, secure=auth.COOKIE_SECURE, samesite="lax")
    return resp


def require_login(conn, request):
    """로그인 사용자 (uid, username) 반환, 없으면 None."""
    return auth.current_user(conn, request)


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(STATIC_DIR / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    # 서비스워커는 자기 경로의 디렉터리까지만 맡으므로 사이트 전체를 위해 루트에서 서빙한다(D-61).
    return FileResponse(STATIC_DIR / "sw.js", media_type="text/javascript")


@app.get("/api/stamp")
def score_stamp():
    """열린 화면이 1분마다 묻는 값(D-89) — 메모리 값 하나라 DB를 안 건드린다."""
    return JSONResponse({"stamp": scoring.stamp}, headers={"Cache-Control": "no-store"})


@app.get("/fish/{name}.png")
def fish_icon_file(name: str):
    path = collector.ICON_DIR / f"{name}.png"
    if path.parent != collector.ICON_DIR or not path.is_file():
        return JSONResponse({"error": "not found"}, status_code=404)
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "public, max-age=604800"})


@app.get("/.well-known/assetlinks.json")
def assetlinks():
    """TWA 앱이 주소창 없이 사이트를 띄우려면 앱 서명 인증서 지문을 여기 공개해야 한다(D-61).
    RF4_TWA_SHA256: 쉼표로 구분한 SHA-256 지문(플레이 콘솔 '앱 무결성'의 앱 서명 키 + 직접 빌드 테스트용 키)."""
    fingerprints = [f.strip() for f in os.environ.get("RF4_TWA_SHA256", "").split(",") if f.strip()]
    return JSONResponse([{
        "relation": ["delegate_permission/common.handle_all_urls"],
        "target": {"namespace": "android_app", "package_name": TWA_PACKAGE,
                   "sha256_cert_fingerprints": fingerprints},
    }])


@app.post("/language")
def set_language(request: Request, language: str = Form(...), next: str = Form("/")):
    if language not in i18n.LANGUAGES:
        return JSONResponse({"ok": False}, status_code=400)
    # 브라우저가 외부 주소로 해석할 수 있는 경로는 루트로 돌린다.
    decoded = unquote(next)
    if (not decoded.startswith("/") or decoded.startswith("//") or
            "\\" in decoded or any(ord(c) < 32 for c in decoded)):
        next = "/"
    resp = RedirectResponse(next, status_code=303)
    resp.set_cookie(i18n.COOKIE_NAME, language, max_age=365 * 24 * 60 * 60,
                    httponly=True, secure=auth.COOKIE_SECURE, samesite="lax")
    return resp


def _panel_context(conn, uid, window):
    """순위 패널 데이터(리더보드·즐겨찾기 TOP·최다 제보·지금 뜨는 어종).
    대시보드와 모바일 순위 탭(/ranks)이 함께 쓴다. uid가 None이면 비로그인."""
    since = scoring.week_start_utc().strftime("%Y-%m-%d %H:%M:%S")
    ranking = labels_mod.weekly_ranking(conn, since, auth.ADMIN_USERNAME)
    leaderboard = [
        {"rank": i + 1, "name": r["nickname"], "count": r["count"], "is_me": r["user_id"] == uid}
        for i, r in enumerate(ranking[:10])
    ]
    my_count = labels_mod.my_activity(conn, uid, since) if uid else 0
    my_rank_num = next((i + 1 for i, r in enumerate(ranking) if r["user_id"] == uid), None)
    my_in_top = any(row["is_me"] for row in leaderboard)
    my_rank = {"count": my_count, "rank": my_rank_num} if (my_count > 0 and not my_in_top) else None

    fav_top = [{"species": r[0], "count": r[1]} for r in conn.execute(
        "SELECT species, COUNT(*) FROM favorites GROUP BY species ORDER BY COUNT(*) DESC, species ASC LIMIT 5")]
    reported_top = labels_mod.top_reported_species(conn, since, auth.ADMIN_USERNAME, 5)
    active_top = scoring.top_active(window, 5)
    # 비로그인은 닉네임 안내 대상이 아니므로 True로 둬서 안내를 숨긴다.
    has_nickname = bool(auth.get_profile(conn, uid)["nickname"]) if uid else True

    return {
        "leaderboard": leaderboard,
        "my_rank": my_rank,
        "fav_top": fav_top,
        "reported_top": reported_top,
        "active_top": active_top,
        "has_nickname": has_nickname,
    }


@app.get("/")
def dashboard(request: Request, window: str | None = None):
    window = pick_window(request, window)
    conn = db()
    try:
        # 비로그인 방문자도 구경 가능(D-58) — 선호 대신 전 어종 카드를 보여준다(D-59).
        user = require_login(conn, request)
        uid, username = user if user else (None, None)
        favorites = get_favorites(conn, uid) if user else []
        if user and not favorites:
            return RedirectResponse(f"/onboarding?window={window}")
        has_data = conn.execute("SELECT 1 FROM catches LIMIT 1").fetchone()
        if not has_data:
            cards = []
        else:
            # 로그인 사용자도 전 어종을 받고, '내 어종/전체' 전환은 화면에서 거른다(D-71)
            cards = scoring.all_cards(window, conn, favorites)

        return templates.TemplateResponse(request, "dashboard.html", {
            "cards": cards,
            "window": window,
            "has_data": bool(has_data),
            "last_collected": last_collected(conn),
            "username": username,
            "favorites": set(favorites),
            "scores_ready": bool(scoring._store),
            "show_tour": auth.tour_pending(conn, uid) if user else request.cookies.get("rf4_tour") != "1",   # 첫 홈 방문 소개(D-110) — 회원은 DB, 비로그인은 쿠키
            "tour_bake": os.environ.get("RF4_TOUR_BAKE") == "1",   # 소개 이미지 굽기용 화면(tools/tour_bake.js)
            **_panel_context(conn, uid, window),
        })
    finally:
        conn.close()


@app.get("/ranks")
def ranks_page(request: Request, window: str | None = None):
    """모바일 순위 탭 — PC 대시보드 아래쪽 패널들을 한 화면에 모은다."""
    window = pick_window(request, window)
    conn = db()
    try:
        user = require_login(conn, request)
        uid, username = user if user else (None, None)
        return templates.TemplateResponse(request, "ranks.html", {
            "window": window,
            "last_collected": last_collected(conn),
            "username": username,
            **_panel_context(conn, uid, window),
        })
    finally:
        conn.close()


@app.get("/translate")
def translate_page(request: Request, window: str | None = None):
    """밑밥 조합 스크린샷 번역 — OCR·매칭은 브라우저(static/groundbait.js)가 한다."""
    window = pick_window(request, window)
    conn = db()
    try:
        user = require_login(conn, request)
        return templates.TemplateResponse(request, "translate.html", {
            "window": window,
            "last_collected": last_collected(conn),
            "username": user[1] if user else None,
        })
    finally:
        conn.close()


@app.get("/onboarding")
def onboarding(request: Request, window: str | None = None, mode: str | None = None):
    conn = db()
    try:
        # 비로그인도 어종 목록은 볼 수 있다(D-58). 별표를 누르면 로그인으로 보낸다.
        user = require_login(conn, request)
        uid, username = user if user else (None, None)
        favorites = set(get_favorites(conn, uid)) if user else set()
        species = [r[0] for r in conn.execute(
            "SELECT species FROM species_master ORDER BY species")]
        return templates.TemplateResponse(request, "onboarding.html", {
            "species": species,
            "favorites": favorites,
            "window": pick_window(request, window),
            "first_visit": bool(user) and len(favorites) == 0,
            "username": username,
            "alert_rows": _alert_rows(conn, uid) if user and push.enabled() else None,   # 알림 모드(D-83)
            "alert_default": push.get_prefs(conn, uid)[1] if user else push.DEFAULT_THRESHOLD,   # D-107
            "mode": mode,
        })
    finally:
        conn.close()


@app.get("/species/{name}")
def species_page(request: Request, name: str, window: str | None = None):
    window = pick_window(request, window)
    conn = db()
    try:
        # 비로그인도 상세는 볼 수 있다(D-58). 즐겨찾기 버튼은 로그인으로 보내고, 라벨 패널은 숨긴다.
        user = require_login(conn, request)
        uid, username = user if user else (None, None)
        exists = conn.execute(
            "SELECT 1 FROM species_master WHERE species = ?", (name,)).fetchone()
        if not exists:
            return RedirectResponse(f"/?window={window}")
        detail = scoring.species_detail(conn, name, window)
        is_favorite = conn.execute(
            "SELECT 1 FROM favorites WHERE user_id = ? AND species = ?",
            (uid, name)).fetchone()
        alert = conn.execute(
            "SELECT rare, threshold, trophy FROM alert_settings WHERE user_id = ? AND species = ?",
            (uid, name)).fetchone()
        return templates.TemplateResponse(request, "species.html", {
            "d": detail,
            "detail_names": i18n.detail_names(detail, i18n.language(request)),
            "name": name,
            "window": window,
            "is_favorite": bool(is_favorite),
            # 알림 설정 패널(D-61) — 로그인 + 서버에 VAPID 키가 있을 때만. D-63부터 즐겨찾기가 아니어도 켤 수 있다.
            "push_enabled": bool(user) and push.enabled(),
            "alert_rare": bool(alert and alert[0]),
            "alert_threshold": alert[1] if alert else None,
            "alert_trophy": bool(alert and alert[2]),
            "alert_default": push.get_prefs(conn, uid)[1] if user else push.DEFAULT_THRESHOLD,   # D-107
            "last_collected": last_collected(conn),
            "username": username,
            # 라벨 버튼 노출 여부. 현재는 모든 로그인 유저 허용(비로그인은 숨김).
            # admin 전용으로 좁히려면 아래에서 'or not auth.is_admin(username)'만 지우면 됨.
            "can_label": bool(user) and (auth.is_admin(username) or not auth.is_admin(username)),
            "is_admin": bool(user) and auth.is_admin(username),   # 트로피·레어 기준 입력(D-92)
        })
    finally:
        conn.close()


@app.post("/api/tour-seen")
def tour_seen(request: Request):
    """첫 방문 소개(D-110)를 닫거나 끝까지 봤음 — 다시 띄우지 않는다."""
    conn = db()
    try:
        user = require_login(conn, request)
        if not user:
            return JSONResponse({"ok": False}, status_code=401)
        auth.mark_tour_seen(conn, user[0])
        return JSONResponse({"ok": True})
    finally:
        conn.close()


@app.post("/api/favorites/{name}")
def add_favorite(request: Request, name: str):
    conn = db()
    try:
        user = require_login(conn, request)
        if not user:
            return JSONResponse({"ok": False, "error": i18n.translate("로그인 필요", i18n.language(request))}, status_code=401)
        conn.execute("INSERT OR IGNORE INTO favorites (user_id, species) VALUES (?, ?)",
                     (user[0], name))
        conn.commit()
        return JSONResponse({"ok": True, "favorite": True})
    finally:
        conn.close()


@app.delete("/api/favorites/{name}")
def remove_favorite(request: Request, name: str):
    conn = db()
    try:
        user = require_login(conn, request)
        if not user:
            return JSONResponse({"ok": False, "error": i18n.translate("로그인 필요", i18n.language(request))}, status_code=401)
        conn.execute("DELETE FROM favorites WHERE user_id = ? AND species = ?",
                     (user[0], name))
        conn.commit()
        return JSONResponse({"ok": True, "favorite": False})
    finally:
        conn.close()


@app.post("/api/push/subscription")
def push_subscribe(request: Request, sub: dict = Body(...)):
    """이 기기의 푸시 구독 저장(D-61). sub는 브라우저 PushSubscription.toJSON() 그대로."""
    conn = db()
    try:
        user = require_login(conn, request)
        if not user:
            return JSONResponse({"ok": False, "error": i18n.translate("로그인 필요", i18n.language(request))}, status_code=401)
        endpoint = sub.get("endpoint", "")
        keys = sub.get("keys") or {}
        # 서버가 이 주소로 POST를 보내므로 https 푸시 서비스 주소만 받는다.
        if not (endpoint.startswith("https://") and keys.get("p256dh") and keys.get("auth")):
            return JSONResponse({"ok": False}, status_code=400)
        conn.execute(
            """INSERT INTO push_subscriptions (endpoint, user_id, p256dh, auth, lang) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(endpoint) DO UPDATE SET user_id = excluded.user_id, p256dh = excluded.p256dh,
               auth = excluded.auth, lang = excluded.lang""",
            (endpoint, user[0], keys["p256dh"], keys["auth"], i18n.language(request)))
        conn.commit()
        return JSONResponse({"ok": True})
    finally:
        conn.close()


@app.delete("/api/push/subscription")
def push_unsubscribe(request: Request, sub: dict = Body(...)):
    conn = db()
    try:
        user = require_login(conn, request)
        if not user:
            return JSONResponse({"ok": False, "error": i18n.translate("로그인 필요", i18n.language(request))}, status_code=401)
        conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ? AND user_id = ?",
                     (sub.get("endpoint", ""), user[0]))
        conn.commit()
        return JSONResponse({"ok": True})
    finally:
        conn.close()


@app.post("/api/alerts/{name}")
def set_alert(request: Request, name: str, setting: dict = Body(...)):
    """어종별 알림 설정(D-61, 트로피 D-63). setting: {trophy: bool, rare: bool, threshold: 1~100 숫자 또는 null(끔)}."""
    conn = db()
    try:
        user = require_login(conn, request)
        if not user:
            return JSONResponse({"ok": False, "error": i18n.translate("로그인 필요", i18n.language(request))}, status_code=401)
        threshold = setting.get("threshold")
        if threshold is not None and not (isinstance(threshold, (int, float)) and 1 <= threshold <= 100):
            return JSONResponse({"ok": False, "error": i18n.translate("활성도 기준은 1~100 사이로 입력해 주세요.", i18n.language(request))}, status_code=400)
        conn.execute(
            """INSERT INTO alert_settings (user_id, species, rare, trophy, threshold) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(user_id, species) DO UPDATE SET rare = excluded.rare, trophy = excluded.trophy,
               threshold = excluded.threshold""",
            (user[0], name, 1 if setting.get("rare") else 0, 1 if setting.get("trophy") else 0, threshold))
        conn.commit()
        return JSONResponse({"ok": True})
    finally:
        conn.close()


@app.post("/api/alert-prefs")
def set_alert_prefs(request: Request, prefs: dict = Body(...)):
    """활성도 알림 시간창·기본 기준점수(D-107). prefs: {window: '6h'|'today'} 또는 {threshold: 1~100} — 보낸 것만 바꾼다."""
    conn = db()
    try:
        user = require_login(conn, request)
        if not user:
            return JSONResponse({"ok": False, "error": i18n.translate("로그인 필요", i18n.language(request))}, status_code=401)
        window, threshold = push.get_prefs(conn, user[0])
        window = prefs.get("window", window)
        threshold = prefs.get("threshold", threshold)
        if window not in scoring.WINDOWS:
            return JSONResponse({"ok": False}, status_code=400)
        if not (isinstance(threshold, (int, float)) and 1 <= threshold <= 100):
            return JSONResponse({"ok": False, "error": i18n.translate("활성도 기준은 1~100 사이로 입력해 주세요.", i18n.language(request))}, status_code=400)
        conn.execute("INSERT OR REPLACE INTO alert_prefs (user_id, window, threshold) VALUES (?, ?, ?)",
                     (user[0], window, threshold))
        conn.commit()
        return JSONResponse({"ok": True})
    finally:
        conn.close()


@app.post("/api/thresholds/{name}")
def set_thresholds(request: Request, name: str, th: dict = Body(...)):
    """어종 트로피·레어 기준 입력(D-92, admin 전용). th: {trophy_g, rare_g} — 양의 정수(그램) 또는 null(비움).
    저장 후 그 어종 점수만 바로 다시 계산한다."""
    conn = db()
    try:
        user = require_login(conn, request)
        if not (user and auth.is_admin(user[1])):
            return JSONResponse({"ok": False}, status_code=403)
        vals = [th.get("trophy_g"), th.get("rare_g")]
        if not all(v is None or (isinstance(v, int) and v > 0) for v in vals):
            return JSONResponse({"ok": False}, status_code=400)
        cur = conn.execute("UPDATE species_master SET trophy_g = ?, rare_trophy_g = ? WHERE species = ?", (*vals, name))
        if not cur.rowcount:
            return JSONResponse({"ok": False}, status_code=404)
        conn.commit()
        scoring.refresh_species(conn, name)
        return JSONResponse({"ok": True})
    finally:
        conn.close()


@app.post("/api/alert-bulk")
def set_alert_bulk(request: Request, req: dict = Body(...)):
    """여러 어종의 알림 하나를 한꺼번에 켜고 끈다(D-63). req: {species: [...], kind: trophy|rare|threshold, on: bool,
    threshold: 1~100(kind가 threshold이고 on일 때), overwrite: bool}. 활성도를 켤 때 이미 켜진 어종은 원래 기준점수를 둔다.
    overwrite면 이미 켜진 어종도 이 점수로 바꾼다(기준점수 칸의 '확인')."""
    conn = db()
    try:
        user = require_login(conn, request)
        if not user:
            return JSONResponse({"ok": False, "error": i18n.translate("로그인 필요", i18n.language(request))}, status_code=401)
        kind, on, names = req.get("kind"), bool(req.get("on")), req.get("species") or []
        threshold = req.get("threshold")
        if kind not in ("trophy", "rare", "threshold") or not isinstance(names, list):
            return JSONResponse({"ok": False}, status_code=400)
        if kind == "threshold" and on and not (isinstance(threshold, (int, float)) and 1 <= threshold <= 100):
            return JSONResponse({"ok": False, "error": i18n.translate("활성도 기준은 1~100 사이로 입력해 주세요.", i18n.language(request))}, status_code=400)
        if kind == "threshold":
            sql = (("UPDATE alert_settings SET threshold = ? WHERE user_id = ? AND species = ?" if req.get("overwrite")
                    else "UPDATE alert_settings SET threshold = COALESCE(threshold, ?) WHERE user_id = ? AND species = ?")
                   if on else "UPDATE alert_settings SET threshold = NULL WHERE user_id = ? AND species = ?")
            args = (threshold,) if on else ()
        else:
            sql = f"UPDATE alert_settings SET {kind} = ? WHERE user_id = ? AND species = ?"
            args = (1 if on else 0,)
        known = {r[0] for r in conn.execute("SELECT species FROM species_master")}
        for name in names:
            if name not in known:
                continue
            conn.execute("INSERT OR IGNORE INTO alert_settings (user_id, species) VALUES (?, ?)", (user[0], name))
            conn.execute(sql, args + (user[0], name))
        conn.commit()
        return JSONResponse({"ok": True})
    finally:
        conn.close()


@app.get("/login")
def login_page(request: Request, error: str = "", mode: str = "login"):
    return templates.TemplateResponse(request, "login.html", {
        "error": error, "mode": mode,
    })


@app.post("/login")
def login_submit(request: Request,
                 username: str = Form(...), password: str = Form(...)):
    conn = db()
    try:
        uid = auth.verify_user(conn, username.strip(), password)
        if not uid:
            return templates.TemplateResponse(request, "login.html", {
                "error": "아이디 또는 비밀번호가 올바르지 않습니다.",
                "mode": "login", "username": username,
            }, status_code=401)
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie(
            auth.COOKIE_NAME, auth.session_token_for(conn, uid),
            max_age=auth.SESSION_MAX_AGE, httponly=True, samesite="lax",
            secure=auth.COOKIE_SECURE)
        return resp
    finally:
        conn.close()


@app.post("/signup")
def signup_submit(request: Request,
                  username: str = Form(...), password: str = Form(...),
                  nickname: str = Form(...)):
    conn = db()
    try:
        uid, err = auth.create_user(conn, username.strip(), password, nickname.strip())
        if err:
            return templates.TemplateResponse(request, "login.html", {
                "error": err, "mode": "signup", "username": username, "nickname": nickname,
            }, status_code=400)
        resp = RedirectResponse("/onboarding", status_code=303)
        resp.set_cookie(
            auth.COOKIE_NAME, auth.session_token_for(conn, uid),
            max_age=auth.SESSION_MAX_AGE, httponly=True, samesite="lax",
            secure=auth.COOKIE_SECURE)
        return resp
    finally:
        conn.close()


@app.post("/logout")
def logout():
    # 비로그인도 메인을 볼 수 있으므로(D-58) 로그인 화면 대신 메인으로 보낸다(D-60).
    resp = RedirectResponse("/", status_code=303)
    resp.delete_cookie(auth.COOKIE_NAME)
    return resp


def _set_flash(resp, kind, message):
    """/me 리다이렉트 후 보여줄 1회성 안내 메시지를 쿠키에 담는다(D-52).
    kind: 'ok' 또는 'err'."""
    resp.set_cookie(FLASH_COOKIE, f"{kind}:{quote(message)}",
                     max_age=FLASH_MAX_AGE, httponly=True, secure=auth.COOKIE_SECURE)


@app.get("/me")
def me_page(request: Request):
    conn = db()
    try:
        user = require_login(conn, request)
        if not user:
            return RedirectResponse("/login")
        uid, username = user
        profile = auth.get_profile(conn, uid)
        ok, err = "", ""
        flash = request.cookies.get(FLASH_COOKIE)
        if flash and ":" in flash:
            kind, msg = flash.split(":", 1)
            msg = unquote(msg)
            if kind == "ok":
                ok = msg
            elif kind == "err":
                err = msg
        resp = templates.TemplateResponse(request, "me.html", {
            "username": profile["username"],
            "nickname": profile["nickname"],
            "leaderboard_visible": profile["leaderboard_visible"],
            "vapid_public_key": push.public_key(),
            "alert_prefs": push.get_prefs(conn, uid),   # 활성도 알림 6h/24h·기본 기준점수(D-107)
            "ok": ok,
            "err": err,
            "window": pick_window(request, None),
            "last_collected": last_collected(conn),
        })
        if flash:
            resp.delete_cookie(FLASH_COOKIE)
        return resp
    finally:
        conn.close()


def _alert_rows(conn, uid):
    """전 어종의 (species, trophy, rare, threshold, is_favorite). 설정이 없는 어종은 전부 꺼진 상태(D-63)."""
    return conn.execute(
        """SELECT m.species, COALESCE(a.trophy, 0), COALESCE(a.rare, 0), a.threshold, f.species IS NOT NULL
           FROM species_master m
           LEFT JOIN alert_settings a ON a.user_id = ? AND a.species = m.species
           LEFT JOIN favorites f ON f.user_id = ? AND f.species = m.species
           ORDER BY m.species""", (uid, uid)).fetchall()


@app.get("/me/alerts")
def alerts_page(request: Request):
    """어종별 알림 설정(D-63) — 어종 화면의 알림 모드로 옮김(D-83). 예전 링크를 위해 그리로 보낸다."""
    conn = db()
    try:
        if not require_login(conn, request):
            return RedirectResponse("/login")
        if not push.enabled():
            return RedirectResponse("/me")
        return RedirectResponse("/onboarding?mode=alert")
    finally:
        conn.close()


@app.post("/me/nickname")
def me_nickname(request: Request, nickname: str = Form(...)):
    conn = db()
    try:
        user = require_login(conn, request)
        if not user:
            return RedirectResponse("/login")
        ok, err = auth.change_nickname(conn, user[0], nickname.strip())
        resp = RedirectResponse("/me", status_code=303)
        _set_flash(resp, "ok" if ok else "err", "닉네임을 변경했습니다." if ok else err)
        return resp
    finally:
        conn.close()


@app.post("/me/password")
def me_password(request: Request,
                current_password: str = Form(...), new_password: str = Form(...)):
    conn = db()
    try:
        user = require_login(conn, request)
        if not user:
            return RedirectResponse("/login")
        ok, err = auth.change_password(conn, user[0], current_password, new_password)
        resp = RedirectResponse("/me", status_code=303)
        if not ok:
            _set_flash(resp, "err", err)
            return resp
        _set_flash(resp, "ok", "비밀번호를 변경했습니다.")
        # 비번 변경으로 session_version이 올라 기존 쿠키는 무효화된다 — 현재 기기는 새
        # 버전으로 재발급해 로그인을 유지한다(다른 기기의 세션만 풀린다, D-52).
        resp.set_cookie(
            auth.COOKIE_NAME, auth.session_token_for(conn, user[0]),
            max_age=auth.SESSION_MAX_AGE, httponly=True, samesite="lax",
            secure=auth.COOKIE_SECURE)
        return resp
    finally:
        conn.close()


@app.post("/me/delete")
def me_delete(request: Request, password: str = Form(...)):
    """회원 탈퇴(D-68) — 플레이스토어 정책상 계정을 만들 수 있으면 앱·웹에서 삭제할 수 있어야 한다."""
    conn = db()
    try:
        user = require_login(conn, request)
        if not user:
            return RedirectResponse("/login")
        ok, err = auth.delete_user(conn, user[0], password)
        if not ok:
            resp = RedirectResponse("/me", status_code=303)
            _set_flash(resp, "err", err)
            return resp
        resp = RedirectResponse("/", status_code=303)
        resp.delete_cookie(auth.COOKIE_NAME)
        return resp
    finally:
        conn.close()


@app.get("/privacy")
def privacy_page(request: Request):
    """개인정보처리방침(D-68) — 플레이스토어 등록에 공개 주소가 필요하다."""
    return templates.TemplateResponse(request, "privacy.html", {})


@app.post("/me/visibility")
def me_visibility(request: Request, visible: str = Form("0")):
    conn = db()
    try:
        user = require_login(conn, request)
        if not user:
            return RedirectResponse("/login")
        auth.set_leaderboard_visible(conn, user[0], visible in ("1", "on", "true"))
        resp = RedirectResponse("/me", status_code=303)
        _set_flash(resp, "ok", "리더보드 노출 설정을 변경했습니다.")
        return resp
    finally:
        conn.close()


@app.post("/api/label/{name}")
def add_label(request: Request, name: str,
              label: str = Form(...), window: str = Form("today"),
              waterbody: str = Form(...)):
    window = norm_window(window)
    conn = db()
    try:
        user = require_login(conn, request)
        if not user:
            return JSONResponse({"ok": False, "error": i18n.translate("로그인 필요", i18n.language(request))}, status_code=401)
        # 라벨 권한 게이트. 현재는 모든 로그인 유저 허용.
        # admin 여부는 source로 박제해 사후 정제 대비(D-32) — admin 라벨이 golden set.
        # 다시 admin 전용으로 좁히려면 아래 조건에서 'or not is_admin'만 지우면 됨.
        is_admin = auth.is_admin(user[1])
        source = "admin" if is_admin else "user"
        if not (is_admin or not is_admin):
            return JSONResponse({"ok": False, "error": i18n.translate("권한 없음", i18n.language(request))}, status_code=403)
        # 라벨 찍는 시점의 활성도 스냅샷 + 무게 비율 + 리셋 경과시간을 박제 (수역 단위)
        card = scoring.score_species_at(conn, name, window, waterbody)
        if card["n_total"] == 0:
            return JSONResponse({"ok": False, "error": i18n.translate("해당 수역에 기록이 없습니다.", i18n.language(request))}, status_code=400)
        card["window"] = window
        card.update(scoring.ratio_stats(conn, name, window, waterbody))
        card["hours_since_reset"] = scoring.hours_since_reset()
        ok, err = labels_mod.add_label(conn, user[0], name, label, card, source)
        if not ok:
            return JSONResponse({"ok": False, "error": i18n.translate(err, i18n.language(request))}, status_code=400)
        return JSONResponse({"ok": True, "label": label})
    finally:
        conn.close()


if __name__ == "__main__":
    # RF4_SECRET 없이는 기동 거부. 공개된 기본 키로 세션을 서명하면 누구나 쿠키를
    # 위조할 수 있고(특히 admin 세션 → golden set 라벨 오염), 경고만으론 놓치기 쉬움.
    # 테스트(tools/test_*)는 모듈 import만 하므로 이 게이트에 걸리지 않는다.
    if "RF4_SECRET" not in os.environ:
        raise SystemExit(
            "[중단] RF4_SECRET 미설정 — 공개된 기본 키로는 서버를 시작하지 않습니다.\n"
            "       실행 예: RF4_SECRET='<긴 무작위 문자열>' python app.py")
    # host="0.0.0.0" : 같은 와이파이의 다른 기기에서 접속 가능하게
    print("=" * 50)
    print("  RF4 트렌드 시작")
    print("  이 기기에서:   http://localhost:8000")
    print("  다른 기기에서: http://<이 태블릿의 IP>:8000")
    print("  (태블릿 IP 확인: Termux에서  ifconfig  또는 와이파이 설정)")
    print("=" * 50)
    uvicorn.run(app, host="0.0.0.0", port=8000)
