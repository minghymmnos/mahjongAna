'use strict';

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

const state = {
  files: [],
  models: [],
  game: null,
  timeline: [],
  cursor: 0,
  seat: 0,
  analyses: {},
  primary: '',
  currentDecision: null,
  analysisSeq: 0,
  uploadText: null,
  uploadName: '',
};

const SEAT_NAMES = ['东', '南', '西', '北'];
const HONORS = { E: '东', S: '南', W: '西', N: '北', P: '白', F: '发', C: '中' };
const HONOR_FILE = { E: '1z', S: '2z', W: '3z', N: '4z', P: '5z', F: '6z', C: '7z' };
const RED_FILE = { '5mr': '0m', '5pr': '0p', '5sr': '0s' };
const NON_TILE_TEXT = {
  reach: '立直', chi_low: '吃', chi_mid: '吃', chi_high: '吃', pon: '碰',
  kan_select: '杠', hora: '和牌', ryukyoku: '流局', none: '跳过', nukidora: '拔北',
};

function setStatus(msg, kind = '') {
  const el = $('#status');
  el.textContent = msg;
  el.className = 'status' + (kind ? ' ' + kind : '');
}

async function api(path, options) {
  const res = await fetch(path, options);
  let data;
  try { data = await res.json(); } catch (e) { throw new Error('服务返回非 JSON 数据'); }
  if (!res.ok) throw new Error(data.error || `请求失败 ${res.status}`);
  return data;
}

function tileFile(code) {
  const c = String(code || '');
  if (RED_FILE[c]) return RED_FILE[c];
  if (HONOR_FILE[c]) return HONOR_FILE[c];
  if (/^[1-9][mps]$/.test(c)) return c;
  return null;
}

function tileText(code) {
  const c = String(code || '');
  if (HONORS[c]) return HONORS[c];
  if (RED_FILE[c]) return c[1] + '（赤）';
  return NON_TILE_TEXT[c] || c;
}

function tileHTML(code, size = '', extra = '') {
  const c = String(code || '');
  if (!c || c === '?') {
    return `<span class="tile back ${size} ${extra}" title="暗牌"></span>`;
  }
  const file = tileFile(c);
  if (!file) {
    return `<span class="action-glyph" title="${escapeHTML(c)}">${escapeHTML(tileText(c))}</span>`;
  }
  return `<span class="tile ${size} ${extra}" title="${escapeHTML(c)}"><img src="tiles/${file}.svg" alt="${escapeHTML(tileText(c))}"></span>`;
}

function sideTileHTML(code, side, extra = '') {
  const html = tileHTML(code, 'side', extra + (side === 'right' ? ' flip' : ''));
  return html;
}

