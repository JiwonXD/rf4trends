# push.py — 웹 푸시 알림 (D-61)
# 알림을 켠 어종에 ①트로피·레어 트로피가 새로 잡히거나(D-63) ②활성도가 사용자가 정한 점수를 넘으면
# 구독한 기기로 알림을 보낸다. 판정은 10분 수집 사이클 끝(app.py _collect_loop)에서 한 번.
#
# pywebpush를 쓰지 않고 표준(RFC 8291 aes128gcm 암호화 + RFC 8292 VAPID)을 직접 구현한다.
# pywebpush는 aiohttp에 의존해 Termux(ARM)에서 빌드가 까다롭고 cryptography 최신 버전을
# 요구한다 — 여기서는 cryptography + requests(이미 의존)만 쓴다.
#
# VAPID 키는 RF4_VAPID_PRIVATE 환경변수(32바이트 비밀 스칼라의 base64url)로 받는다.
# 미설정이거나 cryptography를 못 불러오면 푸시 기능 전체가 꺼진다(화면의 알림 UI도 숨김).

import base64
import json
import os
import time
from urllib.parse import quote, urlparse

import requests
# cryptography를 못 불러오면 푸시만 끄고 사이트는 그대로 뜬다. Termux에서 pip로 받은 휠이
# 'dlopen failed: cannot locate symbol' 오류로 깨진 적이 있다 — Termux는 pkg install python-cryptography.
try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    CRYPTO_ERROR = None
except ImportError as e:
    CRYPTO_ERROR = e
    print(f"[푸시 꺼짐] cryptography를 불러오지 못함: {e}")

import i18n
import scoring

VAPID_SUBJECT = "mailto:rf4trends@gmail.com"   # 푸시 서비스가 문제 시 연락할 주소(사이트 문의처와 동일)
DEFAULT_WINDOW = "today"   # 활성도 알림이 보는 시간창 — 사용자가 내 정보에서 6h/24h를 고른다(D-107)
DEFAULT_THRESHOLD = 70     # 활성도 알림을 켤 때 처음 채워지는 기준점수 — 사용자가 바꿀 수 있다(D-107)
TTL_SEC = 6 * 60 * 60    # 기기가 꺼져 있으면 6시간까지만 보관 — 그보다 늦은 활성도 알림은 의미 없음

SCHEMA = """
CREATE TABLE IF NOT EXISTS push_subscriptions (
    endpoint   TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL,
    p256dh     TEXT NOT NULL,
    auth       TEXT NOT NULL,
    lang       TEXT NOT NULL DEFAULT 'ko',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS alert_settings (
    user_id   INTEGER NOT NULL,
    species   TEXT NOT NULL,
    rare      INTEGER NOT NULL DEFAULT 0,   -- 1이면 레어 트로피 알림
    trophy    INTEGER NOT NULL DEFAULT 0,   -- 1이면 트로피(레어 포함) 알림 (D-63)
    threshold REAL,                         -- NULL이면 활성도 알림 끔 (1~100)
    PRIMARY KEY (user_id, species)
);
CREATE TABLE IF NOT EXISTS alert_prefs (    -- 사용자별 활성도 알림 설정(D-107). 행이 없으면 기본값
    user_id   INTEGER PRIMARY KEY,
    window    TEXT NOT NULL DEFAULT 'today', -- 'today'(24h) 또는 '6h'
    threshold REAL NOT NULL DEFAULT 70       -- 어종 알림을 켤 때 채워지는 기본 기준점수
);
"""


def init_db(conn):
    conn.executescript(SCHEMA)


def get_prefs(conn, user_id):
    """(window, threshold) — 사용자 활성도 알림 설정. 저장한 적 없으면 기본값(D-107)."""
    row = conn.execute("SELECT window, threshold FROM alert_prefs WHERE user_id = ?", (user_id,)).fetchone()
    return tuple(row) if row else (DEFAULT_WINDOW, DEFAULT_THRESHOLD)


def _b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _b64e(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _vapid_key():
    raw = os.environ.get("RF4_VAPID_PRIVATE")
    if not raw or CRYPTO_ERROR:
        return None
    return ec.derive_private_key(int.from_bytes(_b64d(raw), "big"), ec.SECP256R1())


def _raw_public(key):
    return key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def enabled():
    return "RF4_VAPID_PRIVATE" in os.environ and CRYPTO_ERROR is None


def public_key():
    """브라우저 pushManager.subscribe의 applicationServerKey (base64url). 꺼져 있으면 None."""
    key = _vapid_key()
    return _b64e(_raw_public(key)) if key else None


def _hkdf(salt, ikm, info, length):
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


def encrypt(payload, p256dh, auth):
    """RFC 8291 aes128gcm — 구독 키(p256dh·auth)로 payload(bytes)를 암호화한 요청 본문."""
    ua_public = _b64d(p256dh)
    as_key = ec.generate_private_key(ec.SECP256R1())
    as_public = _raw_public(as_key)
    shared = as_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(
        ec.SECP256R1(), ua_public))
    ikm = _hkdf(_b64d(auth), shared, b"WebPush: info\x00" + ua_public + as_public, 32)
    salt = os.urandom(16)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    ciphertext = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    return salt + (4096).to_bytes(4, "big") + bytes([len(as_public)]) + as_public + ciphertext


def _vapid_header(endpoint, key):
    """RFC 8292 — 푸시 서비스에 보낼 Authorization 헤더 (ES256 JWT)."""
    url = urlparse(endpoint)
    header = _b64e(json.dumps({"typ": "JWT", "alg": "ES256"}).encode())
    claims = _b64e(json.dumps({"aud": f"{url.scheme}://{url.netloc}",
                               "exp": int(time.time()) + 12 * 60 * 60,
                               "sub": VAPID_SUBJECT}).encode())
    signing_input = f"{header}.{claims}".encode()
    r, s = decode_dss_signature(key.sign(signing_input, ec.ECDSA(hashes.SHA256())))
    jwt = f"{header}.{claims}.{_b64e(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
    return f"vapid t={jwt}, k={_b64e(_raw_public(key))}"


