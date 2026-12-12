// 밑밥 조합 스크린샷 번역 (/translate). 브라우저에서 OCR(Tesseract.js) → 번역표(groundbait_dict.js)와 유사도 매칭.
// 원형은 tools/groundbait_proto/index.html. 서버(태블릿)는 정적 파일만 내준다.
'use strict';
(() => {
const DICT = window.RF4_DICT, LABELS = window.RF4_LABELS;
const TESS_LANG = { ko: 'kor', ru: 'rus', cn: 'chi_sim' };
const ROLES = ['base', 'feed', 'sinking', 'popup', 'pellet', 'attractant'];
const ALLOWED = { base: ['base'], feed: ['feed', 'pellet'], sinking: ['sinking'], popup: ['popup'], pellet: ['pellet', 'feed'], attractant: ['attractant'] };
const ADDITIVE_CATS = ['feed', 'pellet', 'sinking', 'popup'];
const root = document.getElementById('gb');
const TGT = root.dataset.tgt, ROLE_NAME = JSON.parse(root.dataset.roles);

let src = 'ru', img = null, crop = null, worker = null, workerLang = null, busy = false;
try { const s = localStorage.getItem('gbSrc'); if (TESS_LANG[s]) src = s; } catch (e) {}
const $ = id => document.getElementById(id);
const prog = p => { $('gbbar').style.width = p == null ? '0' : Math.round(p * 100) + '%'; root.classList.toggle('busy', p != null); };

function norm(s) { return (s || '').toLowerCase().replace(/\s+/g, '').replace(/ё/g, 'е').replace(/[‐-–—]/g, '-'); }
function lev(a, b) {
  const m = a.length, n = b.length; if (!m) return n; if (!n) return m;
  let prev = new Array(n + 1), cur = new Array(n + 1);
  for (let j = 0; j <= n; j++) prev[j] = j;
  for (let i = 1; i <= m; i++) {
    cur[0] = i;
    for (let j = 1; j <= n; j++) cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
    [prev, cur] = [cur, prev];
  }
  return prev[n];
}
function sim(a, b) { a = norm(a); b = norm(b); const L = Math.max(a.length, b.length); return L ? 1 - lev(a, b) / L : 0; }

// 툴팁(검은 패널) 자동 탐지
function findDarkPanels(image) {
  const W = 480, s = Math.min(1, W / image.width), w = Math.round(image.width * s), h = Math.round(image.height * s);
  const c = document.createElement('canvas'); c.width = w; c.height = h;
  const ctx = c.getContext('2d'); ctx.drawImage(image, 0, 0, w, h);
  const d = ctx.getImageData(0, 0, w, h).data, mask = new Uint8Array(w * h);
  for (let i = 0; i < w * h; i++) { const l = 0.299 * d[i * 4] + 0.587 * d[i * 4 + 1] + 0.114 * d[i * 4 + 2]; mask[i] = l < 22 ? 1 : 0; }
  const seen = new Uint8Array(w * h), comps = [], stack = [];
  for (let p = 0; p < w * h; p++) {
    if (!mask[p] || seen[p]) continue;
    let x0 = w, x1 = 0, y0 = h, y1 = 0, cnt = 0; stack.push(p); seen[p] = 1;
    while (stack.length) {
      const q = stack.pop(), x = q % w, y = (q / w) | 0; cnt++;
      if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y;
      const nb = [q - 1, q + 1, q - w, q + w];
      if (x === 0) nb[0] = -1; if (x === w - 1) nb[1] = -1;
      for (const r of nb) if (r >= 0 && r < w * h && mask[r] && !seen[r]) { seen[r] = 1; stack.push(r); }
    }
    const bw = x1 - x0 + 1, bh = y1 - y0 + 1, fill = cnt / (bw * bh);
    if (bw >= 50 && bh >= 50 && fill >= 0.55 && bw * bh < 0.85 * w * h) comps.push({ x: x0 / s, y: y0 / s, w: bw / s, h: bh / s, area: bw * bh });
  }
  comps.sort((a, b) => b.area - a.area);
  return comps.slice(0, 3);
}

// OCR용 전처리: 크롭 → 확대 → 그레이 반전 → 대비
function prepare(image, r) {
  const scale = Math.min(3, Math.max(1, 1200 / r.w));
  const c = document.createElement('canvas'); c.width = Math.round(r.w * scale); c.height = Math.round(r.h * scale);
  const ctx = c.getContext('2d'); ctx.imageSmoothingQuality = 'high';
  ctx.drawImage(image, r.x, r.y, r.w, r.h, 0, 0, c.width, c.height);
  const im = ctx.getImageData(0, 0, c.width, c.height), d = im.data;
  for (let i = 0; i < d.length; i += 4) {
    const l = 0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2];
    let v = 255 - l; v = (v - 30) * 1.5; v = v < 0 ? 0 : v > 255 ? 255 : v;
    d[i] = d[i + 1] = d[i + 2] = v;
  }
  ctx.putImageData(im, 0, 0);
  return c;
}

async function getWorker(lang) {
  if (worker && workerLang === lang) return worker;
  if (worker) { await worker.terminate(); worker = null; }
  worker = await Tesseract.createWorker(lang, 1, {
    langPath: 'https://cdn.jsdelivr.net/gh/tesseract-ocr/tessdata_fast@main', gzip: false,
    logger: m => { if (m.status === 'recognizing text') prog(m.progress); },
  });
  await worker.setParameters({ tessedit_pageseg_mode: '6', preserve_interword_spaces: '1' });
  workerLang = lang;
  return worker;
}

function labelOf(line, lang) {
  const n = norm(line); let best = null;
  for (const role of ROLES) {
    const lab = LABELS[role][lang]; if (!lab) continue;
    const ln = norm(lab); const s = sim(n.slice(0, ln.length), ln);
    if (s >= 0.6 && (!best || s > best.s)) best = { role, s, rest: n.slice(ln.length) };
  }
  return best;
}
function parseValue(v) {
  let crushed = false;
  const m = v.match(/[(（]([^()（）]*)[)）]\s*$/);
  if (m) { crushed = true; v = v.slice(0, m.index); }
  let size = null;
  const s = v.match(/(\d{1,2})$/);
  if (s) { size = +s[1]; v = v.slice(0, s.index); }
  return { name: v, size, crushed };
}
function matchName(name, lang, cats) {
  const scored = [];
  for (const e of DICT) {
    if (!cats.includes(e.cat)) continue;
    let best = 0;
    for (const a of e[lang]) { const s = sim(a, name); if (s > best) best = s; }
    if (best > 0) scored.push({ e, s: best, p: cats.indexOf(e.cat) });
  }
  scored.sort((a, b) => b.s - a.s || a.p - b.p);
  return scored.slice(0, 5);
}
function parseLines(lines, lang) {
  const sec = norm(LABELS.section[lang]), end = norm(LABELS.end[lang]);
  let inSec = false; const rows = [];
  for (const raw of lines) {
    const line = raw.trim(); if (!line) continue;
    const n = norm(line);
    if (!inSec) { if (sim(n.slice(0, sec.length), sec) >= 0.6 || labelOf(line, lang)?.role === 'base') inSec = true; else continue; }
    if (sim(n.slice(0, end.length), end) >= 0.7) break;
    const lab = labelOf(line, lang); if (!lab) continue;
    const val = parseValue(lab.rest);
    let cands = matchName(val.name, lang, ALLOWED[lab.role]);
    if (!cands.length || cands[0].s < 0.45) {
      const alt = matchName(val.name, lang, [...ADDITIVE_CATS, 'base', 'attractant']);
      if (alt.length && (!cands.length || alt[0].s > cands[0].s)) cands = alt;
    }
    rows.push({ role: lab.role, ...val, cands });
    if (rows.length >= 7) break;
  }
  return rows;
}

const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]);
const nameOf = e => e[TGT][0] || e.en[0] || e.ko[0];
function render(rows) {
  const out = $('gbout');
  if (!rows) { out.innerHTML = ''; return; }
  if (!rows.length) { out.innerHTML = `<li class="none">${esc(root.dataset.none)}</li>`; return; }
  out.innerHTML = rows.map(r => {
    const top = r.cands[0];
    let name = top ? esc(nameOf(top.e)) : '?';
    if (top && top.s < 0.8 && r.cands.length > 1)   // 애매하면 후보를 고를 수 있게
      name = '<select>' + r.cands.map(c => `<option>${esc(nameOf(c.e))}</option>`).join('') + '</select>';
    const size = (r.size ?? '') + (r.crushed ? ` (${esc(ROLE_NAME.crushed)})` : '');
    return `<li><span class="r">${esc(ROLE_NAME[r.role] || '')}</span><b>${name}</b><i>${size}</i></li>`;
  }).join('');
}