function escapeHTML(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

// ---------------------------------------------------------------------------
// 数据加载
// ---------------------------------------------------------------------------

async function loadFiles() {
  const dir = $('#dirInput').value.trim();
  setStatus('读取牌谱目录…', 'busy');
  try {
    const data = await api('/api/files?dir=' + encodeURIComponent(dir));
    state.files = data.files || [];
    const sel = $('#fileSelect');
    sel.innerHTML = '';
    if (!state.files.length) {
      sel.innerHTML = '<option value="">目录中没有 JSON 文件</option>';
    } else {
      for (const f of state.files) {
        const opt = document.createElement('option');
        opt.value = f.path;
        opt.textContent = `${f.name} (${Math.ceil(f.size / 1024)} KB)`;
        sel.appendChild(opt);
      }
    }
    setStatus(`找到 ${state.files.length} 个文件`);
    return state.files;
  } catch (e) {
    setStatus(e.message, 'error');
    return [];
  }
}

async function loadModels() {
  try {
    const data = await api('/api/models');
    state.models = data.models || [];
    const box = $('#modelList');
    box.innerHTML = '';
    let usable = 0;
    for (const m of state.models) {
      const ok = m.players === 4;
      if (ok) usable++;
      const label = document.createElement('label');
      label.className = 'model-item' + (ok ? '' : ' disabled');
      label.title = ok ? '' : '三人麻将模型，四人牌谱不可使用';
      label.innerHTML = `<input type="checkbox" value="${escapeHTML(m.name)}" ${ok ? 'checked' : 'disabled'}>
        <span>${escapeHTML(m.name)}</span><span class="meta">v${m.version} · ${m.channels}ch · ${m.size_mb}MB${ok ? '' : ' · 3P'}</span>`;
      box.appendChild(label);
    }
    if (!usable) box.innerHTML = '<span class="muted">没有可用的四人模型</span>';
    return usable;
  } catch (e) {
    $('#modelList').innerHTML = `<span class="muted">${escapeHTML(e.message)}</span>`;
    return 0;
  }
}

function selectedModels() {
  return $$('#modelList input:checked:not(:disabled)').map(el => el.value);
}

async function loadGame() {
  const path = $('#fileSelect').value;
  const payload = state.uploadText !== null
    ? { path: state.uploadName, text: state.uploadText }
    : { path };
  if (!payload.path) { setStatus('请先选择牌谱文件', 'error'); return false; }
  setStatus('解析牌谱…', 'busy');
  try {
    const data = await api('/api/load', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
    });
    state.game = data;
    state.timeline = data.timeline || [];
    state.analyses = {};
    state.currentDecision = null;
    state.analysisSeq++;
    state.cursor = 0;
    updateGameInfo();
    setStatus(`已加载：${data.source_label} · ${data.kyokus.length} 局 · ${data.timeline.length} 手`);
    return true;
  } catch (e) {
    setStatus(e.message, 'error');
    return false;
  }
}

function updateGameInfo() {
  if (!state.game) return;
  const g = state.game;
  const sel = $('#seatSelect');
  sel.innerHTML = '';
  g.players.forEach((name, i) => {
    const opt = document.createElement('option');
    opt.value = String(i);
    opt.textContent = `${SEAT_NAMES[i]}家 · ${name}`;
    sel.appendChild(opt);
  });
  sel.value = String(state.seat);
  updateSeatLabels(g.kyokus[0] ? g.kyokus[0].oya : 0);
  $('#sourceBadge').textContent = g.source_label;
  const uuid = g.meta && g.meta.uuid ? String(g.meta.uuid) : '';
  $('#footerInfo').textContent = uuid ? `UUID ${uuid.slice(0, 8)}…` : '';
  $('#footerInfo').title = uuid ? `UUID ${uuid}` : '';
  $('#timeline').max = String(Math.max(0, state.timeline.length - 1));
  renderTimeline(0);
  clearAnalysisPanel();
}

function setAnalysisButtons(enabled) {
  ['prevError', 'nextError', 'prevDiscard', 'nextDiscard'].forEach(id => {
    const btn = $(`#${id}`);
    if (btn) btn.disabled = !enabled;
  });
}

function clearAnalysisPanel() {
  $('#actualTile').innerHTML = '';
  $('#adviceTile').innerHTML = '';
  $('#modelName').textContent = 'Mortal';
  $('#optionRows').innerHTML = '<p class="muted">分析后显示候选打法</p>';
  $('#verdict').className = 'verdict';
  $('#verdict').innerHTML = '<p class="muted">点击「分析」查看模型建议</p>';
  $('#compare').innerHTML = '';
  setAnalysisButtons(false);
}

