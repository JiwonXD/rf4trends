# 화면 시나리오 검증 — 온보딩/대시보드/어종 상세 (시간창·교차필터·모델·어종 마스터 포함)
import sys, os as _os
sys.stdout.reconfigure(encoding="utf-8")  # 한국 Windows 콘솔(cp949)에서 em-dash 출력 크래시 방지
sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), '..', 'rf4site'))
_os.environ['RF4_DB'] = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'rf4.db')
import os, sqlite3, datetime
if os.path.exists("rf4.db"): os.remove("rf4.db")

conn = sqlite3.connect("rf4.db")
conn.executescript("""
CREATE TABLE catches (id INTEGER PRIMARY KEY, species TEXT, weight_g INT,
  waterbody TEXT, bait TEXT, player TEXT, caught_date TEXT,
  source TEXT DEFAULT 'weekly_record', first_seen TEXT);
CREATE TABLE species_master (species TEXT PRIMARY KEY, trophy_g INT, rare_trophy_g INT, added_at TEXT DEFAULT (datetime('now')));
INSERT INTO species_master (species,trophy_g,rare_trophy_g) VALUES ('검은 잉어',28000,40000),('타이멘',50000,80000),
  ('무지개 송어',10000,13000),('붕어',1800,2900);
CREATE TABLE species_waterbodies (species TEXT NOT NULL, waterbody TEXT NOT NULL, UNIQUE (species, waterbody));
INSERT INTO species_waterbodies VALUES ('검은 잉어','곰 호수'),('검은 잉어','기록없는 호수');
""")
today = datetime.date.today().isoformat()
yest = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
rows = []
# 강한 활성: 검은 잉어 — 트로피 8건, 같은 미끼 7건
for i in range(8):
    rows.append(('검은 잉어', 42000+i*100, '곰 호수',
                 '크랜베리 팝업 26' if i < 7 else '옥수수', f'p{i}', today))
# 활성: 타이멘 — 트로피 2 + 일반 5, 같은 루어
for i in range(2): rows.append(('타이멘', 55000+i*100, '퉁구스카', 'Squirrel 60', f't{i}', yest))
for i in range(5): rows.append(('타이멘', 38000+i*100, '퉁구스카', 'Squirrel 60', f's{i}', today))
# 탐색(구 불명): 무지개 송어 — 7건 전부 다른 미끼
for i in range(7): rows.append(('무지개 송어', 11000+i*100, '쿠오리', f'미끼{i}', f'r{i}', today))
# 비활성: 붕어 — 기록 2건뿐(표본 부족, 트로피 없음 — 트로피가 있으면 모델이 판정 D-114)
for i in range(2): rows.append(('붕어', 1500+i*50, '모기 호수', '반죽', f'b{i}', today))
conn.executemany("INSERT INTO catches (species,weight_g,waterbody,bait,player,caught_date,first_seen) VALUES (?,?,?,?,?,?,datetime('now'))", rows)
conn.commit(); conn.close()

# 활성도 분류는 RandomForest 모델(D-43)이 맡는다 — 학습된 가중치는 임의 합성
# 데이터에 대해 결정적이지 않으므로, 파이프라인(피처 조립→상태/점수 변환) 자체를
# 검증하기 위해 model.predict_proba를 어종별 고정 확률로 스텁한다.
# (모델 자체의 정확도는 tools/train_model.py의 교차검증으로 별도 확인.)
import model as _model_mod
_real_predict_proba = _model_mod.predict_proba   # 아래 실제 모델 적재 점검용으로 보관
_FAKE_PROBS = {
    '검은 잉어': [0, 0, 0, 1],     # 강한 활성
    '타이멘': [0, 0, 1, 0],        # 활성
    '무지개 송어': [0, 1, 0, 0],   # 탐색(구 불명)
}
_model_mod.predict_proba = lambda features: _FAKE_PROBS.get(
    features.get('species'), [0.25, 0.25, 0.25, 0.25])

from fastapi.testclient import TestClient
from app import app
c = TestClient(app, base_url="https://testserver")  # secure 쿠키(D-52)는 https에서만 전송됨
# 인증 추가됨: 테스트용 계정 생성 후 로그인된 클라이언트 사용
c.post("/signup", data={"username":"tester","password":"secret123","nickname":"tester0"})
fails = []
def check(label, cond):
    print(('PASS' if cond else 'FAIL'), label)
    if not cond: fails.append(label)

r = c.get("/", follow_redirects=False)
check("선호 0개 → 온보딩 리다이렉트", r.status_code in (302,303,307) and "/onboarding" in r.headers["location"])

r = c.get("/onboarding")
check("온보딩에 어종 목록 표시", r.status_code == 200 and "검은 잉어" in r.text and "대시보드" in r.text)
# 하단 탭(모바일)의 '어종' 탭은 /onboarding을 가리키므로, 버튼 전환 검사는 헤더로 한정
check("온보딩엔 어종 관리 버튼 없음(헤더 컨텍스트 전환)", "/onboarding?window=" not in r.text.split("</header>")[0])
_hdr = r.text.split("</header>")[0]
check("온보딩 헤더 안에 대시보드(id=go) 렌더", 'id="go"' in _hdr and "대시보드" in _hdr)
check("선호 0종이면 헤더 대시보드 비활성", "opacity:.4; pointer-events:none;" in _hdr)
check("하단 고정 바 제거 + 카운트는 검색창 아래", "position:fixed" not in r.text
      and r.text.index('id="q"') < r.text.index('id="count"'))
from urllib.parse import quote as _quote
check("온보딩 목록: 어종명이 상세 링크로 렌더", f"/species/{_quote('검은 잉어')}?window=" in r.text)

for sp in ["검은 잉어", "타이멘", "무지개 송어", "붕어"]:
    r = c.post(f"/api/favorites/{sp}")
    assert r.status_code == 200

r = c.get("/onboarding")
_hdr = r.text.split("</header>")[0]
check("선호 등록 후 헤더 대시보드 활성", 'id="go"' in _hdr and "opacity:.4" not in _hdr)

r = c.get("/")
t = r.text
check("대시보드 200", r.status_code == 200)
check("대시보드 헤더엔 어종 관리 버튼 없음(D-81)", "/onboarding?window=" not in t.split("</header>")[0])
check("강한 활성 분류", "강한 활성" in t)
check("활성 분류", ">활성<" in t.replace("강한 활성",""))
check("탐색 분류", "탐색" in t)
check("비활성 분류 + 표본 부족", "표본 부족" in t)
check("정렬: 검은 잉어가 타이멘보다 위", t.index("검은 잉어") < t.index("타이멘"))
check("정렬: 비활성(붕어)이 최하단", t.index("붕어") > t.index("무지개 송어"))
check("대표 미끼 표기", "크랜베리 팝업 26" in t)