async function run() {
  if (!img || busy) return;
  busy = true; prog(0);
  try {
    const regions = crop ? [crop] : findDarkPanels(img);
    if (!regions.length) regions.push({ x: 0, y: 0, w: img.width, h: img.height });
    const w = await getWorker(TESS_LANG[src]);
    let best = null;
    for (const r of regions) {
      const { data } = await w.recognize(prepare(img, r));
      const rows = parseLines(data.text.split('\n'), src);
      if (!best || rows.length > best.rows.length) best = { r, rows };
      if (rows.length >= 3) break;   // 재료 구역이 든 패널을 찾았으면 끝
    }
    crop = best.r; draw();
    render(best.rows);
  } catch (e) { console.error(e); render([]); }
  busy = false; prog(null);
}

function draw() {
  const c = $('gbimg');
  c.width = img.width; c.height = img.height;
  const ctx = c.getContext('2d'); ctx.drawImage(img, 0, 0);
  if (crop) { ctx.lineWidth = Math.max(2, img.width / 400); ctx.strokeStyle = getComputedStyle(root).getPropertyValue('--accent'); ctx.strokeRect(crop.x, crop.y, crop.w, crop.h); }
}
function load(f) {
  if (!f || !f.type.startsWith('image/')) return;
  const im = new Image();
  im.onload = () => { img = im; crop = null; root.classList.add('has'); render(null); draw(); run(); };
  im.src = URL.createObjectURL(f);
}