async function analyze() {
  if (!state.game) { setStatus('请先加载牌谱', 'error'); return; }
  const models = selectedModels();
  if (!models.length) { setStatus('请至少选择一个四人模型（选项里勾选）', 'error'); openOptions(); return; }
  const seq = ++state.analysisSeq;
  state.seat = Number($('#seatSelect').value);
  setStatus(`分析中（${models.length} 个模型）…`, 'busy');
  $('#analyzeBtn').disabled = true;
  setAnalysisButtons(false);
  try {
    const payload = state.uploadText !== null
      ? { path: state.uploadName, text: state.uploadText, seat: state.seat, models, max_options: 5 }
      : { path: $('#fileSelect').value, seat: state.seat, models, max_options: 5 };
    const data = await api('/api/analyze', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
    });
    if (seq !== state.analysisSeq) return;  // 座位/牌谱已切换，丢弃过期结果
    state.analyses = data.models || {};
    state.primary = models[0];
    state.currentDecision = null;
    const primary = state.analyses[state.primary];
    if (primary && primary.decisions.length) {
      setStatus(`分析完成：${primary.decision_count} 个决策点，一致率 ${(primary.match_rate * 100).toFixed(1)}%`);
      const mid = Math.floor(primary.decisions.length / 2);
      let show = primary.decisions.findIndex((d, i) => i >= mid && !d.matched);
      if (show < 0) show = primary.decisions.findIndex(d => !d.matched);
      if (show < 0) show = mid;
      selectDecision(show, true);
      setAnalysisButtons(true);
    } else {
      clearAnalysisPanel();
      setStatus('分析完成，但没有找到决策点');
    }
  } catch (e) {
    if (seq !== state.analysisSeq) return;
    clearAnalysisPanel();
    setStatus(e.message, 'error');
  } finally {
    if (seq === state.analysisSeq) $('#analyzeBtn').disabled = false;
  }
}

// ---------------------------------------------------------------------------
// 牌桌绘制
// ---------------------------------------------------------------------------

function tileSort(a, b) {
  const normalize = (t) => (t === '5mr' ? '5m' : t === '5pr' ? '5p' : t === '5sr' ? '5s' : t);
  const ai = normalize(a), bi = normalize(b);
  const order = ['m', 'p', 's', 'z'];
  const af = tileFile(ai) || ai, bf = tileFile(bi) || bi;
  const ao = order.indexOf(af.slice(-1)), bo = order.indexOf(bf.slice(-1));
  if (ao !== bo) return (ao < 0 ? 9 : ao) - (bo < 0 ? 9 : bo);
  const an = parseInt(af, 10), bn = parseInt(bf, 10);
  if (!isNaN(an) && !isNaN(bn)) return an - bn;
  return af.localeCompare(bf);
}

function eventName(t) {
  const names = {
    tsumo: '摸牌', dahai: '打牌', chi: '吃', pon: '碰', daiminkan: '明杠',
    ankan: '暗杠', kakan: '加杠', reach: '立直', reach_accepted: '立直成立',
    dora: '宝牌', hora: '和牌', ryukyoku: '流局', start_kyoku: '开局',
  };
  return names[t] || t || '';
}

function seatByPosition(snap) {
  const v = state.seat;
  return { bottom: v, right: (v + 1) % 4, top: (v + 2) % 4, left: (v + 3) % 4 };
}

function windOf(seat, snap) { return SEAT_NAMES[(seat - snap.oya + 4) % 4]; }

function updateSeatLabels(oya) {
  const sel = $('#seatSelect');
  Array.from(sel.options).forEach((opt, i) => {
    opt.textContent = `${SEAT_NAMES[(i - oya + 4) % 4]}家 · ${state.game.players[i]}`;
  });
}

const MELT_NAMES = { chi: '吃', pon: '碰', daiminkan: '明杠', ankan: '暗杠', kakan: '加杠' };
const MELD_SRC = ['', '下家', '对家', '上家'];

