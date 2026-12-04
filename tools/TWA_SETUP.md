# 앱(PWA·플레이스토어)과 푸시 알림 켜기 (D-61)

웹사이트를 그대로 안드로이드 앱으로 감싸고(TWA), 즐겨찾기 어종 알림을 웹 푸시로 보낸다.
서버 쪽은 키 두 개(환경변수)만 넣으면 되고, 앱 빌드는 PC에서 Bubblewrap으로 한다.

---

## 1단계 — 푸시 키(VAPID) 만들기 · 한 번만

PC나 Termux 어디서든 한 번 실행해 나온 문자열을 보관한다.

```bash
python -c "import base64;from cryptography.hazmat.primitives.asymmetric import ec;k=ec.generate_private_key(ec.SECP256R1());print(base64.urlsafe_b64encode(k.private_numbers().private_value.to_bytes(32,'big')).rstrip(b'=').decode())"
```

- 이 값은 비밀 키다. 저장소·문서에 올리지 않는다.
- **바꾸면 기존 구독이 전부 무효**가 되어 모든 사용자가 마이페이지에서 알림을 다시 켜야 한다. 한 번 정해 유지.

## 2단계 — 태블릿(Termux) 서버에 반영

```bash
cd ~/rf4site && git pull
pkg install python-cryptography     # cryptography는 반드시 Termux 패키지로 (pip 휠은 깨짐, 아래 참고)
pip install -r requirements.txt
echo "export RF4_VAPID_PRIVATE='<1단계 문자열>'" >> ~/.bashrc && source ~/.bashrc
python app.py
```

- RF4_VAPID_PRIVATE가 없으면 서버는 정상 기동하되 알림 기능만 꺼진다(마이페이지·어종 상세의 알림 UI가 숨겨짐).
- **cryptography는 pip로 설치하지 않는다.** pip가 받은 휠은 Termux의 파이썬과 맞지 않아 `ImportError: dlopen failed: cannot locate symbol "PyBaseObject_Type"`로 실패한다(12-05 실제 장애). 이미 pip로 깔렸다면 `pip uninstall -y cryptography && pkg install python-cryptography`. pkg로 먼저 깔아 두면 `pip install -r requirements.txt`는 설치된 것으로 보고 건너뛴다.
- cryptography를 못 불러와도 서버는 정상 기동하고 알림 기능만 꺼진다(D-66). 로그에 `[푸시 꺼짐]`이 찍히면 위 명령으로 고친다.
- 확인: 안드로이드 크롬으로 rf4trends.com 접속 → 마이페이지에 '푸시 알림' 카드가 보이면 성공.

## 3단계 — 폰에서 PWA로 먼저 써 보기

1. 안드로이드 크롬으로 rf4trends.com 접속 → 메뉴 → **홈 화면에 추가(앱 설치)**
2. 설치된 앱에서 로그인 → 마이페이지 → **이 기기에서 알림 켜기** → 권한 허용
3. 즐겨찾기한 어종 상세 → '알림' 줄에서 레어 트로피 체크 / 활성도 기준 점수 입력 (바뀔 때 바로 저장)
4. 다음 수집 사이클(최대 15분)부터 조건이 맞으면 알림이 온다. 알림을 누르면 그 어종 상세가 열린다.

알림 규칙:
- **레어 트로피**: 이번 사이클에 새로 수집된 기록 중 레어 기준 이상이 있으면 1회.
- **활성도**: 24h 시간창 점수가 기준을 **아래에서 위로 넘는 순간** 1회. 계속 위에 있으면 다시 안 보낸다.
- 즐겨찾기를 해제한 어종은 설정이 남아 있어도 알림이 오지 않는다.
- 서버 재시작 직후 첫 사이클은 비교할 직전 점수가 없어 활성도 알림을 건너뛴다.

## 4단계 — 플레이스토어용 앱(TWA) 빌드 · PC에서

준비: Node.js(LTS), JDK 17. Bubblewrap이 처음 실행 때 안드로이드 SDK 설치를 물어보면 Yes.

```bash
npm i -g @bubblewrap/cli
mkdir rf4trends-twa && cd rf4trends-twa
bubblewrap init --manifest https://rf4trends.com/manifest.webmanifest
```

init 질문에서 꼭 맞출 것:
- **Application ID(패키지명)**: `com.rf4trends.twa` — 서버(app.py `TWA_PACKAGE`)와 같아야 한다.
- **알림 위임**: init 후 생기는 `twa-manifest.json`에서 `"enableNotifications": true`인지 확인(기본값 true) — 웹 푸시가 크롬이 아니라 앱 이름·아이콘으로 뜨게 한다.
- **서명 키(keystore)**: 새로 만들고 파일과 비밀번호를 안전하게 보관(잃어버리면 업데이트 불가).

```bash
bubblewrap build          # → app-release-bundle.aab (스토어 업로드용), app-release-signed.apk (폰 직접 설치 테스트용)
keytool -list -v -keystore android.keystore   # 업로드 키의 SHA-256 지문 확인 (keytool은 JDK에 포함)
```

## 5단계 — 사이트와 앱 연결(assetlinks)

앱이 주소창 없이 전체화면으로 뜨려면 서버가 앱 서명 지문을 공개해야 한다.

1. 플레이 콘솔에서 앱 만들기 → 테스트(비공개 테스트)에 `.aab` 업로드
2. 플레이 콘솔 → **테스트 및 출시 → 앱 무결성 → 앱 서명**에서 '앱 서명 키 인증서'의 **SHA-256** 복사
3. 태블릿에 두 지문을 쉼표로 넣고 재시작 (플레이 서명 키 + 4단계 업로드 키 — 후자는 apk 직접 설치 테스트용)

```bash
echo "export RF4_TWA_SHA256='<플레이 SHA-256>,<업로드 키 SHA-256>'" >> ~/.bashrc && source ~/.bashrc
python app.py
```

4. 확인: https://rf4trends.com/.well-known/assetlinks.json 에 두 지문이 보이면 성공.
   앱 상단에 주소창이 보이면 지문이나 패키지명이 어긋난 것.

## 6단계 — 출시

- 플레이 콘솔 '앱 콘텐츠'에 넣을 주소(D-68): 개인정보처리방침 `https://rf4trends.com/privacy`, 계정 삭제 `https://rf4trends.com/privacy#delete`.
- 신규 개인 개발자 계정은 **비공개 테스트에 테스터 12명 이상, 14일 연속 참여** 후 프로덕션 신청 가능.
- 웹을 고치면 앱도 그대로 바뀐다. 앱 재빌드는 아이콘·이름·패키지 설정을 바꿀 때만 필요.
- 아이콘은 `rf4site/static/icon-*.png`(D-68). 바꾸면 PWA는 자동 반영, TWA는 `bubblewrap update && bubblewrap build` 후 재업로드.
