# CLAUDE.md — RF4 트렌드 프로젝트 가이드

이 문서는 모든 작업(매니저·구현·검수)이 공유하는 기준이다. 세션 시작 시 자동으로 읽힌다.

## 프로젝트 한 줄 요약

러시안피싱4(RF4) 공식 주간기록(rf4game.kr)을 10분마다 수집·누적해, 등록한 선호 어종의 **활성도**(지금 잘 잡히는지)를 접속 즉시 추천하는 개인 대시보드. 1인 개발·운영(박지원).

## 세션 시작 시 — 반드시 읽을 문서

이 CLAUDE.md(자동 로드)만으론 최근 작업 맥락이 부족하다. 작업 시작 전 다음을 읽는다:

- **PRD.md 전체** — D-번호별 결정 로그(무엇을·왜). 다음 D-번호를 정확히 이어가려면 필수.
- **README.md의 "개발 변천사 (패치노트)" 섹션** — 시간순으로 무엇이 바뀌었는지 빠짐없이 훑는 용도. 패치 흐름·현재 코드 상태를 파악하는 데 EXPERIENCES.md보다 적합(EXPERIENCES는 전부가 아니라 의미 있는 판단 몇 개만 선별해 깊게 다루는 문서라 흐름 파악용이 아님).
- **EXPERIENCES.md는 선택적으로** — 특정 결정의 "왜 그렇게 판단했나"가 궁금할 때만 참고.

## 아키텍처

- **단일 프로세스**: `app.py` 하나가 FastAPI 웹서버 + 10분 수집 스레드 + 하루 1회 정리를 다 돌린다.
- **스택**: Python 3.12, FastAPI, Jinja2, SQLite(WAL), BeautifulSoup, bcrypt, itsdangerous
- **배포**: 안드로이드 태블릿(Termux 상시 구동) + Cloudflare Named Tunnel → rf4trends.com
- **모듈 경계** (rf4site/):
  - `app.py` — 라우트·서버·백그라운드 스레드. DB 경로는 `RF4_DB` 환경변수(미설정 시 `BASE_DIR/rf4.db`)
  - `collector.py` — 주간기록 파싱·누적 (30개 게시판, 403/429 백오프). 어종 아이콘(D-65)도 여기서 받아 `fish_icons/`(런타임 캐시, 커밋 안 함)에 저장 — 화면은 `fish_icon()` 템플릿 전역과 `/fish/{어종}.png`로 사용
  - `scoring.py` — 활성도 계산. RandomForest 분류 모델(D-43) 호출 + 피처 조립. 모델 자체는 `model.py`(순수 파이썬 추론, 태블릿엔 sklearn 무의존) + `model_data.json`(아티팩트, PC의 `tools/train_model.py`로 생성)
  - `labels.py` — 라벨 수집 + 활성도 스냅샷 박제 (ML 학습 데이터)
  - `auth.py` — 회원 인증
  - `maintenance.py` — 7일 초과분을 archive.db의 bait_records로 분리
  - `push.py` — 웹 푸시 알림(D-61). 구독·어종별 알림 설정 테이블, 수집 사이클 끝 `notify_cycle` 판정. RFC 8291/8292 직접 구현(pywebpush 미사용). 키는 `RF4_VAPID_PRIVATE`, 없으면 기능 꺼짐
  - `static/` — PWA manifest·서비스워커(`/sw.js`로 루트 서빙)·아이콘. TWA 빌드·출시는 tools/TWA_SETUP.md
  - `templates/` — base/dashboard/species/login/onboarding/me/ranks/translate + 공통 조각(`_app_head`·`_tabbar`·`_alert_buttons`·`_alert_list` 등)

## 디렉토리 구조

```
rf4trends/
├── README.md, PRD.md, SCREENS.md   # 포트폴리오·기획 문서 (루트)
├── PATCHNOTE_STYLE.md              # 패치노트 작성 형식
├── screenshots/                     # 소개용
├── rf4site/                         # 실제 서비스 핵심만
└── tools/                           # 개발용 (test_*.py, TERMUX_SETUP.md)
```