function meldTiles(m, side, pos) {
  // 雀魂副露：3/4 张竖牌，被鸣的那张横放；横牌位置表示来自哪家
  const kind = m.type;
  const consumed = (m.consumed || []).slice();
  let tiles;
  if (kind === 'ankan') {
    tiles = consumed.slice(0, 4).map(t => ({ tile: t, call: false, dark: true }));
    if (tiles.length < 4) tiles = ['?', '?', '?', '?'].map(t => ({ tile: t, call: false, dark: true }));
    return tiles;
  }
  if (kind === 'kakan') {
    tiles = consumed.slice(0, 3).map(t => ({ tile: t, call: false }));
    tiles.push({ tile: m.pai || '?', call: false });
  } else {
    tiles = consumed.slice(0, kind === 'daiminkan' ? 3 : 2).map(t => ({ tile: t, call: false }));
    tiles.push({ tile: m.pai || '?', call: true });
  }
  const actor = m.actor;
  const target = m.target;
  if (Number.isInteger(actor) && Number.isInteger(target) && target >= 0) {
    const rel = (target - actor + 4) % 4; // 1=下家 2=对家 3=上家
    let callIdx;
    if (kind === 'chi') {
      // 吃：三张按牌值排好，被鸣的那张横放，位置即它在顺子中的数序
      tiles.sort((a, b) => tileSort(a.tile, b.tile));
      callIdx = Math.max(0, tiles.findIndex(x => x.tile === m.pai));
    } else if (rel === 1) {
      callIdx = 0;          // 下家来牌：横牌最靠左
    } else if (rel === 2) {
      callIdx = Math.floor(tiles.length / 2); // 对家来牌：横牌居中
    } else {
      callIdx = tiles.length - 1; // 上家来牌：横牌最靠右
    }
    tiles.forEach(x => { x.call = false; });
    if (callIdx < tiles.length) tiles[callIdx].call = true;
  }
  return tiles;
}

function renderMeld(m, side, pos) {
  const pieces = meldTiles(m, side, pos);
  const src = Number.isInteger(m.actor) ? MELD_SRC[(m.target - m.actor + 4) % 4] : '';
  const title = `${MELT_NAMES[m.type] || m.type}${src ? ' · 来自' + src : ''}`;
  const inner = pieces.map(p => {
    let cls = 'meld' + (p.call ? ' call' : '');
    if (side && pos === 'right') cls += ' flip';
    if (p.dark) return `<span class="tile back ${side ? 'side ' : ''}${cls}" title="${escapeHTML(title)}"></span>`;
    return tileHTML(p.tile, (side ? 'side ' : '') + cls, '');
  }).join('');
  return `<span title="${escapeHTML(title)}">${inner}</span>`;
}

function renderHand(pos, seat, snap) {
  const zone = $(`#hand${pos[0].toUpperCase()}${pos.slice(1)}`);
  if (!zone) return;
  const h = snap.hands[seat];
  if (!h) { zone.innerHTML = ''; return; }
  const side = pos === 'left' || pos === 'right';
  const tiles = h.concealed.slice().sort(tileSort)
    .map(t => side ? sideTileHTML(t, pos) : tileHTML(t)).join('');
  const drawn = h.drawn
    ? (side ? sideTileHTML(h.drawn, pos, 'drawn ' + pos) : tileHTML(h.drawn, '', 'drawn ' + pos))
    : '';
  const melds = (h.melds || []).map(m => renderMeld(m, side, pos)).join('');
  const tag = `${windOf(seat, snap)}${h.riichi ? ' 立直' : ''} ${state.game.players[seat]}`;
  zone.innerHTML = `<span class="seat-tag">${escapeHTML(tag)}</span>
    <div class="melds">${melds}</div><div class="tiles">${tiles}${drawn}</div>`;
}