r = c.get("/species/검은 잉어")
t = r.text
check("어종 상세 200", r.status_code == 200)
check("어종 상세 헤더엔 어종 관리 버튼 없음(D-81)", "/onboarding?window=" not in t.split("</header>")[0])
check("즐겨찾기인 어종은 채운 별 아이콘", 'id="addfav" class="fav-btn tap" data-on="1"' in t)
check("트로피 기준선 표기", "28.0 kg" in t and "40.0 kg" in t)
check("미끼/장소/트로피 블록 제목", "미끼 순위" in t and "장소 분포" in t and "최근 트로피 기록" in t)
check("제보 유도 안내 문구 렌더", "주간 기록을 보고 느껴지는 활성도를 제보해주시면 판정 향상에 도움이 됩니다" in t)
# 교차 필터링: 서버가 원본 records와 수역별 점수를 JSON으로 넘긴다(집계는 JS)
check("RECORDS 데이터 전달", "const RECORDS = [" in t and '"tier"' in t and '"waterbody"' in t)
check("WATER_SCORES 전달", "const WATER_SCORES = {" in t)
# 서식 수역 맵 전달 — 기록 0건 수역('기록없는 호수')도 장소 분포에 표시돼야 함
check("HABITAT_WBS 전달(0건 수역 포함)", "const HABITAT_WBS = [" in t and "기록없는 호수" in t)
check("트로피 토글 버튼", 'id="trophy-toggle"' in t)

# 마스터 어종은 기록 없어도 온보딩에 표시 + 상세 200 (D-46)
_conn_ghost = sqlite3.connect("rf4.db")
_conn_ghost.execute("INSERT OR IGNORE INTO species_master (species,trophy_g,rare_trophy_g) VALUES ('유령어',500,800)")
_conn_ghost.commit(); _conn_ghost.close()
r = c.get("/onboarding")
check("마스터 어종은 기록 없어도 온보딩에 표시", "유령어" in r.text)
check("어종 목록 '즐겨찾기만' 거르기", 'id="f-fav"' in r.text)
r = c.get("/species/유령어", follow_redirects=False)
check("기록 없는 마스터 어종 상세 200", r.status_code == 200)
check("즐겨찾기 아닌 어종은 빈 별 아이콘", 'id="addfav" class="fav-btn tap" data-on="0"' in r.text)

r = c.get("/species/없는어종", follow_redirects=False)
check("없는 어종 → 대시보드 리다이렉트", r.status_code in (302,307))

r = c.get("/?window=today")
check("오늘 창 동작", r.status_code == 200)

r = c.delete("/api/favorites/붕어")
r = c.get("/")
check("선호 해제 반영", "붕어" not in r.text)

# 미끼 일관성: 카드 consistency == 상세 1등 미끼 비율 (분모 일치, 미끼 15종 초과 시에도)
# D-29 분모 회귀 검증 — JS renderBaits와 같은 계산
import scoring as _sc
_conn2 = sqlite3.connect("rf4.db")
_c = _sc.score_species(_conn2, "검은 잉어", "today")
_d = _sc.species_detail(_conn2, "검은 잉어", "today")
_conn2.close()
_wb = [r for r in _d["records"] if r["bait"]]
_counts = {}
for _r in _wb: _counts[_r["bait"]] = _counts.get(_r["bait"], 0) + 1
if _counts:
    _top_share = round(max(_counts.values()) * 100 / len(_wb))
    check("카드 일관성 == 상세 records 1등미끼 비율", _c["consistency"] == _top_share)

# 시간창 필터: first_seen 공백구분자 포맷(collector 저장 포맷)으로 정확히 거름
# (6h/24h 탭이 다른 데이터를 보여주는지 — 탭 전환 무반응 버그 회귀방지)
import datetime as _dt
_conn3 = sqlite3.connect("rf4.db")
_conn3.execute("DELETE FROM catches WHERE species='타임테스트'")
_conn3.execute("INSERT OR IGNORE INTO species_master (species,trophy_g,rare_trophy_g) VALUES ('타임테스트',5000,9000)")
_now = _dt.datetime.now(_dt.timezone.utc)
_recent = (_now - _dt.timedelta(hours=2)).strftime('%Y-%m-%d %H:%M:%S')   # 6h 안
_old = (_now - _dt.timedelta(hours=12)).strftime('%Y-%m-%d %H:%M:%S')     # 6h 밖
for _i in range(3):
    _conn3.execute("INSERT INTO catches(species,weight_g,waterbody,bait,player,first_seen) VALUES('타임테스트',1500,'곰 호수','미끼A',?,?)", (f'tt_r{_i}', _recent))
for _i in range(5):
    _conn3.execute("INSERT INTO catches(species,weight_g,waterbody,bait,player,first_seen) VALUES('타임테스트',1500,'곰 호수','미끼A',?,?)", (f'tt_o{_i}', _old))
_conn3.commit()
_t6 = _sc.score_species(_conn3, "타임테스트", "6h")
_t24 = _sc.score_species(_conn3, "타임테스트", "today")
_conn3.close()
check("시간창 6h 필터 정확(3건)", _t6["n_total"] == 3)
check("시간창 24h 필터 정확(전체 8건)", _t24["n_total"] == 8)
check("6h ≠ 24h (탭 전환 시 데이터 바뀜)", _t6["n_total"] != _t24["n_total"])

# 실제 모델 아티팩트(rf4site/model_data.json) 적재·추론 점검 — 위 테스트는 전부
# 스텁이라 실제 모델 파일이 깨져 있어도 못 잡는다. 임의 피처로 한 번 직접 호출.
_real_features = {
    "n_rare": 1, "n_trophy": 3, "n_normal": 4, "n_total": 8, "consistency": 70,
    "trophy_ratio_max": 1.4, "trophy_ratio_min": 0.6, "trophy_ratio_avg": 0.9,
    "rare_ratio_max": None, "rare_ratio_min": None, "rare_ratio_avg": None,
    "hours_since_reset": 50.0, "species": "검은 잉어", "window": "today",
    "top_waterbody": "곰 호수",
}
_probs = _real_predict_proba(_real_features)
check("실제 모델: 확률 4개 반환", len(_probs) == 4)
check("실제 모델: 확률 합 1", abs(sum(_probs) - 1.0) < 1e-6)
check("실제 모델: expected_value 0~100 범위", 0 <= _model_mod.expected_value(_probs) <= 100)

# 마이페이지 + 리더보드 aside 통합 검증 (end-to-end)
r = c.get("/me")
check("GET /me 200 + 닉네임 폼 렌더", r.status_code == 200 and "닉네임" in r.text and "tester" in r.text)

r = c.post("/me/nickname", data={"nickname": "tester_nick"}, follow_redirects=False)
check("POST /me/nickname 리다이렉트", r.status_code == 303 and r.headers["location"] == "/me")
check("POST /me/nickname 성공 플래시 쿠키 발급", "rf4_flash" in r.cookies)
import auth as _auth_mod
_conn4 = sqlite3.connect("rf4.db")
_uid_tester = _conn4.execute("SELECT id FROM users WHERE username='tester'").fetchone()[0]
_profile = _auth_mod.get_profile(_conn4, _uid_tester)
check("닉네임 실제 변경 확인(get_profile)", _profile["nickname"] == "tester_nick")
_conn4.close()
r = c.get("/me")
check("GET /me에 변경된 닉네임 반영", "tester_nick" in r.text)
check("플래시 메시지 1회 표시(D-52)", "닉네임을 변경했습니다" in r.text)
r = c.get("/me")
check("플래시 메시지는 1회성 — 다음 GET엔 사라짐", "닉네임을 변경했습니다" not in r.text)