테스트는 `tools/`에서 실행 (sys.path로 rf4site 참조, RF4_DB 환경변수로 DB 격리):
```bash
cd tools && python test_app.py && python test_auth.py && python test_labels.py && python test_scoring.py
```

## 핵심 설계 원칙 (반드시 지킬 것)

1. **시간은 UTC 단일 기준.** 저장·필터·계산은 전부 UTC, 사람이 보는 표시만 KST 변환. first_seen은 **공백 구분자**(`YYYY-MM-DD HH:MM:SS`)로 저장 — T 구분자(isoformat)로 저장하면 SQLite `datetime('now')`와 문자열 비교가 깨진다(과거 D-37 버그).

2. **수역(낚시터)별 독립 집계.** 게임이 수역별로 독립적으로 돌아가므로, 같은 어종도 수역마다 따로 점수를 낸다. 합산 보정은 자의적 왜곡이라 하지 않는다. 대표값 = 최고 활성도 수역.

3. **"코드버그 vs 기능문제" 구분.** 코드가 잘못된 것(→코드 수정)과, 코드는 맞지만 데이터·설계 특성상 생긴 현상(→코드 안 건드림)을 명확히 나눈다. PRD/CHANGELOG에 태그로 분류.

4. **추천 로직(scoring.py)은 교체 가능하게.** 활성도는 RandomForest 분류 모델(D-43)이 맡는다. 모델 자체가 다시 바뀌어도(예: 라벨이 더 쌓여 LightGBM 등으로) `model.py`만 교체하면 되도록, 점수 로직을 한곳에 모으고 다른 곳(특히 JS)에 중복시키지 않는다. **학습은 PC에서만, 추론은 태블릿에서 순수 파이썬으로** — Termux(ARM)엔 sklearn 설치가 불가능해(TUR에 패키지 없음, pip 소스빌드 비현실적) 모델을 JSON으로 export해 의존성 없이 추론한다.

5. **스캐폴딩 패턴 선호.** 권한 토글 등은 값 변경보다 "코드 일부만 지우면 되돌아가는" 구조로 남긴다 (예: `if not (is_admin or not is_admin)`).

## 작업 방식 (이 프로젝트의 일하는 법)

- **결정은 PRD.md에 D-번호로 기록.** 무엇을·왜 + 근거. 현재 D-117까지 있음(D-115·116은 진행 중인 다른 작업 몫). 새 결정은 다음 번호로.
- **패치노트는 PATCHNOTE_STYLE.md 형식으로.** 업데이트 내역을 md에 쓸 때(README 개발 변천사 등)는 `[태그]` + **한 줄 제목** + 대시 불릿 구조를 지킨다. 제목 줄에 설명을 이어붙이지 않는 것이 핵심.
- **판단의 서사는 EXPERIENCES.md에 기록.** PRD가 "개별 결정"이라면 EXPERIENCES.md는 "결정들이 어떻게 연결됐나"의 이야기 — 기능을 만들었더니 실제 문제가 드러났고, 과거 기능과 상충해 어떤 근거로 풀었고, 그게 다음으로 어떻게 이어졌는지. 포트폴리오에서 사고력을 보여주는 핵심 자료. 의미 있는 판단/상충이 있을 때만(사소한 건 PRD로 충분).
- **코드 변경 후 반드시 네 스위트 통과 확인.** (tools에서: test_app·test_auth·test_labels·test_scoring)
- **surgical 변경.** 요청한 것만 건드린다. 인접 코드·주석·포맷을 "개선"하지 않는다. 내 변경으로 생긴 잔재(미사용 import 등)만 정리한다. 기존 죽은 코드는 발견하면 보고만, 멋대로 지우지 않는다.
- **단순함 우선.** 요청 안 한 기능·추상화·유연성·방어코드를 넣지 않는다. senior 엔지니어가 "과하다"고 할 코드면 다시 쓴다.
- **검증 가능한 성공 기준으로 작업.** "검증 추가"가 아니라 "이 입력에 이 결과가 나오는 테스트를 통과시킨다".
- **주석은 코드와 함께 갱신한다.** 기능 변경 시 관련 주석·docstring·화면 안내 문구가 낡지 않는지 같이 본다. 감사·검수 때 주석은 근거가 아니라 검증 대상 — 실동작(특히 템플릿의 실제 소비 여부)과 대조한다. (D-47 교훈: species_detail 주석이 "집계는 초기값으로 쓰임"이라 거짓말해 죽은 코드를 3번의 검토가 놓침)
- **데이터 출처는 공식(rf4game.kr)만.** 사설 사이트(rf4kr.com, rf4-stat 등)는 코드·문서 어디에도 언급하지 않는다.
- **문서는 한국어로.**

