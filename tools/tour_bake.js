// 첫 방문 소개(D-110) 이미지 굽기 — _tour_draw.html 화면(원본 캡처 + 박스·선·말풍선)을
// 언어·테마·기기별로 찍어 rf4site/static/tour/<언어>/<장면>-<pc|m>-<light|dark>.webp 한 장으로 저장한다.
// 준비: RF4_TOUR_BAKE=1로 서버를 띄운다(비로그인 홈에서 소개가 뜨는 상태). 실행: node tour_bake.js [서버 주소]
// 필요: playwright, python3 + Pillow(webp 변환)
const { chromium } = require('playwright');
const { execFileSync } = require('child_process');
const fs = require('fs'), os = require('os'), path = require('path');

const BASE = process.argv[2] || 'http://127.0.0.1:8000';
const LANGS = ['ko', 'en', 'ru', 'zh-CN', 'ja', 'de', 'pl', 'fr'];
const OUT = path.join(__dirname, '..', 'rf4site', 'static', 'tour');
const TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'tour-'));
const DEVS = [['pc', { width: 1440, height: 900 }], ['m', { width: 390, height: 844 }]];

(async () => {
  const b = await chromium.launch();
  for (const lang of LANGS) for (const theme of ['light', 'dark']) for (const [dev, vp] of DEVS) {
    const ctx = await b.newContext({ viewport: vp, deviceScaleFactor: 2, colorScheme: theme, isMobile: dev === 'm', hasTouch: dev === 'm' });
    await ctx.addCookies([{ name: 'rf4_language', value: lang, url: BASE }]);
    const p = await ctx.newPage();
    await p.goto(BASE + '/'); await p.waitForLoadState('networkidle');
    await p.addStyleTag({ content: '.tour-x { visibility: hidden; }' });   // 팝업 닫기 버튼이 이미지에 찍히지 않게
    const imgs = ['intro', 'species', 'me', 'alerts', 'app'];
    for (let k = 0; k < imgs.length; k++) {
      await p.waitForFunction(() => [...document.querySelectorAll('.tour-stage img')].every(i => i.complete));
      await p.waitForTimeout(400);   // 넘김 애니메이션이 끝날 때까지
      await p.locator('.tour-stage').screenshot({ path: path.join(TMP, `${lang}__${imgs[k]}-${dev}-${theme}.png`) });
      await p.click('.tour .next');
    }
    await ctx.close();
  }
  await b.close();
  execFileSync('python3', ['-c', `
import os, sys
from PIL import Image
tmp, out = sys.argv[1], sys.argv[2]
for f in sorted(os.listdir(tmp)):
    lang, name = f[:-4].split('__')
    os.makedirs(os.path.join(out, lang), exist_ok=True)
    Image.open(os.path.join(tmp, f)).convert('RGB').save(os.path.join(out, lang, name + '.webp'), 'WEBP', quality=80)
`, TMP, OUT], { stdio: 'inherit' });
  fs.rmSync(TMP, { recursive: true });
})();