r = c.post("/me/visibility", data={"visible": "0"}, follow_redirects=False)
check("POST /me/visibility(끄기) 리다이렉트", r.status_code == 303)
_conn5 = sqlite3.connect("rf4.db")
check("visibility 끄기 반영", _auth_mod.get_profile(_conn5, _uid_tester)["leaderboard_visible"] is False)
_conn5.close()
r = c.post("/me/visibility", data={"visible": "1"}, follow_redirects=False)
_conn5 = sqlite3.connect("rf4.db")
check("visibility 켜기 반영", _auth_mod.get_profile(_conn5, _uid_tester)["leaderboard_visible"] is True)
_conn5.close()

# 닉네임 등록한 유저가 라벨 제보 후 대시보드 aside 리더보드가 오류 없이 렌더되는지
r = c.post("/api/label/검은 잉어", data={"label": "강한 활성", "window": "today", "waterbody": "곰 호수"})
check("리더보드용 라벨 제보 성공", r.status_code == 200)
r = c.get("/")
check("대시보드(aside 포함) 정상 렌더", r.status_code == 200)
check("aside 리더보드에 닉네임 표시(block aside 캡처 동작 확인)", "tester_nick" in r.text and "이번 주 리더보드" in r.text)
# 안내 문구의 "마이페이지"는 <a> 태그로 감싸여 있어 원문 그대로는 텍스트가 연속되지 않는다 —
# 링크 뒤에 이어지는 부분(고유 문자열)으로 존재 여부를 확인한다.
check("닉네임 있는 사용자에겐 리더보드 안내 문구 미표시", "에서 닉네임을 설정하면 리더보드에 등록됩니다" not in r.text)

# 즐겨찾기 TOP / 이번 주 최다 제보 패널 렌더 확인 (현재 favorites: 검은 잉어, 타이멘, 무지개 송어)
check("즐겨찾기 TOP 어종 패널 렌더", "즐겨찾기 TOP 어종" in r.text and "검은 잉어" in r.text.split("즐겨찾기 TOP 어종")[1])
check("이번 주 최다 제보 어종 패널 렌더", "이번 주 최다 제보 어종" in r.text)

# 지금 뜨는 어종 패널 렌더 확인 (D-54) — 스토어에 직접 카드를 심어야 나온다(폴백 없음)
# 즐겨찾기(검은 잉어 등)와 겹치지 않는 이름을 써서, 이 스텁이 '내 어종' 줄로 잡히지 않게 함.
# 로그인 대시보드도 '전체' 줄로 스토어 카드를 그리므로(D-71) 카드 필드를 갖춘다
_sc._store.setdefault("today", {})["급상승어"] = {
    "species": "급상승어", "state": _sc.STATE_STRONG, "score": 88.0, "n_total": 8, "n_rare": 0, "n_trophy": 2,
    "n_normal": 6, "consistency": 75, "top_waterbody": "곰 호수", "top_bait": "옥수수", "low_sample": False}
r = c.get("/")
from urllib.parse import quote
_panel = r.text.split("지금 뜨는 어종")[1] if "지금 뜨는 어종" in r.text else ""
check("지금 뜨는 어종 패널 렌더", "지금 뜨는 어종" in r.text and "급상승어" in _panel)
# 내 어종 / 전체 전환(D-71): 로그인 대시보드에 전 어종 줄이 오고, 즐겨찾기만 data-mine="1"
check("대시보드 내 어종/전체 전환", 'data-scope="mine"' in r.text and 'data-scope="all"' in r.text
      and 'data-mine="0" href="/species/%EA%B8%89%EC%83%81%EC%8A%B9%EC%96%B4' in r.text
      and 'data-mine="1" href="/species/%EA%B2%80%EC%9D%80%20%EC%9E%89%EC%96%B4' in r.text)
check("대시보드 줄에 밀어서 즐겨찾기용 어종명(D-74)", 'data-sp="검은 잉어"' in r.text)
check("로그인 대시보드: 여러 개 선택 버튼·일괄 별", 'class="selbtn' in r.text and 'class="selfav' in r.text)
# PC 줄 별(D-78): 로그인 대시보드 줄마다 별, 수역·미끼는 각자 칸으로, 셋째 줄은 트로피·일반 건수만
check("대시보드 줄 즐겨찾기 별·수역/미끼 분리(D-78)", r.text.count('class="fav"') >= 2
      and '<span class="wb">곰 호수</span><span class="bt"><i> · </i>옥수수</span>' in r.text
      and '<div class="s2">트로피 2건 · 일반 6건</div>' in r.text)
# PC 3열(D-79): 가운데 열 내 어종 목록도 같은 줄을 그린다(즐겨찾기만 보이는 건 화면에서)
check("대시보드 가운데 내 어종 목록(D-79)", 'id="mcards"' in r.text
      and r.text.split('id="mcards"')[1].count('data-sp="검은 잉어"') == 1)
check("지금 뜨는 어종 패널: 활성도 점수·상세 링크 렌더",
      "88.0" in _panel and f"/species/{quote('급상승어')}?window=today" in _panel)
_sc._store = {}  # 이후 검증은 스토어 없이(폴백 경로로) 렌더된다 — 스토어 오염 방지

# 닉네임 미설정 사용자 대시보드 안내 — 양방향 검증(위 tester_nick 검증과 짝)
r = c.post("/signup", data={"username":"nonick_user","password":"secret123","nickname":"nonick_temp"})
assert r.status_code in (200, 302, 303, 307), f"가입 실패: {r.status_code}"
_conn6 = sqlite3.connect("rf4.db")
_conn6.execute("UPDATE users SET nickname=NULL WHERE username='nonick_user'")
_conn6.commit(); _conn6.close()
r = c.post("/api/favorites/검은 잉어")
assert r.status_code == 200, f"즐겨찾기 추가 실패: {r.status_code}"
r = c.get("/")
check("닉네임 없는 사용자에겐 리더보드 안내 문구 표시", "에서 닉네임을 설정하면 리더보드에 등록됩니다" in r.text)

