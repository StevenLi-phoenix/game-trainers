'use strict';
const $ = s => document.querySelector(s);
const token = location.hash.slice(1) || sessionStorage.t || '';
sessionStorage.t = token;
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const fmt = n => n == null ? '—' : Number(n).toLocaleString('en-US');
const money = n => n == null ? '—' : Math.abs(n) >= 1e8 ? (n / 1e8).toFixed(2) + ' 亿' : (n / 1e4).toFixed(0) + ' 万';
const EV = { game: '存档有先例', community: '社区做法', guess: '待实测' };
const TABS = [['quick', '一键'], ['live', '持续生效'], ['finance', '财务与研发'], ['staff', '人员'], ['car', '赛车'], ['setup', '调校'], ['hq', '设施'], ['points', '积分'], ['backup', '备份与还原']];
let S = null, saves = [], tab = 'quick', person = null, seq = 0;

async function api(path, body = {}) {
  let r;
  try {
    r = await fetch('/api/' + path, { method: 'POST', headers: { 'X-Token': token, 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  } catch { throw Error('修改器已退出，请重新双击 Launch-F1M24-Trainer.cmd'); }
  const j = await r.json();
  if (!r.ok) throw Error(j.error || (r.status === 403 ? '令牌失效，请重新打开修改器' : '请求失败'));
  return j;
}
let tt;
function toast(msg, err) {
  const t = $('#toast'); t.textContent = msg; t.className = 'show' + (err ? ' err' : '');
  clearTimeout(tt); tt = setTimeout(() => t.className = '', err ? 6000 : 2200);
}
function ask(title, html, buttons) {
  const d = $('#dlg'); d.querySelector('h2').textContent = title; d.querySelector('.body').innerHTML = html;
  d.querySelector('menu').innerHTML = buttons.map(([v, t, c]) => `<button value="${v}" class="${c || ''}">${t}</button>`).join('');
  d.returnValue = ''; d.showModal();
  return new Promise(ok => d.addEventListener('close', () => ok(d.returnValue), { once: true }));
}

/* ---------- 渲染 ---------- */
const inp = (f, key, v, o = {}) => v == null ? '<span>—</span>' :
  `<input type="${o.big ? 'text' : 'number'}" step="any" inputmode="decimal" class="${o.big ? 'w' : ''}${o.top != null && v >= o.top ? ' top' : ''}" data-f="${f}" data-k="${key.join(',')}" data-scale="${o.scale || 1}" value="${o.big ? fmt(v) : +(v * (o.scale || 1)).toFixed(o.dp ?? 1)}" aria-label="${esc(o.label || f)}">`;
const row = (label, html) => `<label><span>${label}</span>${html}</label>`;

const V = {
  quick() {
    const g = {}; S.quick.forEach(q => (g[q.group] ??= []).push(q));
    if (!S.f1) return '<p class="hint">一键项只用于 F1 车队。F2、F3 车队的人可以在“人员”里单独改。</p>';
    return `<p class="hint">改的是 ${esc(teamName())}。点了先存在修改器里，按“写入存档”才会动存档文件。</p>` +
      Object.entries(g).map(([n, qs]) => `<h2>${n}</h2><div class="quick">${qs.map(q => `<button data-quick="${q.id}"><b>${q.title}${q.mine && S.team !== S.me ? '（只对自己车队）' : ''}</b><span class="ev ${q.ev}">${EV[q.ev]}</span><small>${q.desc}</small></button>`).join('')}</div>`).join('');
  },
  live: () => `<p class="hint">这些开关把规则写进存档，进游戏后由游戏自己的数据库一直执行，只作用于你当前执教的车队。关掉后再写入一次就移除。</p>` +
    S.toggles.map(t => `<label class="switch"><input type="checkbox" role="switch" data-toggle="${t.id}" ${t.on ? 'checked' : ''}><span>${t.title}<small>${t.desc}</small></span><span class="ev ${t.ev}">${EV[t.ev]}</span></label>`).join(''),
  finance() {
    const f = S.finance, me = S.team === S.me;
    if (!S.f1) return '<p class="hint">F2、F3 车队没有财务数据。</p>';
    return `<h2>资金</h2><div class="form">${row('余额', inp('balance', [S.team], f.balance, { big: 1 }))}${row('成本上限（全部车队）', inp('cap_limit', [0], f.cap_limit, { big: 1 }))}${f.engagement != null ? row(`冠名赞助满意度（${esc(f.sponsor)}）`, inp('engagement', [S.team], f.engagement, { big: 1 })) : ''}</div>` +
      (me ? `<h2>董事会与研发资源</h2><div class="form">${row('本赛季信心', inp('confidence', [S.season], f.confidence, { top: 100 }))}${row('剩余风洞时数', inp('wt', [f.standing], f.wt, { top: 9999 }))}${row('剩余 CFD 时数', inp('cfd', [f.standing], f.cfd, { top: 99999 }))}</div>
      <p class="hint" style="margin-top:14px">时数按上赛季名次分配，你对应第 ${f.standing} 名那一档。</p>` : '') +
      `<h2>维修组</h2><div class="form">${S.pit.map(p => row(p.name, inp('pit', [S.team, p.id], p.v, { top: p.id === 38 ? null : 99.95 }))).join('')}</div>`;
  },
  staff() {
    if (!S.staff.length) return '<p class="hint">这支车队没有签约人员。</p>';
    const p = S.staff.find(x => x.id === person) || S.staff[0]; person = p.id;
    let last;
    const list = S.staff.map(x => (x.role !== last ? `<h3>${last = x.role}</h3>` : '') + `<button data-person="${x.id}" class="${x.id === p.id ? 'on' : ''}"><span>${esc(x.name)}</span><small>${Math.round(x.stats.reduce((a, s) => a + s.v, 0) / (x.stats.length || 1))}</small></button>`).join('');
    const k = [p.id], kt = [p.id, S.team];
    return `<div class="people"><div class="list">${list}</div><div><h2>${esc(p.name)}：能力</h2><div class="form">${p.stats.map(s => row(s.name, inp('stat', [p.id, s.id], s.v, { top: 100 }))).join('')}</div>
      <h2>状态</h2><div class="form">${row('士气', inp('mentality', k, p.mentality, { top: 100 }))}${row('未用经验', inp('xp', k, p.xp))}${row('退休年龄', inp('retire_age', k, p.retire_age))}${p.type === 0 ? row('成长性', inp('improvability', k, p.improvability, { top: 100 })) + row('攻击性', inp('aggression', k, p.aggression)) + row('市场价值', inp('marketability', k, p.marketability, { top: 100 })) : ''}</div>
      <h2>合同</h2><div class="form">${row('年薪', inp('salary', kt, p.salary, { big: 1 }))}${row('到期赛季', inp('end_season', kt, p.end_season))}${row('比赛奖金', inp('race_bonus', kt, p.race_bonus, { big: 1 }))}${row('奖金要求名次', inp('bonus_pos', kt, p.bonus_pos))}</div></div></div>`;
  },
  car() {
    if (!S.f1) return '<p class="hint">F2、F3 车队没有赛车数据。</p>';
    const parts = S.car.map(c => `<div><h3>${c.name} <small>${c.part >= 3 ? `第 ${c.no} 版设计` : ''}</small></h3>${c.stats.map(s => `<label class="stat"><span>${s.name}<small>${+s.unit.toFixed(2)}${s.name === '重量' ? ' g' : ''}</small></span>${inp('part_stat', [c.design, s.id], s.v, { top: s.name === '重量' ? null : 1000, label: s.name })}</label>`).join('')}</div>`).join('');
    const items = S.items.map(i => `<tr><td>${i.name}</td><td>${i.design}-${i.no}</td><td>${i.built ? (i.car ? `${i.car} 号车` : '库存') : '制造中'}</td><td>${inp('condition', [i.id], i.cond, { scale: 100, dp: 1, top: 1, label: i.name + '状况' })} %</td></tr>`).join('');
    return `<h2>当前装车的设计</h2><p class="hint">0 到 1000，重量越小越轻。改设计会同时影响两台车和它的全部实物部件。</p><div class="parts">${parts}</div><h2>实物部件状况</h2><div class="scroll"><table><tr><th>部件</th><th>编号</th><th>位置</th><th>状况</th></tr>${items}</table></div>`;
  },
  setup() {
    loadTune();
    return `<p class="hint">进入比赛周末后直接读游戏内存，任何赛道、车队、车手都适用。在游戏里按 <b>Ctrl+F8</b> 一键设为完美，<b>Ctrl+F9</b> 改回；听到“叮”就是成功。设好后重新打开游戏的“赛车设置”页看结果。</p>
      <p><button class="primary" data-tune="best">两台车一键设为完美</button> <button data-tune="undo">改回原来的设置</button> <button class="ghost" data-tune="read">重新读取</button></p><div id="tune" class="cols">读取中…</div>`;
  },
  hq: () => !S.hq.length ? '<p class="hint">这支车队没有设施数据。</p>' : `<div class="scroll"><table><tr><th>设施</th><th>等级（0–5）</th><th>状况</th><th>状态</th></tr>${S.hq.map(h => `<tr><td>${h.name}</td><td>${inp('building', [S.team, h.type], h.level, { top: 5, dp: 0, label: h.name + '等级' })}</td><td>${inp('degradation', [S.team, h.type], h.cond, { scale: 100, top: 1, label: h.name + '状况' })} %</td><td>${h.state}</td></tr>`).join('')}</table></div>`,
  points: () => `<p class="hint">改完会自动重排名次。只改本赛季积分榜，历史比赛成绩保留。</p><div class="cols">${[['车队', 'team_points', S.standings.teams], ['车手', 'driver_points', S.standings.drivers]].map(([t, f, r]) => `<div><h2>${t}</h2><table>${r.map(x => `<tr><td>${x.pos}</td><td>${esc(x.name)}</td><td>${inp(f, [x.id], x.pts, { dp: 0, label: x.name + '积分' })}</td></tr>`).join('')}</table></div>`).join('')}</div>`,
  backup() {
    loadBackups();
    return `<p class="hint">每次写入和还原前都会自动备份，内容相同的只留一份。还原后会核对文件哈希。</p><div id="backups">读取中…</div>`;
  },
};
const teamName = () => S.teams.find(t => t.id === S.team)?.name;

function render() {
  const f = document.activeElement?.dataset, focus = f?.f && `[data-f="${f.f}"][data-k="${f.k}"]`;
  $('#top').innerHTML = !S ? '' : `<select id="team" aria-label="车队">${[1, 2, 3].map(n => `<optgroup label="F${n}">${S.teams.filter(t => t.f === n).map(t => `<option value="${t.id}" ${t.id === S.team ? 'selected' : ''}>${esc(t.name)}${t.id === S.me ? '（你）' : ''}</option>`).join('')}</optgroup>`).join('')}</select>
    <div class="kpi"><small>游戏日期</small><b>${S.date}</b></div>${S.f1 ? `<div class="kpi"><small>资金</small><b>${money(S.finance.balance)}</b></div>
    <div class="kpi ${S.finance.cap_spent > S.finance.cap_limit ? 'over' : ''}"><small>成本上限已用</small><b>${money(S.finance.cap_spent)} / ${money(S.finance.cap_limit)}</b></div>` : ''}
    ${S.team === S.me ? `<div class="kpi"><small>董事会信心</small><b>${S.finance.confidence ?? '—'}</b></div>` : ''}`;
  $('#tabs').innerHTML = TABS.map(([k, t], i) => `<button role="tab" aria-selected="${k === tab}" data-tab="${k}" title="Alt+${i + 1}">${t}</button>`).join('');
  $('#view').innerHTML = S || tab === 'setup' ? V[tab]() : '<p class="hint">在左边选一个存档开始。看和改都在内存里进行，按“写入存档”才会动文件。</p>';
  const n = S?.ops.length || 0;
  $('#bar').hidden = !n;
  if (n) $('#pending').innerHTML = `<b>${n}</b>步修改待写入 ${esc(S.save)}，最近：${esc(S.ops[n - 1].label)}`;
  $('#saves').innerHTML = saves.map(s => `<button class="save ${S?.save === s.name ? 'on' : ''}" data-save="${esc(s.name)}"><b>${s.name === 'autosave.sav' ? '自动存档' : esc(s.name.replace('.sav', ''))}</b><small>${s.race ?? '?'}/${s.races ?? '?'} 站</small><small>${esc(teamLabel(s.team))}</small><small>${new Date(s.mtime * 1000).toLocaleDateString('zh-CN')}</small></button>`).join('') || '<p class="hint">没有找到生涯存档。</p>';
  if (focus) $(focus)?.focus();
}
const teamLabel = t => (t || '').replace(/^\[STRING_LITERAL:Value=\|(.*)\|\]$/, '$1').replace(/^\[TeamName_F\d_(.*)\]$/, '$1');

async function loadTune(action = 'read') {
  try {
    const r = await api('tune', { action });
    if (action !== 'read') toast(r.changed ? `已改 ${r.changed} 台车` : '不用改，已经是这个设置');
    const el = $('#tune'); if (!el) return;
    el.innerHTML = r.cars.map(c => `<div><h2>${c.slot + 1} 号车</h2><table><tr><th>滑块</th><th>当前</th><th>完美</th></tr>${c.sliders.map(s => `<tr><td>${s.name}</td><td class="n">${s.cur}</td><td class="n${s.same ? '' : ' best'}">${s.best}</td></tr>`).join('')}</table></div>`).join('');
  } catch (e) { const el = $('#tune'); if (el) el.textContent = e.message; if (action !== 'read') toast(e.message, 1); }
}

async function loadBackups() {
  try {
    const { backups } = await api('backups', { name: S.save });
    const el = $('#backups'); if (!el) return;
    el.innerHTML = backups.length ? `<div class="scroll"><table><tr><th>时间</th><th>原因</th><th>哈希</th><th></th></tr>${backups.map(b => `<tr><td>${new Date(b.time * 1000).toLocaleString('zh-CN')}</td><td>${esc(b.reason)}</td><td><code>${b.sha256.slice(0, 12)}</code></td><td><button data-restore="${esc(b.id)}">还原</button></td></tr>`).join('')}</table></div>` : '<p class="hint">这个存档还没有备份。第一次写入时会自动生成。</p>';
  } catch (e) { toast(e.message, 1); }
}

/* ---------- 操作 ---------- */
async function act(path, body, done) {
  const my = ++seq;
  try {
    const r = await api(path, { team: S?.team, ...body });
    if (r.quick && my >= seq) S = r;
    render(); done?.(r); return r;
  } catch (e) { toast(e.message, 1); render(); }
}
async function refresh() {
  try {
    const r = await api('saves'); saves = r.saves; $('#launch').hidden = !r.can_launch;
    if (!S && r.open) S = await api('state');
    render();
    if (r.redirected) toast('当前从 MSIX 应用里启动，只能看不能写。写入请从资源管理器双击启动。', 1);
  } catch (e) { toast(e.message, 1); }
}
async function forced(path, body, done) {
  try { return done(await api(path, { team: S.team, ...body })); }
  catch (e) {
    if (e.message !== 'GAME_RUNNING') return toast(e.message, 1);
    const v = await ask('游戏正在运行', '<p>如果你正在这个生涯里，游戏之后的存档会盖掉修改。请先在游戏里存好并退回主菜单，写入后再读档。</p>', [['', '取消'], ['go', '已在主菜单，继续', 'primary']]);
    if (v === 'go') try { done(await api(path, { team: S.team, ...body, force: true })); } catch (x) { toast(x.message, 1); }
  }
}
async function write() {
  if (!S?.ops.length) return;
  const v = await ask(`写入 ${S.save}`, `<p>会先备份当前文件，再写入下面的修改：</p><ul>${S.ops.map(o => `<li>${esc(o.label)}（${o.n} 处）</li>`).join('')}</ul>`, [['', '取消'], ['go', '备份并写入', 'primary']]);
  if (v !== 'go') return;
  $('#write').disabled = true; $('#write').textContent = '校验并写入中…';
  await forced('write', {}, async r => {
    S = r; await refresh();
    ask('写入完成', `<p>全部校验通过：</p><ul>${r.wrote.checks.map(c => `<li>${esc(c)}</li>`).join('')}</ul><p>原文件已备份，随时可以在“备份与还原”里换回来。</p>`, [['ok', '知道了', 'primary']]);
  });
  $('#write').disabled = false; $('#write').textContent = '写入存档';
}

document.addEventListener('click', async e => {
  const b = e.target.closest('button'); if (!b) return;
  const d = b.dataset;
  if (d.tab) { tab = d.tab; render(); $('#view').scrollTop = 0; }
  else if (d.person) { person = +d.person; render(); }
  else if (d.quick) { b.disabled = true; act('quick', { id: d.quick }, r => toast(r.changed ? `已改 ${r.changed} 处` : '已经是最好状态，不用改')); }
  else if (d.tune) { b.disabled = true; await loadTune(d.tune); b.disabled = false; }
  else if (d.save && d.save !== S?.save) {
    if (S?.ops.length && await ask('还有修改没写入', `<p>${esc(S.save)} 的 ${S.ops.length} 步修改会丢掉。</p>`, [['', '留下'], ['go', '丢掉并切换', 'danger']]) !== 'go') return;
    b.classList.add('on'); person = null; act('load', { name: d.save });
  }
  else if (d.restore) {
    if (await ask('还原备份', `<p>用这份备份覆盖 ${esc(S.save)}。当前文件会先自动备份${S.ops.length ? '，还没写入的修改会丢掉' : ''}。</p>`, [['', '取消'], ['go', '还原', 'primary']]) === 'go')
      forced('restore', { name: S.save, id: d.restore }, async () => { S = await api('state', { team: S.team }); await refresh(); toast('已还原，哈希核对一致'); });
  }
  else if (b.id === 'reload') refresh();
  else if (b.id === 'launch') {
    if (S?.ops.length && await ask('还有修改没写入', `<p>${esc(S.save)} 的 ${S.ops.length} 步修改还没写进存档，现在启动游戏不会生效。</p>`, [['', '先不启动'], ['go', '仍然启动', 'danger']]) !== 'go') return;
    b.disabled = true;
    try { await api('launch'); b.hidden = true; toast('游戏启动中'); } catch (x) { toast(x.message, 1); }
    b.disabled = false;
  }
  else if (b.id === 'undo') act('undo', {}, r => r.undone && toast('已撤销：' + r.undone));
  else if (b.id === 'discard') act('discard', {}, () => toast('修改已全部放弃'));
  else if (b.id === 'write') write();
});
document.addEventListener('change', e => {
  const t = e.target, d = t.dataset;
  if (t.id === 'team') { person = null; act('state', { team: +t.value }); }
  else if (d.toggle) act('toggle', { id: d.toggle, on: t.checked });
  else if (d.f) {
    const raw = t.value.replace(/[,，\s]/g, '');
    if (raw === '' || isNaN(raw)) { t.classList.add('bad'); return toast('请输入数字', 1); }
    t.classList.add('busy');
    act('set', { field: d.f, key: d.k.split(','), value: raw / d.scale });
  }
});
document.addEventListener('focusin', e => e.target.matches?.('input[data-f]') && e.target.select());
document.addEventListener('keydown', e => {
  if ($('#dlg').open) return;
  if (e.key === 'Enter' && e.target.dataset?.f) e.target.blur();
  if (e.ctrlKey && e.key === 's') { e.preventDefault(); document.activeElement?.blur(); write(); }
  if (e.ctrlKey && e.key === 'z' && !e.target.matches('input[data-f]')) { e.preventDefault(); $('#undo').click(); }
  if (e.altKey && TABS[e.key - 1]) { e.preventDefault(); tab = TABS[e.key - 1][0]; render(); }
});
addEventListener('beforeunload', e => { if (S?.ops.length) e.preventDefault(); });
new EventSource('/events?t=' + encodeURIComponent(token));
render(); refresh();