document.addEventListener('paste', e => { for (const it of e.clipboardData.items) if (it.type.startsWith('image/')) load(it.getAsFile()); });
$('gbfile').addEventListener('change', e => { load(e.target.files[0]); e.target.value = ''; });
const box = $('gbbox');
box.addEventListener('dragover', e => { e.preventDefault(); box.classList.add('over'); });
box.addEventListener('dragleave', () => box.classList.remove('over'));
box.addEventListener('drop', e => { e.preventDefault(); box.classList.remove('over'); load(e.dataTransfer.files[0]); });
box.addEventListener('click', () => { if (!img) $('gbfile').click(); });
// 자동 탐지가 틀리면 이미지 위를 끌어 영역을 직접 지정 → 바로 다시 인식
(() => {
  const c = $('gbimg'); let start = null, moved = false;
  const pos = e => { const r = c.getBoundingClientRect(), k = img.width / r.width; return { x: (e.clientX - r.left) * k, y: (e.clientY - r.top) * k }; };
  c.addEventListener('pointerdown', e => { if (!img || busy) return; start = pos(e); moved = false; c.setPointerCapture(e.pointerId); });
  c.addEventListener('pointermove', e => { if (!start) return; const p = pos(e); moved = true; crop = { x: Math.min(start.x, p.x), y: Math.min(start.y, p.y), w: Math.abs(p.x - start.x), h: Math.abs(p.y - start.y) }; draw(); });
  c.addEventListener('pointerup', () => { if (!start) return; start = null; if (moved && crop.w >= 20 && crop.h >= 20) run(); });
})();
document.querySelectorAll('#gbsrc a').forEach(a => {
  a.classList.toggle('on', a.dataset.src === src);
  a.addEventListener('click', () => {
    if (busy) return;
    document.querySelectorAll('#gbsrc a').forEach(x => x.classList.toggle('on', x === a));
    src = a.dataset.src; try { localStorage.setItem('gbSrc', src); } catch (e) {}
    if (img) run();
  });
});
})();