# 언어 선택은 표시만 바꾸며 저장 데이터와 필터 키는 한국어 원본을 유지한다.
import i18n as _i18n
import copy as _copy
r = c.get("/login")
check("기본 한국어 + 로그인 언어 메뉴", '<html lang="ko">' in r.text and 'action="/language"' in r.text)
for _lang in ("en", "ja", "zh-CN", "ru", "de", "fr", "pl"):
    r = c.post("/language", data={"language": _lang, "next": "/species/검은 잉어?window=6h"}, follow_redirects=False)
    check(f"{_lang} 선택 경로·시간창 유지", r.status_code == 303 and r.headers["location"].endswith("?window=6h"))
    check(f"{_lang} 쿠키 보안·기간", "Secure" in r.headers["set-cookie"] and "HttpOnly" in r.headers["set-cookie"] and "Max-Age=31536000" in r.headers["set-cookie"])
    for _path in ("/", "/onboarding", "/species/검은 잉어", "/me", "/login"):
        r = c.get(_path)
        check(f"{_lang} {_path} 번역 렌더", r.status_code == 200 and f'<html lang="{_lang}">' in r.text and _i18n.translate("RF4 트렌드", _lang) in r.text)
    r = c.get("/onboarding")
    check(f"{_lang} 원문·번역 검색 키", f'data-search="검은 잉어 {_i18n.translate_name("species", "검은 잉어", _lang)}"' in r.text)
    r = c.get("/species/검은 잉어")
    check(f"{_lang} 상세 API 원문 어종 키", 'encodeURIComponent("검은 잉어")' in r.text and 'data-label="강한 활성"' in r.text)
    check(f"{_lang} 상세 번역 이름 전달", _i18n.translate_name("waterbodies", "곰 호수", _lang) in r.text)
    r = c.post("/api/favorites/타이멘")
    r = c.post("/api/label/검은 잉어", data={"label": "활성", "window": "today", "waterbody": "곰 호수"})
    check(f"{_lang} 원문 라벨 저장", r.status_code == 200 and r.json()["label"] == "활성")
_conn_lang = sqlite3.connect("rf4.db")
check("번역명이 favorites에 저장되지 않음", _conn_lang.execute("SELECT COUNT(*) FROM favorites WHERE species NOT IN (SELECT species FROM species_master)").fetchone()[0] == 0)
check("번역명이 labels에 저장되지 않음", _conn_lang.execute("SELECT COUNT(*) FROM labels WHERE species NOT IN (SELECT species FROM species_master) OR label NOT IN ('강한 활성','활성','탐색','비활성')").fetchone()[0] == 0)
_conn_lang.close()
r = c.post('/signup', data={'username':'x','password':'short','nickname':'x'})
check("가입 오류 후 언어 전환 GET 대상 유지", 'value="/login?mode=signup"' in r.text)
for _next in ("https://example.com", "//example.com", "/\\example.com", "/%2fexample.com", "/%5cexample.com", "/%0aexample.com"):
    r = c.post("/language", data={"language": "en", "next": _next}, follow_redirects=False)
    check(f"외부 리다이렉트 차단 {_next!r}", r.headers["location"] == "/")
r = c.post("/language", data={"language": "es"}, follow_redirects=False)
check("미지원 언어 거부", r.status_code == 400 and not r.cookies)
_anon = TestClient(app, base_url="https://testserver")
_anon.cookies.set(_i18n.COOKIE_NAME, "invalid")
check("잘못된 언어 쿠키 한국어 폴백", '<html lang="ko">' in _anon.get('/login').text)
_anon.post("/language", data={"language": "en"})
check("API 오류 번역", _anon.post('/api/favorites/붕어').json()['error'] == _i18n.translate('로그인 필요', 'en'))
check("로그인 오류 번역", _i18n.translate('아이디 또는 비밀번호가 올바르지 않습니다.', 'en') in _anon.post('/login', data={'username':'absent','password':'wrong'}).text)
# 비로그인 구경(D-58): 읽기 화면은 열리고, 쓰기·개인 기능은 막힌다.
_guest = TestClient(app, base_url="https://testserver", follow_redirects=False)
r = _guest.get("/")
check("비로그인 대시보드: 스토어 비면 집계 중 안내", r.status_code == 200 and "활성도를 집계하는 중이에요" in r.text)
check("비로그인 대시보드: 패널 표시 + 닉네임 안내 숨김", "지금 뜨는 어종" in r.text and "에서 닉네임을 설정하면 리더보드에 등록됩니다" not in r.text)
_conn_g = sqlite3.connect("rf4.db")
_sc.refresh_scores(_conn_g)
_conn_g.close()
r = _guest.get("/")
from urllib.parse import quote as _q
check("비로그인 대시보드: 전 어종 카드 표시(D-59)", all(f"/species/{_q(sp)}?window=today" in r.text.split("</main>")[0]
      for sp in ("검은 잉어", "타이멘", "무지개 송어", "붕어")) and "활성도를 집계하는 중이에요" not in r.text)
check("비로그인 대시보드: 선호 모아보기 로그인 안내", "하면 선호 어종만 모아볼 수 있어요." in r.text)
check("비로그인 대시보드: 줄 별 없음(D-78)", 'class="fav"' not in r.text)
check("비로그인 대시보드: 여러 개 선택 버튼 없음", 'class="selbtn' not in r.text)
# 자동 새로고침(D-89): 화면에 박힌 집계 시각과 /api/stamp가 같고, 다시 집계하면 새 값을 준다
_st = _guest.get("/api/stamp")
check("집계 시각 API: 화면 값과 같음·캐시 금지", _st.json()["stamp"] and f'data-live="{_st.json()["stamp"]}"' in r.text
      and _st.headers["cache-control"] == "no-store")
_sc.stamp = ""
_conn_g = sqlite3.connect("rf4.db"); _sc.refresh_scores(_conn_g); _conn_g.close()
check("집계 시각 API: 다시 집계하면 새 값", _guest.get("/api/stamp").json()["stamp"] == _sc.stamp != "")
_sc._store = {}
r = _guest.get("/onboarding")
check("비로그인 어종 목록 200, 선택 카운트·즐겨찾기 거르기 숨김", r.status_code == 200 and "검은 잉어" in r.text and 'id="count"' not in r.text and 'id="f-fav"' not in r.text)
r = _guest.get("/species/검은 잉어")
check("비로그인 어종 상세 200, 라벨 패널 숨김", r.status_code == 200 and 'data-label="강한 활성"' not in r.text)
check("비로그인 즐겨찾기 401", _guest.post("/api/favorites/붕어").status_code == 401)
check("비로그인 라벨 401", _guest.post("/api/label/검은 잉어", data={"label": "활성", "window": "today", "waterbody": "곰 호수"}).status_code == 401)
_conn_cache = sqlite3.connect("rf4.db")
_sc._store.setdefault("today", {})["검은 잉어"] = _sc.score_species(_conn_cache, "검은 잉어", "today")
_conn_cache.close()
_cache_before = _copy.deepcopy(_sc._store)
c.get('/')
check("번역 렌더가 scoring 캐시를 변경하지 않음", _sc._store == _cache_before)
_sc._store = {}
check("알 수 없는 미끼 색상·크기 보존", _i18n.translate_name('baits', 'Unknown 25g-004', 'en') == 'Unknown 25g-004')
check("크기·미끼 조합 번역", _i18n.translate_name('baits', '옥수수; 옥수수 20', 'en') == _i18n.translate_name('baits', '옥수수', 'en') + ', ' + _i18n.translate_name('baits', '옥수수', 'en') + ' 20')
check("2미끼 쉼표 표시(한국어)", _i18n.translate_name('baits', '옥수수; 옥수수 20', 'ko') == '옥수수, 옥수수 20')

check("달콤한 옥수수와 아미노 구분", _i18n.translate_name('baits', '달콤한 옥수수', 'en') == 'Sweet Corn' and _i18n.translate_name('baits', '아미노', 'en') == 'Amino')
check("야생 자두 러시아어 크기 유지", _i18n.translate_name('baits', '야생 자두 15', 'ru') == 'Дикая слива 15')
# C안 화면 틀(D-62): 하단 탭·순위 탭·상위 화면·제보 시트
r = _guest.get("/ranks")
check("순위 탭 200 + 패널 4종", r.status_code == 200 and all(k in r.text for k in
      ("지금 뜨는 어종", "이번 주 리더보드", "이번 주 최다 제보 어종", "즐겨찾기 TOP 어종")))