## 함정 메모 (실수하기 쉬운 것)

- **first_seen 포맷**: 반드시 공백 구분자. isoformat(T) 쓰면 시간 필터 깨짐.
- **실데이터 DB로 테스트 시 admin 계정 충돌**: 업로드된 운영 DB엔 이미 'admin'이 있어 signup 400/login 401이 난다. 새 유저명(예: tester99)으로 가입할 것. 유저명이 너무 짧으면(t1 등) validation에 걸린다. 가입엔 닉네임도 필수(D-52) — 기존 닉네임과 겹치면 400.
- **secure 쿠키(D-52)**: 세션·플래시 쿠키가 secure라 http로는 로그인이 유지 안 된다. 테스트는 TestClient에 base_url="https://testserver" 필수, 로컬 브라우저 확인이 필요하면 auth.COOKIE_SECURE를 임시로 False(운영은 항상 True).
- **tojson 한글**: app.py에서 `templates.env.policies["json.dumps_kwargs"] = {"ensure_ascii": False, ...}` 설정으로 한글이 HTML에 그대로 보이게 함.
- **운영 DB는 함부로 건드리지 않는다**: 계산 방식·표시만 바꾸는 변경은 DB 스키마를 안 건드린다. 마이그레이션이 필요하면 일회성은 코드에 박지 말고 수동 명령으로 안내(단일 운영 환경이므로).
- **어종의 원천은 species_master**(D-46, trophies는 폐기됨): 트로피 CSV는 species_master가 비었을 때만 시드 로딩(app.py `_load_species_master`) — 게임 패치로 새 어종이 생기면 수집 루프가 기준값 NULL로 자동 등록하고(D-91) 서버 로그에 경고를 남긴다 — 트로피·레어 기준은 admin 계정으로 어종 상세에서 입력(D-92)해야 점수가 나온다. species_waterbodies(서식 수역 맵)는 수동 시드·수동 보정 — 자동 누적 안 함.

## 현재 상태 / 다음 할 일