function renderRiver(pos, seat, snap, highlight) {
  const el = $(`#river${pos[0].toUpperCase()}${pos.slice(1)}`);
  if (!el) return;
  el.className = `river r-${pos} side-${pos}`;
  const list = snap.discards[seat] || [];
  // 牌河格距必须大于牌面尺寸：横牌 38×52 用 40×54，竖牌 52×38 用 54×40。
  // 上/下每排 6 张共 4 行；左/右每列 6 张共 4 列。四个河的容器互不相交。
  const stepX = 40, stepY = 54;
  const maxCols = (pos === 'left' || pos === 'right') ? 4 : 6;
  const maxRows = (pos === 'left' || pos === 'right') ? 6 : 4;
  el.innerHTML = list.map((t, i) => {
    let extra = '';
    if (pos === 'bottom' && highlight && i === list.length - 1) {
      extra = highlight.matched ? ' picked' : ' info-bad';
    }
    let left, top;
    if (pos === 'bottom' || pos === 'top') {
      const row = Math.floor(i / maxCols), col = i % maxCols;
      // 下家：自己的左→右就是屏幕左→右；上家相反。
      left = (pos === 'bottom' ? col : (maxCols - 1 - col)) * stepX;
      // 下家第一行靠中心（上方）；上家第一行靠中心（下方）。
      top = pos === 'bottom' ? row * stepY : (maxRows - 1 - row) * stepY;
    } else {
      const col = Math.floor(i / maxRows), row = i % maxRows;
      if (pos === 'left') {
        // 左家自己的左→右 = 屏幕上→下；列由靠中心处向左外扩。
        left = (maxCols - 1 - col) * stepY;
        top = row * stepX;
      } else {
        // 右家自己的左→右 = 屏幕下→上；列由靠中心处向右外扩。
        left = col * stepY;
        top = (maxRows - 1 - row) * stepX;
      }
    }
    const style = `left:calc(${left}px * var(--ts));top:calc(${top}px * var(--ts))`;
    return `<span style="${style}">${tileHTML(t, '', extra)}</span>`;
  }).join('');
}

function renderTimeline(index) {
  if (!state.timeline.length) return;
  index = Math.max(0, Math.min(state.timeline.length - 1, index));
  state.cursor = index;
  const snap = state.timeline[index];
  updateSeatLabels(snap.oya);
  $('#timeline').value = String(index);
  $('#progressLabel').textContent = `${index + 1} / ${state.timeline.length}`;
  const roundMatch = /^([东南西北ESWN])(\d+)局/.exec(snap.label || '');
  const windText = { E: '东', S: '南', W: '西', N: '北' };
  $('#roundLabel').textContent = roundMatch
    ? `${windText[roundMatch[1]] || roundMatch[1]}${roundMatch[2]}`
    : (snap.label || '');
  $('#plyLabel').textContent = snap.ply < 0 ? '开局' : `第 ${snap.ply + 1} 手 · ${eventName(snap.event && snap.event.type)}`;
  $('#resultLine').textContent = snap.result
    ? (snap.result.kind === 'hora' ? `和牌：${SEAT_NAMES[snap.result.actor]}家` : '流局') : '';
  $('#remainingLabel').textContent = snap.remaining != null ? `x${snap.remaining}` : '';
  $('#doraTiles').innerHTML = (snap.dora || []).map(t => tileHTML(t)).join('');
  $('#backTiles').innerHTML = '<span class="tile back"></span>'.repeat(4);

  const pos = seatByPosition(snap);
  for (const p of ['top', 'right', 'bottom', 'left']) renderHand(p, pos[p], snap);

  for (const p of ['top', 'right', 'bottom', 'left']) {
    const chip = $(`#score${p[0].toUpperCase()}${p.slice(1)}`);
    if (chip) {
      const s = snap.scores[pos[p]];
      chip.textContent = `${windOf(pos[p], snap)} ${s != null ? s : '-'}`;
      chip.classList.toggle('self', pos[p] === state.seat);
    }
  }

  syncDecisionToCursor(snap);
  const res = primaryResult();
  let highlight = null;
  if (res && state.currentDecision !== null && res.decisions[state.currentDecision]) {
    const d = res.decisions[state.currentDecision];
    if (d.kyoku_index === snap.kyoku_index && d.ply === snap.ply) highlight = d;
  }
  for (const p of ['top', 'right', 'bottom', 'left']) {
    renderRiver(p, pos[p], snap, highlight);
  }
}