check("순위 탭: 하단 탭에서 순위가 선택됨", 'href="/ranks?window=today" class="tap on"' in r.text)
r = _guest.get("/")
check("홈: 하단 탭 + 상위 화면 없음(첫 화면)", 'class="tabbar"' in r.text and 'data-parent=""' in r.text)
r = _guest.get("/onboarding")
check("어종 탭: 상위 화면은 홈", 'data-parent="/?window=today"' in r.text)
r = c.get("/species/검은 잉어")
check("어종 상세: 하단 탭 숨김 + 고정 제보 버튼이 시트를 연다",
      'class="tabbar"' not in r.text and 'data-sheet-open="label-panel"' in r.text and 'id="label-panel"' in r.text)
r = _guest.get("/species/검은 잉어")
check("비로그인 어종 상세: 제보 버튼도 숨김", 'data-sheet-open="label-panel"' not in r.text)

# ── PWA·웹 푸시·TWA (D-61) ──
c.post("/language", data={"language": "ko"})   # 위 언어 검증이 남긴 영어 쿠키를 되돌린다
import base64 as _b64, json as _json
import push as _push
from cryptography.hazmat.primitives import hashes as _hashes, serialization as _ser
from cryptography.hazmat.primitives.asymmetric import ec as _ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature as _enc_sig
from cryptography.hazmat.primitives.ciphers.aead import AESGCM as _AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF as _HKDF
_b64d = lambda s: _b64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
_b64e = lambda b: _b64.urlsafe_b64encode(b).rstrip(b"=").decode()
_raw_pub = lambda k: k.public_key().public_bytes(_ser.Encoding.X962, _ser.PublicFormat.UncompressedPoint)

r = c.get("/manifest.webmanifest")
check("manifest 서빙", r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json") and r.json()["start_url"] == "/")
r = c.get("/sw.js")
check("서비스워커 루트 서빙", r.status_code == 200 and "javascript" in r.headers["content-type"] and "showNotification" in r.text)
check("아이콘 서빙", c.get("/static/icon-512.png").status_code == 200)
check("base에 manifest 링크·서비스워커 등록", '<link rel="manifest" href="/manifest.webmanifest">' in c.get("/").text and "serviceWorker.register('/sw.js')" in c.get("/").text)
os.environ.pop("RF4_TWA_SHA256", None)
r = c.get("/.well-known/assetlinks.json").json()
check("assetlinks 지문 미설정이면 빈 목록", r[0]["target"]["package_name"] == "com.rf4trends.twa" and r[0]["target"]["sha256_cert_fingerprints"] == [])
os.environ["RF4_TWA_SHA256"] = "AA:BB, CC:DD"
r = c.get("/.well-known/assetlinks.json").json()
check("assetlinks 지문 목록", r[0]["target"]["sha256_cert_fingerprints"] == ["AA:BB", "CC:DD"])
os.environ.pop("RF4_TWA_SHA256")

# VAPID 키 미설정 — 알림 UI 숨김, 알림 판정도 아무것도 안 함
os.environ.pop("RF4_VAPID_PRIVATE", None)
c.post("/api/favorites/검은 잉어"); c.post("/api/favorites/타이멘")
check("VAPID 미설정: 마이페이지 알림 카드 숨김", 'id="push-row"' not in c.get("/me").text)
check("VAPID 미설정: 어종별 알림 설정은 마이페이지로", c.get("/me/alerts", follow_redirects=False).headers.get("location") == "/me")
check("VAPID 미설정: 상세 알림 패널 숨김", 'id="alert-panel"' not in c.get("/species/검은 잉어").text)
check("VAPID 미설정: notify_cycle 0", _push.notify_cycle(None, "", {}, {}) == 0)
# cryptography를 못 불러온 환경(D-66) — 키가 있어도 푸시만 꺼지고 화면은 정상
os.environ["RF4_VAPID_PRIVATE"] = "x"
_push.CRYPTO_ERROR = ImportError("dlopen failed")
check("cryptography 불러오기 실패: 푸시 꺼짐", not _push.enabled() and _push.public_key() is None
      and c.get("/me").status_code == 200 and 'id="push-row"' not in c.get("/me").text)
_push.CRYPTO_ERROR = None
os.environ.pop("RF4_VAPID_PRIVATE")

_vapid = _ec.generate_private_key(_ec.SECP256R1())
os.environ["RF4_VAPID_PRIVATE"] = _b64e(_vapid.private_numbers().private_value.to_bytes(32, "big"))
check("VAPID 공개키 파생", _push.public_key() == _b64e(_raw_pub(_vapid)) and _push.public_key() in c.get("/me").text)
check("상세 알림 패널: 즐겨찾기 아니어도 표시(D-63)", 'id="alert-panel" class="alert-card">' in c.get("/species/검은 잉어").text
      and 'id="alert-panel" class="alert-card">' in c.get("/species/붕어").text)
check("비로그인 상세 알림 패널 없음", 'id="alert-panel"' not in _guest.get("/species/검은 잉어").text)

# 구독 API
_ua = _ec.generate_private_key(_ec.SECP256R1())   # 브라우저(UA) 쪽 키
_ua_auth = os.urandom(16)
_sub = {"endpoint": "https://push.example/abc", "keys": {"p256dh": _b64e(_raw_pub(_ua)), "auth": _b64e(_ua_auth)}}
check("비로그인 구독 401", _guest.post("/api/push/subscription", json=_sub).status_code == 401)
check("https 아닌 구독 주소 400", c.post("/api/push/subscription", json={**_sub, "endpoint": "http://push.example/x"}).status_code == 400)
check("키 없는 구독 400", c.post("/api/push/subscription", json={"endpoint": "https://push.example/x"}).status_code == 400)
check("구독 저장 200", c.post("/api/push/subscription", json=_sub).status_code == 200)
c.post("/api/push/subscription", json=_sub)
_cn = sqlite3.connect("rf4.db")
_uid = _cn.execute("SELECT id FROM users WHERE username = 'tester'").fetchone()[0]
check("구독 재저장은 1행 유지", _cn.execute("SELECT COUNT(*), MAX(lang) FROM push_subscriptions").fetchone() == (1, "ko"))
c.request("DELETE", "/api/push/subscription", json={"endpoint": _sub["endpoint"]})
check("구독 해제", _cn.execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0] == 0)
c.post("/api/push/subscription", json=_sub)

# 알림 설정 API
check("비로그인 알림 설정 401", _guest.post("/api/alerts/타이멘", json={"rare": True, "threshold": 50}).status_code == 401)
check("임계값 범위 밖 400", c.post("/api/alerts/타이멘", json={"rare": False, "threshold": 150}).status_code == 400)
check("임계값 문자열 400", c.post("/api/alerts/타이멘", json={"rare": False, "threshold": "50"}).status_code == 400)
check("알림 설정 저장", c.post("/api/alerts/타이멘", json={"rare": False, "threshold": 50}).status_code == 200
      and c.post("/api/alerts/검은 잉어", json={"rare": True, "threshold": None}).status_code == 200)