- **방금 끝남**: 밑밥 조합 스크린샷 번역(D-117 — `/translate`, OCR·매칭은 브라우저 `static/groundbait.js`(Tesseract.js CDN), 번역표 `static/groundbait_dict.js`는 `tools/groundbait_proto/build_dict.py`로 생성, 진입은 PC 헤더 '번역' 버튼만). 그 전: 희귀 어종 활성도(D-114 — scoring `_score_from_rows`의 MIN_SAMPLE(5건) 문턱은 트로피·레어가 1마리라도 있으면 건너뛰고 모델이 판정). 그 전: 첫 방문 소개 앱 설치 안내 5페이지 + 구운 이미지의 X 중복 수정(D-113 — tour_bake.js가 `.tour-x`를 숨기고 찍음, 굽는 페이지 목록 `imgs`에 'app'). 그 전: 첫 방문 소개 한 장짜리 이미지(D-112 — `_tour.html`은 `static/tour/<언어>/` 이미지만 띄우고 열 때 4장 미리 받음. 문구·박스를 바꾸면 `_tour_draw.html`을 고치고 `RF4_TOUR_BAKE=1` 서버에 `tools/tour_bake.js`로 다시 굽는다. 언어 쿠키가 없으면 `i18n.language`가 Accept-Language로 고르고, 지원 안 하면 en, 헤더 없으면 ko). 그 전: 모바일 홈 목록 사진 칸 배경 진하기(D-111 — dashboard.html 모바일 `@media` 안 `#cards .st-strong .sq.pic` 32%·`.st-active` 28%, PC 전체는 그대로). 그 전: 첫 방문 소개 팝업(D-110 — `templates/_tour.html`을 dashboard.html 끝에서 `show_tour`일 때 include, 캡처는 `static/tour/`, 박스 좌표 %는 _tour.html 안 `boxes`, `users.tour_seen`(기본 0, 닫으면 1)·`POST /api/tour-seen`, 비로그인은 `rf4_tour` 쿠키). 그 전: 버튼 즉시 반응(D-109 — 즐겨찾기 별·알림 스위치·내 정보 설정은 화면 먼저, 저장 실패 시 되돌림. me.html 6h | 24h `.thumb` 미끄러짐, 기준점수 칸 40px·숫자 화살표 숨김). 그 전: 홈 첫 화면 깜빡임 제거(D-108 — dashboard.html `.dash` 바로 뒤 인라인 스크립트로 `libFold` 선적용, 로그인 시 `.dash.boot`가 첫 apply() 전까지 내 어종 목록의 즐겨찾기 아닌 줄을 CSS로 숨김, 자동 새로고침 복원 중엔 `html.rf4-keep`로 body 숨김 — _app_head가 붙이고 _app_script가 뗌). 그 전: 푸시 알림 6h/24h·기본 기준점수(D-107 — push.py `alert_prefs` 테이블·`get_prefs`, `notify_cycle`이 사용자별 시간창, `POST /api/alert-prefs`, me.html '활성도 점수 기준'·'기본 기준점수' 줄, 꺼진 어종 칸은 `alert_default`, 일괄 줄 문구 '모두'). 그 전: 수집 주기 10분 + 9~11분 지터 + 403/429 시 30분→60분→2시간 대기(D-106 — app.py `_collect_loop`의 `blocks`, `collector.collect`가 막히면 True, `labels.REREPORT_UPDATE_MIN` 10). 그 전: PC 내 어종 사진 칸 배경 진하기(D-105 — dashboard.html `#mcards .st-strong .sq.pic` 32%·`.st-active` 28%, 탐색은 `_app_head.html` `.sq.pic` 기본 16%). 그 전: 다크모드 배경 남색 톤(D-104 — _app_head.html 다크 토큰 `--bg` #0d141d·`--surface` #141e2a·`--surface-2` #1a2736·`--line` #243447, PC·모바일 모두, 글자·상태색 그대로). 그 전: PC 내 어종 줄 두 줄 배치(D-103 — dashboard.html `#mcards`만, 1줄 이름·수역…`.rsc`, 2줄 `.bt`…`.s2`, 별 `.fav`는 1~2줄 가운데). 그 전: 내 어종 맵 알약 서식 맵 기준 수정(D-102 — 알약 키는 맵 원문 이름, `mpaint()`가 `#mcards` 줄을 켠 맵의 `by_water` 값으로 공용 `paint()`로 다시 그림). 그 전: PC 홈 전체 목록 접기·펴기 + 내 어종 미끼 글자색(D-101 — dashboard.html, `.lfold` 사이드바 아이콘 버튼 하나를 base.html `{% block head_btn %}`으로 헤더 언어 선택 왼쪽에, 접으면 `.dash.lfolded`로 왼쪽 열 숨기고 grid `1fr 320px`, 상태는 localStorage `libFold`. `#mcards .row .bt`는 `--text`색). 그 전: 내 어종 맵 알약 끌어서 순서 바꾸기·접기(D-100 — dashboard.html, 순서는 localStorage `mwbOrder`(맵 원문 이름), 접기는 `mwbFold`, `.mfold`는 `.mwb` 안 float, 알약 max-width 140px …). 그 전: 내 어종 맵 알약 인게임 순서(D-99 — dashboard.html `MORDER` 배열, 없는 맵은 뒤에 이름순). 그 전: 재학습 파이프라인 정비(D-98 — tools/train_model.py에 DB 경로만 바꿔 실행, 덮어쓰기 전 지금 모델 vs 새 모델을 지금 모델 trained_at 이후 제보로 비교해 낮으면 보류(`--force`), 관리자 제보 ADMIN_WEIGHT=5·source NULL은 관리자). 그 전: 선택 모드 일괄 별 낙관적 갱신(D-97 — dashboard.html `.selfav` 클릭 시 `mark()`로 먼저 바꾸고 요청은 뒤에서, 실패한 어종만 되돌림). 그 전: PC 홈 내 어종 맵 토글 알약(D-96 — dashboard.html, `.mcol .lib-head` 안 `.mwb`를 apply()가 내 어종 줄의 `.wb` 대표 맵으로 이름순 다시 그림, 켠 맵들만 표시·다 끄면 전부). 그 전: PC 홈 활성도 단계 색 표시(D-94 — dashboard.html, 전체 `#cards`는 점수 상태색 알약, 내 어종 `#mcards`는 줄 왼쪽 상태색 막대 `::before`)와 즐겨찾기 여러 개 선택(D-95 — 줄 별 Shift+클릭 범위, 칩 줄 `.selbar` 체크 → `.lib.selecting` 선택 모드(줄 클릭·Shift·드래그), 일괄 별 `.selfav`는 늘 맨 오른쪽). 그 전: 맵 필터 비활성 어종 포함(D-93 — `by_water`에 비활성 맵 + 서식 수역 맵(`_EMPTY_WATER`), 화면은 그 맵 비활성 줄을 dim·점수 없이, 활성 먼저 정렬). 그 전: 관리자 트로피·레어 기준 입력(D-92 — admin일 때만 species.html `#th-form`, `POST /api/thresholds/{name}`, 저장 후 `scoring.refresh_species`로 그 어종만 스토어 교체). 그 전: 새 어종 자동 등록(D-91 — 수집 루프가 species_master에 없는 어종을 기준값 NULL로 INSERT + species_waterbodies 채움, 서버 로그만 경고. 기준 없는 어종은 기록만 보이고 점수 없음, 상세는 '트로피 - · 레어 -'). 그 전: 언어 8개 확장(D-90 — ja·de·fr·pl 추가, 어종·수역·미끼 이름은 공식 기록 사이트 8곳 표기, 미끼 빈 칸은 영어 폴백). 그 전: 화면 자동 새로고침(D-89 — `scoring.stamp` + `GET /api/stamp`, 홈·순위·상세 body `data-live`, _app_script가 1분마다·다시 볼 때 확인해 다르면 `[data-keep]` 상태·스크롤을 sessionStorage에 담고 reload). 그 전: 맵 선택 상자 앱 스타일 드롭다운(D-88 — dashboard.html `.wbsel` 안 `.wbbtn` 버튼 + `.wbmenu` 카드 목록, select 제거). 그 전: PC 홈 내 어종 목록 넘침 수정(D-87 — `.mcol`이 `display: block`으로 `.lib`의 세로 flex를 덮어써 안쪽 스크롤이 안 먹던 것, `display: flex`로). 그 전: 2미끼 조합 쉼표 표시(D-86 — i18n.translate_name이 `;`를 `, `로, 저장 원문은 그대로). 그 전: PC 홈 전체 목록 맵 필터(D-85 — `score_species` 카드에 `by_water`, dashboard.html `#wbf` 선택 상자가 `#cards` 줄을 그 맵 값으로 바꿔 끼우고 재정렬, 모바일은 `.wbsel` 숨김). 그 전: 내 정보 '앱 설치' 버튼(D-84 — me.html만, 안드로이드 `beforeinstallprompt` → `prompt()`, iOS는 공유→홈 화면에 추가 안내, standalone이면 숨김). 그 전: 어종 화면 알림 모드(D-83 — onboarding.html '즐겨찾기 | 알림' 전환, 알림 목록은 `_alert_list.html` 조각(alerts.html 삭제), `/onboarding?mode=alert`, `/me/alerts`는 리다이렉트). 그 전: PC 전체 목록 사이드화 + 어종 관리 진입점 정리(D-81 — PC grid `340px 1fr 320px`, 전체는 `.lib:not(.mcol)` 바탕 없음·`#cards` 줄 한 줄. base.html `nav_btn` 기본값 비움(PC 헤더 어종 관리 없음), 모바일 홈 `.lib-head a` 숨김 — 진입은 하단 어종 탭, 태블릿 폭만 홈 링크) + 모바일 레이아웃 버그 2건(D-82 — 홈 `.lib { overflow-x: clip }`, 상세 하단 여백은 `body.page-detail`). 그 전: PC 홈 목록 안쪽 스크롤(D-80 — 1024px 이상 `.lib`는 세로 flex, `.lib > .grp`만 스크롤, ::-webkit-scrollbar로 6px 막대 — scrollbar-width/color를 함께 주면 Chrome 121+에서 ::-webkit-scrollbar가 무시되니 Firefox용은 @supports로만. 카드 안 '어종 관리'는 PC에서 숨김). 그 전: PC 홈 3열(D-79 — dashboard.html만, 1024px 이상에서 grid `42fr 52fr 320px`, 왼쪽 전체(#cards, scope는 PC에서 늘 all)·가운데 내 어종(#mcards, 줄 HTML은 `rows_html` 한 번 그려 재사용)·오른쪽 뜨는 어종+순위 패널. 별은 `mark()`로 두 목록 동기화). 그 전: PC 홈 목록 줄 재구성 + 줄 별(D-78 — dashboard.html만, 760px 이상에서 줄을 5칸 grid로(`.mid`·`.s`는 display: contents), 별 `.fav`는 row[data-mine]로 상태 표시). 그 전: 홈 목록 어종 검색(D-77 — dashboard.html만, 화면에서 거름. 모바일은 `.lib.qopen`이면 제목 줄 위에 겹친 `.lsearch`가 펼쳐짐). 그 전: 로딩 중과 실제로 없음 구분(D-76 — 수집 루프 시작 시 수집 전에 refresh_scores 1회, '지금 뜨는 어종'은 비면 집계 중 문구만, 홈 '전체'는 `scores_ready`가 거짓이면 집계 중). 그 전: 홈 목록 밀어서 즐겨찾기(D-74 → D-75 — dashboard.html만, 밀면 56px 열리고 별 버튼을 눌러 토글, 별 층 `.swipe-fav` 하나를 밀리는 줄 뒤로 옮겨 씀). 그 전: PC 어종 상세 상단 정리(D-67 — 히어로를 왼쪽 열 안으로, 1200px 이상에선 한 줄, 알림 카드는 오른쪽 열 맨 위. 모바일은 `.col`이 display: contents라 순서 그대로). 그 전: 모바일 iOS 스타일 개편(D-64 — 모바일 전용 토큰·묶음 목록 `.grp`·큰 제목이 줄어드는 상단 바·iOS 스위치·설정식 마이페이지, 스위치 CSS는 `_app_head.html`)과 어종 아이콘(D-65). 그 전: 안드로이드 앱·푸시(D-61), C안 화면 개편(D-62), 어종별 알림 세분화(D-63). 그 전: 어종 관리·상세 내비게이션 UX 3종(D-56) — 어종 상세의 '선호에 추가'를 항상 보이는 '즐겨찾기' 토글로 교체(POST/DELETE 왕복), 헤더 우측 버튼이 페이지에 따라 전환(어종 관리 페이지에선 '대시보드 보기', 그 외에선 '어종 관리' — base.html `{% block nav_btn %}`), 온보딩 하단 고정 바 제거(카운트는 검색창 아래로) + 어종 목록의 어종명 클릭 시 상세로 이동. 그 전(D-52~55는 배포 완료): 활성도 사전계산 구조 전환(D-53 — 15분 수집 사이클 끝에 전 어종 계산해 인메모리 스토어 scoring._store에 원자 교체, 요청은 `cached_card` 조회, 비면 즉석 계산 폴백. 상세·라벨 스냅샷은 즉석 계산 유지), 4번째 패널 '지금 뜨는 어종'(D-54 — `top_active`는 스토어만 읽고 폴백하지 않음, 비면 집계 중 안내(D-76)), 안내 문구 2종 + 테스트 `sys.exit` 종료 코드(D-55), 보안·계정 정비 1차(D-52 — 세션 버저닝, 가입 닉네임 필수, RF4_SECRET 필수, secure 쿠키 등), 리더보드 옆 어종 집계 패널 2종(D-51), 마이페이지·닉네임·리더보드(D-50), 미끼 패밀리 정규화 피처(D-49), 서식 수역 맵 화면 반영(D-48). 함께 정립(07-28): 패치노트 작성 형식(PATCHNOTE_STYLE.md)과 README 개발 변천사 전면 재작성.
- **다음 예정**: 라벨을 더 쌓으며 모델 품질 관찰, 충분히 늘면 재학습(`tools/train_model.py`) — family_consistency가 그때 처음 모델에 반영됨. 리더보드는 활동량(횟수) 기준의 1단계 — 라벨이 더 쌓이면 스냅샷 "가치" 기반 점수제 전환 검토(D-50이 예고). D-45가 기록만 남긴 항목들(죽은 컬럼·테이블, state/score 이원화, db() 매 요청 초기화, 로그인 속도제한 등)도 각각 필요 시 새 D-번호로. 전체 검수(07-14)의 보류 항목: 수집 헬스 체크(사이클 생존과 데이터 갱신을 구분 — SCREENS.md 0장 "24시간 경과 시 경고색" 스펙이 미구현, base.html `.meta.stale` CSS만 잔존), DB 백업 루틴(sqlite3 .backup — labels가 유일한 복구 불가 자산), requirements 버전 고정, 회원가입 속도제한(악용 관찰 시).

## 에이전트 팀 구성

작업은 역할별 에이전트로 나뉜다. `/feature`로 신기능 워크플로우를 돌린다.

- **매니저(메인)** — 사용자와 직접 대화. 기획·설계, 검수 결과 검토, 배포 결정 오케스트레이션. 위임하지 않고 직접 함.
- **coder** — 확정된 설계를 surgical하게 구현. 자동 위임(구현 단계).
- **reviewer** — 모든 코드 변경 후 자동 검수. 빠짐없이 보고하되 수정·커밋·처리결정은 안 함.
- **frontend-designer** — UI 미적·UX 설계. UI 얽힌 기능에서 매니저가 설계 단계에 호출하거나 사용자가 직접 부름. 공식 `frontend-design` skill을 참고 자료로 활용(설치 시).

문서 작업(PRD 기록, README 패치노트, 이슈 정리)은 **매니저가 직접** 한다 — 별도 작가 에이전트를 두지 않는다(매니저가 방금 한 작업의 맥락을 그대로 갖고 쓰는 게 더 정확).

호출 기준: 코드 구현→coder, 검수→reviewer(자동), 화면 디자인→frontend-designer, 글쓰기·문서→매니저 직접. 작은 변경은 매니저가 바로 처리.

**참고 — skill vs agent**: `frontend-design`은 skill(디자인 지식·가이드), `frontend-designer`는 agent(그 일을 하는 담당자). 충돌 아니라 보완 — 에이전트가 skill을 참고해 일한다. skill 설치: `npx skills add https://github.com/anthropics/skills --skill frontend-design` (Claude Code에서 직접 실행).

## 배포 규칙 (중요)

**어떤 작업도 사용자의 명시적 최종 승인 없이 `git add/commit/push`를 실행하지 않는다.** 검수 통과 → 사용자 검토 → 수정 → 사용자가 "배포" 승인 → 그제서야 커밋. 중간 수정은 작업 트리에만 둔다(사소한 오류까지 커밋 히스토리에 남기지 않는다). 푸시와 태블릿 반영은 사용자 본인이 실행하므로, 명령을 정리해 안내만 한다.