// ---------------------------------------------------------------------------
// 分析与决策导航
// ---------------------------------------------------------------------------

function primaryResult() { return state.analyses[state.primary]; }

function timelineIndex(d) {
  return state.timeline.findIndex(t => t.kyoku_index === d.kyoku_index && t.ply === d.ply);
}

function showNoDecisionAtCursor() {
  $('#actualTile').innerHTML = '';
  $('#adviceTile').innerHTML = '';
  $('#modelName').textContent = 'Mortal';
  $('#optionRows').innerHTML = '<p class="muted">当前巡没有决策点</p>';
  $('#verdict').className = 'verdict';
  $('#verdict').innerHTML = '<p class="muted">可用「上一错误 / 下一错误」跳转到分歧</p>';
  $('#compare').innerHTML = '';
}

// 手动改时间轴后，让分析面板跟随当前巡；没有决策点就显示提示而不是保留旧内容。
function syncDecisionToCursor(snap) {
  const res = primaryResult();
  if (!res || !res.decisions.length) return;
  const idx = res.decisions.findIndex(d => d.kyoku_index === snap.kyoku_index && d.ply === snap.ply);
  if (idx >= 0) {
    if (state.currentDecision !== idx) {
      state.currentDecision = idx;
      renderDetail();
    }
  } else if (state.currentDecision !== null) {
    state.currentDecision = null;
    showNoDecisionAtCursor();
  }
}

function adviceTileCode(d) {
  const a = d.advice || {};
  if (a.pai && a.type !== 'reach') return a.pai;
  const match = /(?:^|\s)([1-9][mps]|0[mps]|[ESWNPFC])(?:\s|$)/.exec(String(a.text || ''));
  if (match) return match[1];
  return a.top_code || '';
}

function shortModelName(name) {
  if (!name) return 'Mortal';
  const n = name.toLowerCase();
  if (n.includes('v4_20240308')) return 'Mortal v4';
  if (n.includes('mortal4')) return 'Mortal4';
  if (n.includes('mortal3')) return 'Mortal3';
  if (n.includes('release4p')) return 'Release4P';
  if (n.includes('release3p')) return 'Release3P';
  return name.replace(/\.pth$/, '');
}

function selectDecision(i, jump = false) {
  const res = primaryResult();
  if (!res || !res.decisions[i]) return;
  state.currentDecision = i;
  renderDetail();
  if (jump) {
    const idx = timelineIndex(res.decisions[i]);
    if (idx >= 0) renderTimeline(idx);
  } else {
    renderTimeline(state.cursor);
  }
}