c.post("/api/alerts/붕어", json={"rare": True, "threshold": 1})   # 즐겨찾기 아님 → D-63부터 알림 대상
check("알림 설정 화면 반영", 'value="50">' in c.get("/species/타이멘").text and 'class="aw a-score on"' in c.get("/species/타이멘").text
      and 'class="aw a-rare on"' in c.get("/species/검은 잉어").text and 'class="aw a-score on"' not in c.get("/species/검은 잉어").text)

# 암호화(RFC 8291) — UA 쪽에서 직접 복호화해 왕복 확인
def _decrypt(body):
    salt, idlen = body[:16], body[20]
    as_public = body[21:21 + idlen]
    shared = _ua.exchange(_ec.ECDH(), _ec.EllipticCurvePublicKey.from_encoded_point(_ec.SECP256R1(), as_public))
    hk = lambda salt, ikm, info, n: _HKDF(algorithm=_hashes.SHA256(), length=n, salt=salt, info=info).derive(ikm)
    ikm = hk(_ua_auth, shared, b"WebPush: info\x00" + _raw_pub(_ua) + as_public, 32)
    plain = _AESGCM(hk(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)).decrypt(
        hk(salt, ikm, b"Content-Encoding: nonce\x00", 12), body[21 + idlen:], None)
    assert plain.endswith(b"\x02")
    return plain[:-1]