def send_to_user(conn, user_id, make_message):
    """user_id의 모든 구독 기기로 알림 전송. make_message(lang) → {title, body, url, tag}.
    푸시 서비스가 404/410(구독 만료·해제)을 돌려주면 그 구독을 지운다. 보낸 기기 수 반환."""
    key = _vapid_key()
    subs = conn.execute(
        "SELECT endpoint, p256dh, auth, lang FROM push_subscriptions WHERE user_id = ?",
        (user_id,)).fetchall()
    sent = 0
    for endpoint, p256dh, auth, lang in subs:
        body = encrypt(json.dumps(make_message(lang), ensure_ascii=False).encode(), p256dh, auth)
        try:
            resp = requests.post(endpoint, data=body, timeout=10, headers={
                "Authorization": _vapid_header(endpoint, key),
                "Content-Encoding": "aes128gcm",
                "Content-Type": "application/octet-stream",
                "TTL": str(TTL_SEC),
            })
        except requests.RequestException as e:
            print(f"[푸시 실패] {e}")
            continue
        if resp.status_code in (404, 410):
            conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))
            conn.commit()
        elif resp.status_code >= 400:
            print(f"[푸시 실패] HTTP {resp.status_code}")
        else:
            sent += 1
    return sent


def notify_cycle(conn, cycle_start, prev_store, new_store):
    """수집 사이클 1회분 알림. cycle_start: 이번 수집 직전 UTC 시각('YYYY-MM-DD HH:MM:SS').
    prev_store/new_store: refresh_scores 전후의 scoring 스토어.
    ①트로피·레어 트로피: 이번 사이클에 처음 수집된(first_seen >= cycle_start) 트로피 이상 기록 — 기록은
      UNIQUE라 한 번만 '새로' 들어오므로 같은 기록으로 두 번 알리지 않는다. 태블릿이 오래 꺼졌다
      켜지면 주간 게시판에 남은 며칠 전 기록이 한꺼번에 '새로' 들어오므로, 잡은 날짜가 어제·오늘인 것만.
    ②활성도: 사용자가 고른 시간창(6h/24h, D-107)에서 직전 사이클 점수 < 임계값 <= 이번 점수일 때만(넘는 순간 1회). 서버 재시작 직후엔
      직전 스토어가 비어 비교를 건너뛴다(재시작마다 알림이 쏟아지지 않도록). 보낸 알림 수 반환."""
    if not enabled():
        return 0
    sent = 0
    trophy_rows = conn.execute("""
        SELECT c.species, COUNT(*), MAX(c.weight_g),
               SUM(m.rare_trophy_g IS NOT NULL AND c.weight_g >= m.rare_trophy_g) FROM catches c
        JOIN species_master m ON m.species = c.species
        WHERE c.first_seen >= ? AND m.trophy_g IS NOT NULL AND c.weight_g >= m.trophy_g
          AND c.caught_date >= date('now', '-1 day')
        GROUP BY c.species""", (cycle_start,)).fetchall()
    for species, n, max_w, n_rare in trophy_rows:
        # 레어도 트로피에 포함된다. 둘 다 켠 사람에게 레어가 잡히면 레어 알림 한 건만(D-63).
        def message(lang, key, n, species=species, max_w=max_w):
            t = lambda s: i18n.translate(s, lang)
            return {"title": i18n.translate_name("species", species, lang),
                    "body": t(key).format(n=n, weight=scoring._weight_str(max_w)),
                    "url": "/species/" + quote(species), "tag": f"trophy-{species}"}
        # D-61은 즐겨찾기 어종만 알렸지만 D-63부터 즐겨찾기와 무관하게 켠 어종이면 알린다.
        users = conn.execute("""
            SELECT a.user_id, a.rare, a.trophy FROM alert_settings a
            WHERE a.species = ? AND (a.rare = 1 OR a.trophy = 1)""", (species,)).fetchall()
        for user_id, rare_on, trophy_on in users:
            if rare_on and n_rare:
                make = lambda lang: message(lang, "레어 트로피 {n}건 · 최고 {weight}", n_rare)
            elif trophy_on:
                make = lambda lang: message(lang, "트로피 {n}건 · 최고 {weight}", n)
            else:
                continue
            sent += send_to_user(conn, user_id, make)

    settings = conn.execute("""
        SELECT a.user_id, a.species, a.threshold, COALESCE(p.window, ?) FROM alert_settings a
        LEFT JOIN alert_prefs p ON p.user_id = a.user_id
        WHERE a.threshold IS NOT NULL""", (DEFAULT_WINDOW,)).fetchall()
    for user_id, species, threshold, window in settings:
        old, card = prev_store.get(window, {}).get(species), new_store.get(window, {}).get(species)
        if not (old and card and old["score"] < threshold <= card["score"]):
            continue
        def message(lang, species=species, card=card, threshold=threshold):
            t = lambda s: i18n.translate(s, lang)
            return {"title": i18n.translate_name("species", species, lang),
                    "body": t("활성도 {score}점 (알림 기준 {threshold}점) · {waterbody}").format(
                        score=card["score"], threshold=f"{threshold:g}",
                        waterbody=i18n.translate_name("waterbodies", card["top_waterbody"], lang)),
                    "url": "/species/" + quote(species), "tag": f"score-{species}"}
        sent += send_to_user(conn, user_id, message)
    return sent