function renderDetail() {
  const res = primaryResult();
  if (!res || state.currentDecision === null || !res.decisions[state.currentDecision]) return;
  const d = res.decisions[state.currentDecision];
  const adv = d.advice || {};
  const actual = d.actual || {};
  const aTile = adviceTileCode(d);
  const pTile = actual.tile || '';

  $('#modelName').textContent = 'Mortal';
  $('#adviceTile').innerHTML = tileHTML(aTile || '', 'small') || '<span class="muted">-</span>';
  $('#actualTile').innerHTML = tileHTML(pTile || '', 'small') || '<span class="muted">-</span>';

  const options = adv.options || [];
  $('#optionRows').innerHTML = options.length ? options.map((o, i) => `
    <div class="option-row ${i === 0 ? 'best' : ''}">
      <span class="bar" style="width:${Math.max(2, Math.min(100, o.prob * 100)).toFixed(1)}%"></span>
      <span class="act">切 ${tileHTML(o.code, 'tiny')}</span>
      <span class="q">${Number(o.q).toFixed(2)}</span>
      <span class="prob">${(o.prob * 100).toFixed(2)}</span>
    </div>`).join('') : '<p class="muted">无候选数据</p>';

  const verdict = $('#verdict');
  verdict.className = 'verdict' + (d.matched ? '' : ' bad');
  verdict.innerHTML = d.matched
    ? `<span>${tileHTML(aTile || '', 'small')}</span><div><strong>一致</strong><small>玩家与 ${escapeHTML(shortModelName(state.primary))} 选择相同</small></div>`
    : `<span>${tileHTML(aTile || '', 'small')}</span><div><strong>异议！</strong><small>玩家切 ${escapeHTML(tileText(pTile) || '-')}，模型切 ${escapeHTML(tileText(aTile) || '-')}</small></div>`;

  const names = Object.keys(state.analyses);
  if (names.length > 1) {
    const rows = names.map(name => {
      const other = state.analyses[name];
      const od = other.decisions.find(x => x.kyoku_index === d.kyoku_index && x.ply === d.ply);
      if (!od) return `<tr><td>${escapeHTML(shortModelName(name))}</td><td colspan="2">无决策</td></tr>`;
      const tile = adviceTileCode(od);
      return `<tr><td>${escapeHTML(shortModelName(name))}</td>
        <td>${tileHTML(tile, 'tiny')}</td>
        <td style="color:${od.matched ? 'var(--green)' : 'var(--amber)'}">${od.matched ? '一致' : '异议'}</td></tr>`;
    }).join('');
    $('#compare').innerHTML = `<div class="compare-title">模型对比</div>
      <table><thead><tr><th>模型</th><th>建议</th><th></th></tr></thead><tbody>${rows}</tbody></table>`;
  } else {
    $('#compare').innerHTML = '';
  }
}

function moveDecision(delta, onlyDiff = false) {
  const res = primaryResult();
  if (!res || !res.decisions.length) return;
  // 从用户当前所在的巡数出发找上/下一个，而不是沿用上一次显示的建议位置。
  const items = res.decisions
    .map((d, i) => ({ i, idx: timelineIndex(d), matched: !!d.matched }))
    .filter(x => x.idx >= 0 && (!onlyDiff || !x.matched));
  if (!items.length) return;
  let target;
  if (delta > 0) {
    target = items.find(x => x.idx > state.cursor) || items[0];
  } else {
    target = [...items].reverse().find(x => x.idx < state.cursor) || items[items.length - 1];
  }
  if (target) selectDecision(target.i, true);
}

function moveKyoku(delta) {
  if (!state.timeline.length) return;
  const current = state.timeline[state.cursor].kyoku_index;
  let target = state.cursor;
  if (delta > 0) {
    while (target < state.timeline.length - 1 && state.timeline[target].kyoku_index === current) target++;
  } else {
    while (target > 0 && state.timeline[target].kyoku_index === current) target--;
  }
  renderTimeline(target);
}

// ---------------------------------------------------------------------------
// 弹窗
// ---------------------------------------------------------------------------

function openOptions() { $('#optionsModal').hidden = false; }
function closeOptions() { $('#optionsModal').hidden = true; }
function openAbout() { $('#aboutModal').hidden = false; }
function closeAbout() { $('#aboutModal').hidden = true; }

// ---------------------------------------------------------------------------
// 自适应缩放
// ---------------------------------------------------------------------------

function updateTableScale() {
  const table = $('#table');
  if (!table) return;
  const w = table.clientWidth || 600;
  const h = table.clientHeight || 520;
  // 设计画布 900x960：外圈手牌 + 中央 720x720 牌桌
  const ts = Math.max(0.45, Math.min(w / 900, h / 960, 1.05));
  table.style.setProperty('--ts', ts.toFixed(3));
}

// ---------------------------------------------------------------------------
// 事件绑定
// ---------------------------------------------------------------------------

if (window.ResizeObserver) {
  new ResizeObserver(updateTableScale).observe($('#table'));
} else {
  window.addEventListener('resize', updateTableScale);
}
updateTableScale();