# RFC 8291 부록 A 공식 테스트 벡터 — 고정 키·salt로 표준과 바이트 단위 일치 확인
_gen, _urand = _push.ec.generate_private_key, _push.os.urandom
_push.ec.generate_private_key = lambda curve: _ec.derive_private_key(
    int.from_bytes(_b64d("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), _ec.SECP256R1())
_push.os.urandom = lambda n: _b64d("DGv6ra1nlYgDCS1FRnbzlw")
_vec = _push.encrypt(b"When I grow up, I want to be a watermelon",
                     "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
                     "BTBZMqHH6r4Tts7J_aSIgg")
_push.ec.generate_private_key, _push.os.urandom = _gen, _urand
check("암호화 RFC 8291 테스트 벡터", _b64e(_vec) == "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")
check("암호화 왕복", _decrypt(_push.encrypt("안녕".encode(), _sub["keys"]["p256dh"], _sub["keys"]["auth"])) == "안녕".encode())

# 알림 판정 — 푸시 서비스 POST를 가로채 기록
_posted = []
_status = [201]
class _Resp:
    def __init__(self, code): self.status_code = code
def _fake_post(url, data, timeout, headers):
    _posted.append((url, data, headers)); return _Resp(_status[0])
_push.requests.post = _fake_post
_cn.execute("INSERT INTO catches (species,weight_g,waterbody,bait,player,caught_date,first_seen) VALUES "
            "('검은 잉어', 45000, '곰 호수', '옥수수', 'newrare', ?, '2999-01-01 00:00:05'),"
            "('붕어', 3000, '모기 호수', '반죽', 'newrare2', ?, '2999-01-01 00:00:05'),"
            "('검은 잉어', 46000, '곰 호수', '옥수수', 'oldrare', '2000-01-01', '2999-01-01 00:00:05')", (today, today))
_cn.commit()
_prev = {"today": {"타이멘": {"score": 40.0}}}
_new = {"today": {"타이멘": {"score": 60.0, "top_waterbody": "퉁구스카"}}}
n = _push.notify_cycle(_cn, "2999-01-01 00:00:00", _prev, _new)
_msgs = [_json.loads(_decrypt(d)) for _, d, _ in _posted]
check("레어 2건(즐겨찾기 아닌 붕어 포함, D-63) + 임계값 1건", n == 3 and len(_posted) == 3)
check("레어 알림 내용(오래전 잡은 기록 제외)", any(m["title"] == "검은 잉어" and "레어 트로피 1건 · 최고 45" in m["body"] and m["url"] == "/species/" + _q("검은 잉어") for m in _msgs))
check("임계값 알림 내용", any(m["title"] == "타이멘" and m["body"] == "활성도 60.0점 (알림 기준 50점) · 퉁구스카" for m in _msgs))
_h = _posted[0][2]
check("푸시 요청 헤더", _h["Content-Encoding"] == "aes128gcm" and _h["TTL"].isdigit() and _h["Authorization"].startswith("vapid t="))
_jwt = _h["Authorization"].split("t=")[1].split(",")[0]
_hd, _cl, _sg = _jwt.split(".")
_sgb = _b64d(_sg)
try:
    _vapid.public_key().verify(_enc_sig(int.from_bytes(_sgb[:32], "big"), int.from_bytes(_sgb[32:], "big")),
                               f"{_hd}.{_cl}".encode(), _ec.ECDSA(_hashes.SHA256()))
    _sig_ok = True
except Exception:
    _sig_ok = False
check("VAPID 서명 검증·aud", _sig_ok and _json.loads(_b64d(_cl))["aud"] == "https://push.example")
_posted.clear()
check("같은 사이클 재판정 없음(넘는 순간만, 새 기록만)", _push.notify_cycle(_cn, "2999-01-01 00:00:06", _new, _new) == 0 and not _posted)
check("재시작 직후(직전 점수 없음) 임계값 알림 없음", _push.notify_cycle(_cn, "2999-01-01 00:00:06", {}, _new) == 0)
c.delete("/api/favorites/타이멘")
check("즐겨찾기 해제해도 켠 알림은 유지(D-63)", _push.notify_cycle(_cn, "2999-01-01 00:00:06", _prev, _new) == 1)
c.post("/api/favorites/타이멘")

# 활성도 알림 시간창·기본 기준점수(D-107)
check("알림 설정 기본값: 24h·70", 'data-w="today">24h' in c.get("/me").text and 'class="tap on" data-w="today"' in c.get("/me").text
      and 'value="70"' in c.get("/me").text)
check("알림 설정: 비로그인 401", _guest.post("/api/alert-prefs", json={"window": "6h"}).status_code == 401)
check("알림 설정: 잘못된 시간창 400", c.post("/api/alert-prefs", json={"window": "1h"}).status_code == 400)
check("알림 설정: 기준점수 범위 밖 400", c.post("/api/alert-prefs", json={"threshold": 0}).status_code == 400)
check("알림 설정: 6h 저장", c.post("/api/alert-prefs", json={"window": "6h"}).status_code == 200
      and 'class="tap on" data-w="6h"' in c.get("/me").text)
check("6h 고르면 24h 점수 변화로는 알림 없음", _push.notify_cycle(_cn, "2999-01-01 00:00:06", _prev, _new) == 0)
check("6h 고르면 6h 점수가 넘을 때 알림", _push.notify_cycle(_cn, "2999-01-01 00:00:06",
      {"6h": _prev["today"]}, {"6h": _new["today"]}) == 1)
c.post("/api/alert-prefs", json={"threshold": 55})
check("기본 기준점수 저장 → 시간창 유지·꺼진 어종 칸에 채워짐", _push.get_prefs(_cn, _cn.execute(
      "SELECT user_id FROM alert_settings WHERE species = '타이멘'").fetchone()[0]) == ("6h", 55)
      and 'value="55"' in c.get("/me").text and 'value="55"' in c.get("/onboarding?mode=alert").text
      and 'value="55"' in c.get("/species/검은 잉어").text)
c.post("/api/alert-prefs", json={"window": "today", "threshold": 70})

# 트로피 알림(D-63) — 레어 포함, 둘 다 켜면 레어 한 건만
def _cycle(start):
    _posted.clear()
    n = _push.notify_cycle(_cn, start, _new, _new)   # 점수 변화 없음 → 트로피·레어만
    return n, [_json.loads(_decrypt(d)) for _, d, _ in _posted]
c.post("/api/alerts/타이멘", json={"trophy": True, "rare": False, "threshold": 50})
_al = c.get("/onboarding?mode=alert").text
check("어종별 알림 설정: 전 어종 + 즐겨찾기 표시", 'data-species="타이멘"' in _al and 'data-species="붕어"' in _al
      and _al.count('class="al-row abtns"') == _cn.execute("SELECT COUNT(*) FROM species_master").fetchone()[0]
      and 'data-name="타이멘 타이멘" data-fav="1"' in _al and 'data-name="붕어 붕어" data-fav="0"' in _al
      and 'class="fchip tap on" id="f-fav"' in _al)
# 한꺼번에 켜기·끄기(D-63)
_cuid = _cn.execute("SELECT user_id FROM alert_settings WHERE species = '타이멘'").fetchone()[0]   # 지금 c로 로그인한 유저
_st = lambda sp: _cn.execute("SELECT trophy, rare, threshold FROM alert_settings WHERE user_id = ? AND species = ?", (_cuid, sp)).fetchone()
check("일괄: 비로그인 401", _guest.post("/api/alert-bulk", json={"kind": "rare", "on": True, "species": ["붕어"]}).status_code == 401)
check("일괄: 잘못된 종류 400", c.post("/api/alert-bulk", json={"kind": "x", "on": True, "species": ["붕어"]}).status_code == 400)
check("일괄: 활성도 켤 때 기준점수 범위 밖 400", c.post("/api/alert-bulk", json={"kind": "threshold", "on": True, "threshold": 0, "species": ["붕어"]}).status_code == 400)
c.post("/api/alert-bulk", json={"kind": "trophy", "on": True, "species": ["무지개 송어", "타이멘", "없는어종"]})
check("일괄 트로피 켜기(설정 없던 어종은 새로, 없는 어종은 무시)", _st("무지개 송어") == (1, 0, None) and _st("타이멘")[0] == 1
      and _cn.execute("SELECT COUNT(*) FROM alert_settings WHERE species = '없는어종'").fetchone()[0] == 0)
c.post("/api/alert-bulk", json={"kind": "threshold", "on": True, "threshold": 80, "species": ["무지개 송어", "타이멘"]})
check("일괄 활성도 켜기: 이미 켜진 어종은 원래 점수 유지", _st("무지개 송어")[2] == 80 and _st("타이멘")[2] == 50)
c.post("/api/alert-bulk", json={"kind": "threshold", "on": True, "threshold": 60, "overwrite": True, "species": ["무지개 송어"]})
check("기준점수 칸마다 '확인' 버튼", _al.count('class="a-ok tap"') == _al.count('class="a-th"'))
check("일괄 기준점수 '확인': 켜진 어종도 이 점수로", _st("무지개 송어")[2] == 60 and _st("타이멘")[2] == 50)
c.post("/api/alert-bulk", json={"kind": "threshold", "on": False, "species": ["무지개 송어"]})
c.post("/api/alert-bulk", json={"kind": "trophy", "on": False, "species": ["무지개 송어"]})
check("일괄 끄기", _st("무지개 송어") == (0, 0, None) and _st("타이멘")[0] == 1)
check("마이페이지에 어종별 알림 설정 진입 → 어종 화면 알림 모드(D-83)", 'href="/onboarding?mode=alert"' in c.get("/me").text
      and c.get("/me/alerts", follow_redirects=False).headers.get("location") == "/onboarding?mode=alert")
check("비로그인 어종별 알림 설정은 로그인으로", _guest.get("/me/alerts", follow_redirects=False).headers.get("location") == "/login")
check("트로피 설정 화면 반영", 'class="aw a-trophy on"' in c.get("/species/타이멘").text
      and 'class="aw a-trophy on"' in _al and 'class="aw a-trophy on"' not in c.get("/species/검은 잉어").text)
_cn.execute("INSERT INTO catches (species,weight_g,waterbody,bait,player,caught_date,first_seen) VALUES "
            "('타이멘', 55000, '퉁구스카', '스푼', 'newtrophy', ?, '2999-01-01 00:00:10')", (today,))
_cn.commit()
n, _ms = _cycle("2999-01-01 00:00:08")
check("트로피 알림(레어 미만)", n == 1 and _ms[0]["title"] == "타이멘" and _ms[0]["body"].startswith("트로피 1건 · 최고 55"))
_cn.execute("INSERT INTO catches (species,weight_g,waterbody,bait,player,caught_date,first_seen) VALUES "
            "('검은 잉어', 47000, '곰 호수', '옥수수', 'r3', ?, '2999-01-01 00:00:20'),"
            "('검은 잉어', 30000, '곰 호수', '옥수수', 't3', ?, '2999-01-01 00:00:20')", (today, today))
_cn.commit()
c.post("/api/alerts/검은 잉어", json={"trophy": True, "rare": True, "threshold": None})
n, _ms = _cycle("2999-01-01 00:00:15")
check("트로피+레어 둘 다 켜면 레어 1건만", n == 1 and _ms[0]["body"].startswith("레어 트로피 1건 · 최고 47"))
c.post("/api/alerts/검은 잉어", json={"trophy": True, "rare": False, "threshold": None})
n, _ms = _cycle("2999-01-01 00:00:15")
check("트로피만 켜면 레어도 트로피로 집계", n == 1 and _ms[0]["body"].startswith("트로피 2건 · 최고 47"))
c.post("/api/alerts/검은 잉어", json={"trophy": False, "rare": False, "threshold": None})
check("트로피·레어 모두 끄면 알림 없음", _cycle("2999-01-01 00:00:15")[0] == 0)
c.post("/api/alerts/검은 잉어", json={"rare": True, "threshold": None})
c.post("/api/alerts/타이멘", json={"trophy": False, "rare": False, "threshold": 50})
_cn.execute("DELETE FROM catches WHERE player IN ('newtrophy', 'r3', 't3')"); _cn.commit()   # 아래 검증은 활성도 알림만
_cn.execute("UPDATE push_subscriptions SET lang = 'en'"); _cn.commit()
_posted.clear()
_push.notify_cycle(_cn, "2999-01-01 00:00:06", _prev, _new)
_m = _json.loads(_decrypt(_posted[0][1]))
check("구독 언어로 알림 번역", _m["title"] == _i18n.translate_name("species", "타이멘", "en")
      and _m["body"].startswith("Activity 60.0 (alert at 50)"))
_status[0] = 410
_push.notify_cycle(_cn, "2999-01-01 00:00:06", _prev, _new)
check("410 응답이면 구독 삭제", _cn.execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0] == 0)
_cn.close()
os.environ.pop("RF4_VAPID_PRIVATE")

# 개인정보처리방침·회원 탈퇴(D-68)
check("GET /privacy 비로그인 공개", TestClient(app, base_url="https://testserver").get("/privacy").status_code == 200)
_del = TestClient(app, base_url="https://testserver", follow_redirects=False)
_del.post("/signup", data={"username": "byebye", "password": "secret123", "nickname": "byebye0"})
_del.post("/api/favorites/검은 잉어")
_del.post("/api/label/검은 잉어", data={"label": "활성", "window": "today", "waterbody": "곰 호수"})
_cn = sqlite3.connect("rf4.db")
_uid_bye = _cn.execute("SELECT id FROM users WHERE username = 'byebye'").fetchone()[0]
_cn.close()
r = _del.post("/me/delete", data={"password": "wrongpass1"})
check("탈퇴: 비밀번호 틀리면 /me로 되돌림", r.status_code == 303 and r.headers["location"] == "/me")
r = _del.post("/me/delete", data={"password": "secret123"})
check("탈퇴: 성공하면 메인으로·세션 쿠키 삭제", r.status_code == 303 and r.headers["location"] == "/"
      and _del.get("/me").status_code == 307)
_cn = sqlite3.connect("rf4.db")
check("탈퇴: 계정·즐겨찾기 삭제", _cn.execute("SELECT COUNT(*) FROM users WHERE id = ?", (_uid_bye,)).fetchone()[0] == 0
      and _cn.execute("SELECT COUNT(*) FROM favorites WHERE user_id = ?", (_uid_bye,)).fetchone()[0] == 0)
check("탈퇴: 제보는 계정 연결만 끊고 남김", _cn.execute("SELECT COUNT(*) FROM labels WHERE user_id = ?", (_uid_bye,)).fetchone()[0] == 0
      and _cn.execute("SELECT COUNT(*) FROM labels WHERE user_id = 0").fetchone()[0] >= 1)
_cn.close()

# 어종 아이콘(D-65) — 머리줄 파싱, 받아 둔 아이콘만 화면·/fish로 노출
import collector as _col, tempfile as _tmp, pathlib as _pl
_html = """<div class="records_subtable"><div class="row header"><div class="col fish"><div><div class="item_icon"
  style="background-image: url('//rf4game.kr/res/48x48/carp.png');"></div><div class="text">검은 잉어</div></div></div></div></div>"""
check("아이콘 파싱: 어종 → 공식 아이콘 주소", _col.parse_icons(_html) == {"검은 잉어": "https://rf4game.kr/res/48x48/carp.png"})
_col.ICON_DIR = _pl.Path(_tmp.mkdtemp())
check("아이콘 없으면 화면에 안 나오고 /fish는 404", "/fish/" not in c.get("/").text and c.get("/fish/검은 잉어.png").status_code == 404)
(_col.ICON_DIR / "검은 잉어.png").write_bytes(b"\x89PNG")
r = c.get("/fish/검은 잉어.png")
check("받아 둔 아이콘 서빙", r.status_code == 200 and r.headers["content-type"] == "image/png")
check("받아 둔 아이콘은 대시보드·상세·어종 목록에 표시", all('src="/fish/' in c.get(u).text for u in ("/", "/species/검은 잉어", "/onboarding")))

# 시간창 기억(D-73) — 고른 6h/24h를 쿠키로 남겨, 주소에 window가 없는 화면·다시 연 앱에서도 유지
_w = TestClient(app, base_url="https://testserver")
check("시간창 기억: 처음엔 24h", 'href="?window=today" class="tap on"' in _w.get("/").text)
_w.get("/?window=6h")
check("시간창 기억: 6h 고른 뒤 주소 없이 열어도 6h", 'href="?window=6h" class="tap on"' in _w.get("/").text
      and 'href="?window=6h" class="tap on"' in _w.get("/ranks").text and "/ranks?window=6h" in _w.get("/onboarding").text)
_w.get("/ranks?window=today")
check("시간창 기억: 24h로 되돌리면 24h", 'href="?window=today" class="tap on"' in _w.get("/").text)
check("시간창 기억: 이상한 값은 무시", c.get("/?window=bad").cookies.get("rf4_window") is None)

# 트로피·레어 기준 입력(D-92) — admin만 보이고 저장할 수 있음, 저장하면 그 어종 점수가 바로 바뀜
check("기준 입력: 일반 회원 화면엔 없음", 'id="th-form"' not in c.get("/species/붕어").text)
check("기준 입력: 일반 회원 저장 403", c.post("/api/thresholds/붕어", json={"trophy_g": 1, "rare_g": None}).status_code == 403)
_adm = TestClient(app, base_url="https://testserver")
_adm.post("/signup", data={"username": "admin", "password": "secret123", "nickname": "admin0"})
check("기준 입력: admin 화면엔 있음", 'id="th-form"' in _adm.get("/species/붕어").text)
check("기준 입력: 잘못된 값 400", _adm.post("/api/thresholds/붕어", json={"trophy_g": -5, "rare_g": None}).status_code == 400)
check("기준 입력: 없는 어종 404", _adm.post("/api/thresholds/없는어종", json={"trophy_g": 1, "rare_g": None}).status_code == 404)
import scoring as _sc
_before = _sc.stamp
check("기준 입력: admin 저장 200", _adm.post("/api/thresholds/붕어", json={"trophy_g": 1500, "rare_g": 2500}).status_code == 200)
_db = sqlite3.connect(os.environ["RF4_DB"])
check("기준 입력: DB 반영", _db.execute("SELECT trophy_g, rare_trophy_g FROM species_master WHERE species='붕어'").fetchone() == (1500, 2500))
_db.close()
check("기준 입력: 스토어 즉시 반영", _sc._store["today"]["붕어"]["n_trophy"] == 2 and _sc.stamp != _before)

# 언어 미선택 시 브라우저 언어(D-112)
_lc = TestClient(app, base_url="https://testserver")
check("브라우저 독일어 → 독일어 화면", 'lang="de"' in _lc.get("/", headers={"accept-language": "de-DE,de;q=0.9,en;q=0.8"}).text)
check("브라우저 중국어(대만) → 简体中文", 'lang="zh-CN"' in _lc.get("/", headers={"accept-language": "zh-TW,zh;q=0.9"}).text)
check("지원 안 하는 언어만 → 영어", 'lang="en"' in _lc.get("/", headers={"accept-language": "es-ES,es;q=0.9"}).text)
check("브라우저 언어 정보 없음 → 한국어", 'lang="ko"' in _lc.get("/").text)
_lc.cookies.set("rf4_language", "en")
check("고른 언어가 브라우저 언어보다 우선", 'lang="en"' in _lc.get("/", headers={"accept-language": "de-DE"}).text)

print("="*40)
print("실패", len(fails), "건" if fails else "— 전체 통과")
sys.exit(1 if fails else 0)