$('#refreshFiles').addEventListener('click', loadFiles);
$('#fileSelect').addEventListener('change', async () => {
  state.uploadText = null;
  if (await loadGame()) await analyze();
});
$('#analyzeBtn').addEventListener('click', analyze);
$('#firstBtn').addEventListener('click', () => renderTimeline(0));
$('#lastBtn').addEventListener('click', () => renderTimeline(state.timeline.length - 1));
$('#prevBtn').addEventListener('click', () => renderTimeline(state.cursor - 1));
$('#nextBtn').addEventListener('click', () => renderTimeline(state.cursor + 1));
$('#timeline').addEventListener('input', e => renderTimeline(Number(e.target.value)));
$('#backBtn').addEventListener('click', () => renderTimeline(state.cursor - 1));
$('#forwardBtn').addEventListener('click', () => renderTimeline(state.cursor + 1));
$('#prevKyoku').addEventListener('click', () => moveKyoku(-1));
$('#nextKyoku').addEventListener('click', () => moveKyoku(1));
$('#prevError').addEventListener('click', () => moveDecision(-1, true));
$('#nextError').addEventListener('click', () => moveDecision(1, true));
$('#prevDiscard').addEventListener('click', () => moveDecision(-1));
$('#nextDiscard').addEventListener('click', () => moveDecision(1));
$('#seatSelect').addEventListener('change', async () => {
  state.seat = Number($('#seatSelect').value);
  renderTimeline(state.cursor);
  state.analyses = {};
  state.currentDecision = null;
  state.analysisSeq++;  // 让仍在跑的旧分析作废
  clearAnalysisPanel();
  if (!state.game) return;
  if (!selectedModels().length) {
    setStatus('座位已改变，请先在选项里选择模型再分析', 'error');
    return;
  }
  await analyze();
});
$('#optionsBtn').addEventListener('click', openOptions);
$('#openOptions').addEventListener('click', openOptions);
$('#closeOptions').addEventListener('click', closeOptions);
$('#aboutBtn').addEventListener('click', openAbout);
$('#closeAbout').addEventListener('click', closeAbout);
$$('.modal').forEach(m => m.addEventListener('click', e => {
  if (e.target === m) m.hidden = true;
}));
$('#selectAllModels').addEventListener('click', () => $$('#modelList input:not(:disabled)').forEach(el => el.checked = true));
$('#clearModels').addEventListener('click', () => $$('#modelList input').forEach(el => el.checked = false));
$('#fileInput').addEventListener('change', async e => {
  const file = e.target.files[0];
  if (!file) return;
  state.uploadText = await file.text();
  state.uploadName = file.name;
  const opt = document.createElement('option');
  opt.value = file.name; opt.textContent = file.name + '（本地导入）';
  $('#fileSelect').innerHTML = '';
  $('#fileSelect').appendChild(opt);
  closeOptions();
  if (await loadGame()) await analyze();
  e.target.value = '';
});
document.addEventListener('keydown', e => {
  if (!$('#optionsModal').hidden || !$('#aboutModal').hidden) {
    if (e.key === 'Escape') { closeOptions(); closeAbout(); }
    return;
  }
  if (['INPUT', 'SELECT', 'TEXTAREA'].includes(e.target.tagName)) return;
  if (e.key === 'q' || e.key === 'Q' || e.key === 'ArrowLeft') {
    e.preventDefault(); renderTimeline(state.cursor - 1);
  } else if (e.key === 'p' || e.key === 'P' || e.key === 'ArrowRight') {
    e.preventDefault(); renderTimeline(state.cursor + 1);
  }
});

(async function init() {
  try {
    $('#dirInput').value = String(await api('/api/files?dir=').then(d => d.dir).catch(() => ''));
    await loadFiles();
    await loadModels();
    if (state.files.length) {
      $('#fileSelect').value = state.files[0].path;
      if (await loadGame()) await analyze();
    }
  } catch (e) {
    setStatus(e.message, 'error');
  }
})();
