"""Static assets of Synapse Studio: one page, plain CSS and JS (no CDN, no build step).

Layout: collapsible left navigation grouped by area (data engineering, analytics,
ML, AI, quality and delivery), a top bar with the current project and the user,
and hash-routed pages. Dynamic values are always inserted with textContent and
icons are built with createElementNS, never from HTML strings.
"""

from pathlib import Path

# Synapse logo (recovered from the original frontend); the menu uses the small square icon.
LOGO_PATH = Path(__file__).resolve().parents[3] / "assets" / "brand" / "synapse-icon.png"

INDEX = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Synapse Studio</title>
<link rel="icon" type="image/png" href="/static/logo.png">
<link rel="stylesheet" href="/static/app.css">
<script src="/static/app.js" defer></script>
</head>
<body>
<section id="login" class="login hidden">
  <div class="login-card">
    <div class="login-brand"><img class="logo-mark" src="/static/logo.png" alt="Synapse"><span>Synapse Studio</span></div>
    <p class="muted">Acesso do time. Contas sao criadas pelo administrador no terminal.</p>
    <form id="login-form">
      <label>Usuario <input name="username" autocomplete="username" required></label>
      <label>Senha <input name="password" type="password" autocomplete="current-password" required></label>
      <button type="submit" class="primary wide">Entrar</button>
      <p id="login-error" class="error"></p>
    </form>
  </div>
</section>
<div id="shell" class="shell hidden">
  <nav id="sidebar" class="sidebar" aria-label="Menu principal">
    <div class="side-brand"><img class="logo-mark" src="/static/logo.png" alt="Synapse"><span class="label">Synapse Studio</span></div>
    <button id="nav-new" class="nav-new"><span class="icon-slot" data-icon="plus"></span><span class="label">Novo projeto</span></button>
    <div id="nav" class="nav"></div>
    <button id="nav-collapse" class="nav-collapse" title="Recolher menu"><span class="icon-slot" data-icon="collapse"></span><span class="label">Recolher</span></button>
  </nav>
  <div class="main">
    <header class="topbar">
      <div class="crumbs"><span id="page-section" class="muted"></span><span id="page-title"></span></div>
      <div class="top-right">
        <label class="project-pick"><span class="muted small">Projeto</span><select id="project-select"></select></label>
        <div class="user">
          <button id="user-button" class="user-button"><span id="user-initials" class="avatar"></span><span id="user-name"></span></button>
          <div id="user-menu" class="user-menu hidden">
            <div id="user-role" class="muted small"></div>
            <button id="logout">Sair</button>
          </div>
        </div>
      </div>
    </header>
    <main id="page" class="page"></main>
  </div>
</div>
</body>
</html>
"""

CSS = """
:root {
  /* Synapse palette, sampled from the logo (assets/brand/synapse-logo.png): cyan -> blue -> violet -> purple */
  --cyan:#00d4ff; --sky:#0094ff; --royal:#2748ff; --violet:#6c48ff; --purple:#9b39ff;
  --brand:linear-gradient(135deg, var(--royal), var(--violet));
  --brand-line:linear-gradient(90deg, var(--cyan), var(--sky), var(--violet), var(--purple));
  --bg:#f6f7fd; --card:#ffffff; --ink:#14132b; --muted:#646482; --line:#e3e4f2;
  --side:#0c0b22; --side-ink:#dcdcf5; --side-muted:#8a89b3; --side-hover:#1a1840; --side-active:#241f5c;
  --accent:#2748ff; --blue:#2748ff; --ok:#15803d; --warn:#b45309; --off:#9ca3af; --bad:#b91c1c;
}
* { box-sizing:border-box; }
html, body { height:100%; }
body { margin:0; font-family:system-ui, -apple-system, "Segoe UI", sans-serif; background:var(--bg); color:var(--ink); font-size:14px; }
.hidden { display:none !important; }
button { font:inherit; cursor:pointer; border-radius:6px; border:1px solid var(--line); background:#fff; padding:7px 12px; color:var(--ink); }
button.primary { background:var(--brand); border-color:transparent; color:#fff; }
button.primary:hover, .nav-new:hover { filter:brightness(1.1); }
input:focus, textarea:focus, select:focus { outline:2px solid var(--violet); outline-offset:0; border-color:var(--violet); }
button.wide { width:100%; }
button:disabled { opacity:.45; cursor:not-allowed; }
input, textarea, select { font:inherit; width:100%; padding:8px; border:1px solid var(--line); border-radius:6px; background:#fff; margin-top:4px; }
label { display:block; margin:10px 0; }
.muted { color:var(--muted); } .small { font-size:12px; } .error { color:var(--bad); min-height:1em; }
.logo-mark { width:30px; height:30px; border-radius:8px; object-fit:cover; flex:none; background:var(--side); }
.login-brand .logo-mark { width:44px; height:44px; border-radius:10px; }
svg.icon { width:18px; height:18px; flex:none; stroke:currentColor; fill:none; stroke-width:1.8; stroke-linecap:round; stroke-linejoin:round; }

/* login */
.login { min-height:100%; display:grid; place-items:center; background:radial-gradient(circle at 30% 20%, #1b2a6b, transparent 45%), radial-gradient(circle at 75% 80%, #3a1d6e, transparent 45%), var(--side); }
.login-card { width:360px; background:#fff; border-radius:12px; padding:28px; }
.login-brand { display:flex; gap:10px; align-items:center; font-size:18px; font-weight:600; margin-bottom:8px; }

/* shell */
.shell { display:flex; height:100vh; }
.sidebar { width:240px; flex:none; background:var(--side); color:var(--side-ink); display:flex; flex-direction:column; transition:width .15s; overflow:hidden; }
.sidebar.collapsed { width:60px; }
.sidebar.collapsed .label, .sidebar.collapsed .nav-section { display:none; }
.side-brand { display:flex; gap:10px; align-items:center; padding:14px 16px; font-weight:600; color:#fff; white-space:nowrap; }
.nav-new { margin:4px 12px 10px; display:flex; gap:10px; align-items:center; background:var(--brand); border:none; color:#fff; padding:8px 10px; white-space:nowrap; }
.nav { flex:1; overflow-y:auto; padding-bottom:8px; }
.nav-section { padding:14px 18px 4px; font-size:11px; letter-spacing:.6px; text-transform:uppercase; color:var(--side-muted); white-space:nowrap; }
.nav-item { display:flex; gap:12px; align-items:center; width:100%; border:none; border-radius:0; background:transparent; color:var(--side-ink); padding:8px 18px; text-align:left; white-space:nowrap; border-left:3px solid transparent; }
.nav-item:hover { background:var(--side-hover); color:#fff; }
.nav-item.active { background:var(--side-active); color:#fff; border-left-color:var(--cyan); }
.nav-item.active svg.icon { color:var(--cyan); }
.nav-collapse { display:flex; gap:12px; align-items:center; margin:8px; background:transparent; border:1px solid #ffffff1f; color:var(--side-ink); white-space:nowrap; }
.main { flex:1; display:flex; flex-direction:column; min-width:0; }
.topbar { height:56px; flex:none; border-top:3px solid transparent; border-image:var(--brand-line) 1; display:flex; justify-content:space-between; align-items:center; padding:0 24px; background:#fff; border-bottom:1px solid var(--line); }
.crumbs { display:flex; gap:8px; align-items:baseline; font-size:16px; font-weight:600; }
.crumbs .muted { font-weight:400; font-size:13px; }
.crumbs .muted:not(:empty)::after { content:" /"; }
.top-right { display:flex; gap:16px; align-items:center; }
.project-pick { display:flex; gap:8px; align-items:center; margin:0; } .project-pick select { width:220px; margin:0; }
.user { position:relative; }
.user-button { display:flex; gap:8px; align-items:center; border:none; background:transparent; }
.avatar { display:inline-grid; place-items:center; width:30px; height:30px; border-radius:50%; background:var(--brand); color:#fff; font-size:12px; font-weight:600; }
.user-menu { position:absolute; right:0; top:42px; background:#fff; border:1px solid var(--line); border-radius:8px; padding:10px; min-width:180px; box-shadow:0 8px 24px #1018281f; z-index:5; display:grid; gap:8px; }
.page { flex:1; overflow-y:auto; padding:24px; }

/* content */
.card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:18px; margin-bottom:16px; }
h1 { font-size:20px; margin:0 0 6px; } h2 { font-size:15px; margin:0 0 10px; }
.tiles { display:grid; grid-template-columns:repeat(auto-fit, minmax(180px, 1fr)); gap:16px; margin-bottom:16px; }
.tile { background:#fff; border:1px solid var(--line); border-radius:10px; padding:16px; }
.tile .value { font-size:28px; font-weight:600; margin-top:4px; }
.grid { display:grid; grid-template-columns:repeat(auto-fill, minmax(260px, 1fr)); gap:16px; }
.project-card { cursor:pointer; } .project-card:hover { border-color:var(--violet); }
.chips { display:flex; gap:6px; flex-wrap:wrap; margin:8px 0; }
.chip { font-size:12px; padding:2px 9px; border-radius:999px; background:#eeedff; color:#3a2fa8; border:1px solid #dcd9ff; }
button.chip { padding:3px 10px; }
.badge { display:inline-block; font-size:12px; padding:2px 9px; border-radius:999px; background:#eef2f6; white-space:nowrap; }
.badge.done, .badge.succeeded { background:#dcfae6; color:var(--ok); }
.badge.pending, .badge.running { background:#fef0c7; color:var(--warn); }
.badge.not_contracted { color:var(--off); }
.badge.failed { background:#fee4e2; color:var(--bad); }
.bar { height:6px; background:#eef2f6; border-radius:999px; overflow:hidden; min-width:80px; } .bar div { height:100%; background:var(--brand-line); }
table { width:100%; border-collapse:collapse; } th, td { text-align:left; padding:9px 8px; border-bottom:1px solid var(--line); vertical-align:middle; }
th { font-size:12px; color:var(--muted); font-weight:600; text-transform:uppercase; letter-spacing:.4px; }
tr.clickable { cursor:pointer; } tr.clickable:hover { background:#f8fafc; }
.stage { display:flex; justify-content:space-between; gap:16px; align-items:flex-start; }
.stage.not_contracted { opacity:.55; }
.stage.next { border-left:4px solid var(--violet); }
.actions { display:flex; gap:6px; flex-wrap:wrap; justify-content:flex-end; align-items:center; }
.params { display:flex; gap:6px; } .params input { width:140px; margin:0; }
.row { display:flex; gap:8px; align-items:center; flex-wrap:wrap; } .spread { justify-content:space-between; }
pre { background:#0f1623; color:#d0d5dd; padding:12px; border-radius:8px; max-height:420px; overflow:auto; white-space:pre-wrap; font-size:12px; margin:0; }
.answer { white-space:pre-wrap; padding:12px; background:#f8fafc; border-radius:8px; margin-top:10px; }
.modules label { display:flex; gap:8px; align-items:flex-start; } .modules input { width:auto; margin-top:3px; } .modules small { display:block; color:var(--muted); }
fieldset { border:1px solid var(--line); border-radius:8px; margin:12px 0; } legend { padding:0 6px; }
.empty { color:var(--muted); padding:16px 0; }
.form { max-width:760px; }
"""

JS = r"""
'use strict';
const ICONS = {
  home: ['M3 11l9-8 9 8', 'M5 10v10h14V10'],
  folder: ['M3 6h6l2 2h10v11H3z'],
  play: ['M6 4l14 8-14 8z'],
  database: ['M4 6c0-2 16-2 16 0s-16 2-16 0', 'M4 6v12c0 2 16 2 16 0V6', 'M4 12c0 2 16 2 16 0'],
  layers: ['M12 3l9 5-9 5-9-5z', 'M3 13l9 5 9-5'],
  chart: ['M4 20V10', 'M10 20V4', 'M16 20v-7', 'M3 20h18'],
  cpu: ['M7 7h10v10H7z', 'M10 3v4', 'M14 3v4', 'M10 17v4', 'M14 17v4', 'M3 10h4', 'M3 14h4', 'M17 10h4', 'M17 14h4'],
  spark: ['M12 3v5', 'M12 16v5', 'M3 12h5', 'M16 12h5', 'M6 6l3 3', 'M15 15l3 3', 'M18 6l-3 3', 'M9 15l-3 3'],
  chat: ['M4 5h16v11H9l-5 4z'],
  help: ['M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z', 'M9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.7.3-1 .9-1 1.7', 'M12 17h.01'],
  shield: ['M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z', 'M9 12l2 2 4-4'],
  rocket: ['M5 15c-1 2-1 4-1 4s2 0 4-1', 'M9 15l-3-3c2-6 7-9 13-9 0 6-3 11-9 13z', 'M15 9h.01'],
  list: ['M8 6h13', 'M8 12h13', 'M8 18h13', 'M3 6h.01', 'M3 12h.01', 'M3 18h.01'],
  plus: ['M12 5v14', 'M5 12h14'],
  collapse: ['M15 6l-6 6 6 6'],
};
const NAV = [
  { section: '', items: [
    { route: 'home', label: 'Inicio', icon: 'home' },
    { route: 'projects', label: 'Projetos', icon: 'folder' },
    { route: 'runs', label: 'Execucoes', icon: 'play' } ] },
  { section: 'Engenharia de Dados', items: [
    { route: 'stage/data_quality', label: 'QA de dados', icon: 'database' },
    { route: 'stage/data_engineering', label: 'Pipelines e modelo', icon: 'layers' } ] },
  { section: 'Analise', items: [
    { route: 'stage/analytics', label: 'KPIs e dashboards', icon: 'chart' } ] },
  { section: 'Machine Learning', items: [
    { route: 'stage/ml', label: 'Modelos', icon: 'cpu' } ] },
  { section: 'IA', items: [
    { route: 'stage/ai', label: 'RAG e agentes', icon: 'spark' },
    { route: 'stage/chatbot', label: 'Chatbot', icon: 'chat' },
    { route: 'ask', label: 'Pergunte a IA', icon: 'help' } ] },
  { section: 'Qualidade e entrega', items: [
    { route: 'stage/qa', label: 'QA e UAT', icon: 'shield' },
    { route: 'stage/cicd', label: 'CI/CD', icon: 'rocket' } ] },
  { section: 'Administracao', permission: 'audit', items: [
    { route: 'audit', label: 'Auditoria', icon: 'list' } ] },
];
const STATUS = { done: 'concluida', pending: 'pendente', not_contracted: 'nao contratada', running: 'executando', succeeded: 'ok', failed: 'falhou' };
const state = { me: null, catalog: null, overview: null, project: sessionStorage.getItem('project') || '', timer: null };
const $ = (id) => document.getElementById(id);

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? '' : value);
  }
  for (const child of children.flat()) if (child !== null && child !== undefined) node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  return node;
}
function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('class', 'icon'); svg.setAttribute('aria-hidden', 'true');
  for (const d of ICONS[name] || []) { const path = document.createElementNS('http://www.w3.org/2000/svg', 'path'); path.setAttribute('d', d); svg.append(path); }
  return svg;
}
const can = (permission) => !!state.me && state.me.permissions.includes(permission);
const badge = (status) => el('span', { class: 'badge ' + status }, STATUS[status] || status);
const bar = (value) => { const fill = el('div'); fill.style.width = Math.round(value * 100) + '%'; return el('div', { class: 'bar' }, fill); };
const go = (route) => { location.hash = '#/' + route; };
const stageLabel = (id) => ((state.overview && state.overview.stages.find((stage) => stage.id === id)) || { label: id }).label;
const moduleLabel = (id) => ((state.catalog && state.catalog.modules.find((module) => module.id === id)) || { label: id }).label;

async function api(method, path, body) {
  const headers = {};
  if (method !== 'GET') { headers['Content-Type'] = 'application/json'; if (state.me) headers['X-CSRF-Token'] = state.me.csrf; }
  const response = await fetch(path, { method, headers, body: body ? JSON.stringify(body) : undefined, credentials: 'same-origin' });
  const data = await response.json().catch(() => ({}));
  if (response.status === 401 && path !== '/api/login') showLogin();
  if (!response.ok) throw new Error(data.error || ('erro ' + response.status));
  return data;
}

/* ---------- shell ---------- */
function showLogin() { state.me = null; $('shell').classList.add('hidden'); $('login').classList.remove('hidden'); }

async function enterShell() {
  $('login').classList.add('hidden'); $('shell').classList.remove('hidden');
  $('user-name').textContent = state.me.display_name;
  $('user-initials').textContent = state.me.display_name.split(/\s+/).map((part) => part[0]).slice(0, 2).join('').toUpperCase();
  $('user-role').textContent = 'Perfil: ' + state.me.role;
  $('nav-new').disabled = !can('create_project');
  for (const slot of document.querySelectorAll('.icon-slot')) slot.replaceWith(icon(slot.dataset.icon));
  buildNav();
  state.catalog = await api('GET', '/api/catalog');
  await refreshOverview();
  if (!location.hash) go('home'); else render();
}

function buildNav() {
  const nav = $('nav'); nav.replaceChildren();
  for (const group of NAV) {
    if (group.permission && !can(group.permission)) continue;
    if (group.section) nav.append(el('div', { class: 'nav-section' }, group.section));
    for (const item of group.items) nav.append(el('button', { class: 'nav-item', 'data-route': item.route, title: item.label, onclick: () => go(item.route) }, icon(item.icon), el('span', { class: 'label' }, item.label)));
  }
}

function markNav(route) {
  for (const item of document.querySelectorAll('.nav-item')) {
    const target = item.dataset.route;
    item.classList.toggle('active', route === target || route.startsWith(target + '/') || (target === 'projects' && route.startsWith('project/')) || (target === 'runs' && route.startsWith('run/')));
  }
}

async function refreshOverview() {
  state.overview = await api('GET', '/api/overview');
  const names = state.overview.projects.map((project) => project.name);
  if (state.project && !names.includes(state.project)) setProject('');
  $('project-select').replaceChildren(el('option', { value: '' }, '(nenhum)'), ...state.overview.projects.map((project) => el('option', { value: project.name, selected: project.name === state.project }, project.name)));
}

function setProject(name) {
  state.project = name; sessionStorage.setItem('project', name); $('project-select').value = name;
}

function setTitle(section, title) { $('page-section').textContent = section; $('page-title').textContent = title; }

/* ---------- router ---------- */
async function render() {
  clearTimeout(state.timer);
  const route = location.hash.replace(/^#\/?/, '') || 'home';
  markNav(route);
  const page = $('page');
  const [head, ...rest] = route.split('/');
  const arg = decodeURIComponent(rest.join('/'));
  try {
    if (head === 'home') await pageHome(page);
    else if (head === 'projects') await pageProjects(page);
    else if (head === 'project') await pageProject(page, arg);
    else if (head === 'stage') await pageStage(page, arg);
    else if (head === 'runs') await pageRuns(page);
    else if (head === 'run') await pageRun(page, arg);
    else if (head === 'ask') pageAsk(page);
    else if (head === 'audit') await pageAudit(page);
    else if (head === 'new') pageNew(page);
    else go('home');
  } catch (error) { page.replaceChildren(el('div', { class: 'card error' }, error.message)); }
}

/* ---------- pages ---------- */
async function pageHome(page) {
  setTitle('', 'Inicio');
  await refreshOverview();
  const projects = state.overview.projects;
  const pending = projects.reduce((total, project) => total + Object.values(project.stages).filter((status) => status === 'pending').length, 0);
  const jobs = (await api('GET', '/api/jobs')).jobs.slice(0, 6);
  page.replaceChildren(
    el('div', { class: 'card' }, el('h1', {}, 'Ola, ' + state.me.display_name.split(' ')[0]),
      el('p', { class: 'muted' }, 'Jornada: Engenharia de Dados → Analise e Visualizacao → ML → IA (RAG e agentes) → Chatbot. Cada cliente contrata todos os modulos ou so parte deles.')),
    el('div', { class: 'tiles' },
      tile('Projetos', projects.length), tile('Etapas pendentes', pending), tile('Execucoes em andamento', state.overview.running_jobs),
      tile('Concluidos', projects.filter((project) => project.progress >= 1).length)),
    el('div', { class: 'card' }, el('h2', {}, 'Proximos passos'), projectsTable(projects)),
    el('div', { class: 'card' }, el('div', { class: 'row spread' }, el('h2', {}, 'Execucoes recentes'), el('button', { onclick: () => go('runs') }, 'Ver todas')), jobsTable(jobs)));
}

function tile(label, value) { return el('div', { class: 'tile' }, el('div', { class: 'muted small' }, label), el('div', { class: 'value' }, value)); }

function projectsTable(projects) {
  if (!projects.length) return el('p', { class: 'empty' }, 'Nenhum projeto ainda. Use "Novo projeto" no menu.');
  return el('table', {}, el('thead', {}, el('tr', {}, el('th', {}, 'Projeto'), el('th', {}, 'Modulos'), el('th', {}, 'Progresso'), el('th', {}, 'Proxima etapa'))),
    el('tbody', {}, projects.map((project) => el('tr', { class: 'clickable', onclick: () => { setProject(project.name); go('project/' + encodeURIComponent(project.name)); } },
      el('td', {}, el('strong', {}, project.name), el('div', { class: 'muted small' }, project.label)),
      el('td', {}, el('div', { class: 'chips' }, project.modules.map((module) => el('span', { class: 'chip' }, moduleLabel(module))))),
      el('td', {}, el('div', { class: 'row' }, bar(project.progress), el('span', { class: 'small muted' }, Math.round(project.progress * 100) + '%'))),
      el('td', {}, project.next_stage ? stageLabel(project.next_stage) : el('span', { class: 'badge done' }, 'jornada concluida'))))));
}

function jobsTable(jobs) {
  if (!jobs.length) return el('p', { class: 'empty' }, 'Nenhuma execucao nesta sessao do servidor.');
  return el('table', {}, el('thead', {}, el('tr', {}, el('th', {}, 'Inicio'), el('th', {}, 'Acao'), el('th', {}, 'Projeto'), el('th', {}, 'Usuario'), el('th', {}, 'Status'))),
    el('tbody', {}, jobs.map((job) => el('tr', { class: 'clickable', onclick: () => go('run/' + job.id) },
      el('td', {}, job.started_at.replace('T', ' ')), el('td', {}, actionLabel(job.action)), el('td', {}, job.project), el('td', {}, job.user), el('td', {}, badge(job.status))))));
}

function actionLabel(id) { return id === 'create_project' ? 'Criar projeto' : id.replace(/_/g, ' '); }

async function pageProjects(page) {
  setTitle('', 'Projetos');
  await refreshOverview();
  const cards = state.overview.projects.map((project) => el('div', { class: 'card project-card', onclick: () => { setProject(project.name); go('project/' + encodeURIComponent(project.name)); } },
    el('div', { class: 'row spread' }, el('h2', {}, project.name), el('span', { class: 'small muted' }, Math.round(project.progress * 100) + '%')),
    el('div', { class: 'muted small' }, project.label),
    el('div', { class: 'chips' }, project.modules.map((module) => el('span', { class: 'chip' }, moduleLabel(module)))), bar(project.progress)));
  page.replaceChildren(el('div', { class: 'row spread' }, el('p', { class: 'muted' }, 'Pasta: ' + (await api('GET', '/api/projects')).root),
    el('button', { class: 'primary', disabled: !can('create_project'), onclick: () => go('new') }, 'Novo projeto')),
    cards.length ? el('div', { class: 'grid' }, cards) : el('p', { class: 'empty' }, 'Nenhum projeto ainda.'));
}

async function pageProject(page, name) {
  setProject(name);
  const data = await api('GET', '/api/projects/' + encodeURIComponent(name));
  setTitle('Projetos', data.project);
  page.replaceChildren(
    el('div', { class: 'card' }, el('div', { class: 'row spread' }, el('h1', {}, data.project + ' - ' + data.label), el('span', { class: 'badge' }, Math.round(data.progress * 100) + '% da jornada')),
      el('div', { class: 'chips' }, data.modules.map((module) => el('span', { class: 'chip' }, moduleLabel(module)))), bar(data.progress)),
    ...data.stages.map((stage) => stageCard(data.project, stage, data.next_stage === stage.id)));
}

function stageCard(project, stage, isNext) {
  const inputs = {};
  const buttons = stage.actions.map((action) => {
    for (const name of action.params) inputs[name] = inputs[name] || el('input', { placeholder: name === 'source' ? 'fonte (id)' : 'destino (id)' });
    return el('button', { disabled: !can(action.permission), title: can(action.permission) ? '' : 'Seu perfil nao permite', onclick: () => runAction(project, action, inputs) },
      action.label + (action.permission === 'approve' ? ' (aprovacao)' : ''));
  });
  return el('div', { class: 'card stage ' + stage.status + (isNext ? ' next' : '') },
    el('div', {}, el('h2', {}, stage.label), badge(stage.status), isNext ? el('span', { class: 'small muted' }, '  proxima etapa') : null),
    el('div', { class: 'actions' }, Object.keys(inputs).length ? el('div', { class: 'params' }, Object.values(inputs)) : null, buttons));
}

async function runAction(project, action, inputs) {
  const params = {};
  for (const name of action.params) params[name] = inputs[name].value.trim();
  try {
    const job = await api('POST', '/api/projects/' + encodeURIComponent(project) + '/actions/' + action.id, { params });
    go('run/' + job.id);
  } catch (error) { alert(error.message); }
}

async function pageStage(page, stageId) {
  await refreshOverview();
  const label = stageLabel(stageId);
  setTitle(sectionOf(stageId), label);
  const involved = state.overview.projects.filter((project) => project.stages[stageId] && project.stages[stageId] !== 'not_contracted');
  const panel = el('div', { class: 'card' }, el('h2', {}, 'Acoes no projeto atual'));
  if (!state.project) panel.append(el('p', { class: 'empty' }, 'Escolha um projeto no seletor do topo.'));
  else {
    const data = await api('GET', '/api/projects/' + encodeURIComponent(state.project));
    const stage = data.stages.find((item) => item.id === stageId);
    if (!stage || stage.status === 'not_contracted') panel.append(el('p', { class: 'empty' }, state.project + ' nao contratou este modulo.'));
    else panel.append(stageCard(data.project, stage, data.next_stage === stageId));
  }
  const table = involved.length ? el('table', {}, el('thead', {}, el('tr', {}, el('th', {}, 'Projeto'), el('th', {}, 'Status'), el('th', {}, 'Progresso da jornada'))),
    el('tbody', {}, involved.map((project) => el('tr', { class: 'clickable', onclick: () => { setProject(project.name); render(); } },
      el('td', {}, el('strong', {}, project.name), el('div', { class: 'muted small' }, project.label)), el('td', {}, badge(project.stages[stageId])),
      el('td', {}, el('div', { class: 'row' }, bar(project.progress), el('span', { class: 'small muted' }, Math.round(project.progress * 100) + '%')))))))
    : el('p', { class: 'empty' }, 'Nenhum projeto contratou este modulo.');
  page.replaceChildren(panel, el('div', { class: 'card' }, el('h2', {}, 'Projetos com esta etapa'), table));
}

function sectionOf(stageId) {
  const group = NAV.find((item) => item.items.some((entry) => entry.route === 'stage/' + stageId));
  return group ? group.section : '';
}

async function pageRuns(page) {
  setTitle('', 'Execucoes');
  const data = await api('GET', '/api/jobs');
  page.replaceChildren(el('div', { class: 'card' }, el('h2', {}, 'Execucoes desta sessao do servidor'), jobsTable(data.jobs),
    el('p', { class: 'muted small' }, 'O historico completo fica na Auditoria (admin).')));
}

async function pageRun(page, id) {
  const job = await api('GET', '/api/jobs/' + encodeURIComponent(id));
  setTitle('Execucoes', actionLabel(job.action) + ' - ' + job.project);
  page.replaceChildren(el('div', { class: 'card' },
    el('div', { class: 'row spread' }, el('h2', {}, actionLabel(job.action)), badge(job.status)),
    el('p', { class: 'muted small' }, 'Projeto ' + job.project + ' | por ' + job.user + ' | inicio ' + job.started_at.replace('T', ' ') + (job.finished_at ? ' | fim ' + job.finished_at.replace('T', ' ') : '')),
    el('pre', {}, job.output || 'Executando...'),
    el('div', { class: 'row' }, el('button', { onclick: () => { setProject(job.project); go('project/' + encodeURIComponent(job.project)); } }, 'Abrir projeto'))));
  if (job.status === 'running') state.timer = setTimeout(render, 2000);
  else if (job.action === 'create_project') await refreshOverview();
}

function pageAsk(page) {
  setTitle('IA', 'Pergunte a IA');
  const answer = el('div', { class: 'answer hidden' });
  const form = el('form', {}, el('p', { class: 'muted' }, state.project ? 'Contexto: jornada do projeto ' + state.project + '.' : 'Sem projeto selecionado: perguntas gerais sobre a jornada.'),
    el('textarea', { name: 'question', rows: 4, maxlength: 2000, placeholder: 'Ex.: qual o proximo passo deste projeto?' }),
    el('div', { class: 'row' }, el('button', { type: 'submit', class: 'primary', disabled: !can('ask') }, 'Perguntar')));
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    answer.classList.remove('hidden'); answer.textContent = 'Pensando...';
    try {
      const path = state.project ? '/api/projects/' + encodeURIComponent(state.project) + '/ask' : '/api/ask';
      const result = await api('POST', path, { question: new FormData(form).get('question') });
      answer.textContent = result.text || ('Sem resposta (' + result.status + ').');
    } catch (error) { answer.textContent = error.message; }
  });
  page.replaceChildren(el('div', { class: 'card form' }, el('h2', {}, 'Pergunte a IA'), form, answer,
    el('p', { class: 'muted small' }, 'As perguntas passam pelo LlmGateway: modelo por custo, bloqueio de segredos e dados pessoais, e registro na auditoria.')));
}

async function pageAudit(page) {
  setTitle('Administracao', 'Auditoria');
  const data = await api('GET', '/api/audit');
  page.replaceChildren(el('div', { class: 'card' }, el('table', {}, el('thead', {}, el('tr', {}, el('th', {}, 'Quando'), el('th', {}, 'Usuario'), el('th', {}, 'Evento'), el('th', {}, 'Detalhe'))),
    el('tbody', {}, data.events.reverse().map((event) => {
      const { at, user, event: name, role, ...rest } = event;
      return el('tr', {}, el('td', {}, at.replace('T', ' ')), el('td', {}, (user || '-') + (role ? ' (' + role + ')' : '')), el('td', {}, name), el('td', { class: 'small' }, JSON.stringify(rest)));
    })))));
}

function pageNew(page) {
  setTitle('Projetos', 'Novo projeto');
  const error = el('p', { class: 'error' });
  const boxes = state.catalog.modules.map((module) => el('label', {}, el('input', { type: 'checkbox', name: 'modules', value: module.id }), el('span', {}, module.order + '. ' + module.label, el('small', {}, module.description))));
  const presets = state.catalog.presets.map((preset) => el('button', { type: 'button', class: 'chip', onclick: () => { for (const box of form.querySelectorAll('input[name=modules]')) box.checked = preset.modules.includes(box.value); } }, preset.label));
  const form = el('form', {},
    el('label', {}, 'Nome do projeto', el('input', { name: 'name', pattern: '[A-Za-z0-9_-]{1,64}', required: true })),
    el('label', {}, 'Objetivo', el('textarea', { name: 'goal', rows: 2, required: true })),
    el('label', {}, 'Problema de negocio', el('textarea', { name: 'problem', rows: 2, required: true })),
    el('label', {}, 'Metrica de sucesso ou criterio de aceite', el('input', { name: 'metric', required: true })),
    el('label', {}, 'Dados e fontes disponiveis', el('input', { name: 'sources', required: true })),
    el('label', {}, 'Nivel de risco', el('select', { name: 'risk' }, state.catalog.risk_levels.map((level) => el('option', { value: level }, level)))),
    el('fieldset', {}, el('legend', {}, 'Modulos contratados'), el('div', { class: 'chips' }, el('span', { class: 'muted small' }, 'Atalhos:'), presets), el('div', { class: 'modules' }, boxes)),
    el('div', { class: 'row' }, el('button', { type: 'submit', class: 'primary' }, 'Criar projeto'), el('button', { type: 'button', onclick: () => go('projects') }, 'Cancelar')), error);
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const data = new FormData(form);
    const body = Object.fromEntries(['name', 'goal', 'problem', 'metric', 'sources', 'risk'].map((key) => [key, String(data.get(key) || '')]));
    body.modules = data.getAll('modules').map(String);
    if (!body.modules.length) { error.textContent = 'Escolha ao menos um modulo.'; return; }
    try { const job = await api('POST', '/api/projects', body); go('run/' + job.id); } catch (failure) { error.textContent = failure.message; }
  });
  page.replaceChildren(el('div', { class: 'card form' }, el('p', { class: 'muted' }, 'Briefing minimo, igual ao do chat. Nada e inventado: campos vazios impedem a criacao.'), form));
}

/* ---------- boot ---------- */
document.addEventListener('DOMContentLoaded', () => {
  $('login-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const form = new FormData(event.target);
    try {
      state.me = await api('POST', '/api/login', { username: form.get('username'), password: form.get('password') });
      event.target.reset(); $('login-error').textContent = ''; await enterShell();
    } catch (error) { $('login-error').textContent = error.message; }
  });
  $('nav-new').addEventListener('click', () => go('new'));
  $('nav-collapse').addEventListener('click', () => { $('sidebar').classList.toggle('collapsed'); localStorage.setItem('nav-collapsed', $('sidebar').classList.contains('collapsed') ? '1' : ''); });
  if (localStorage.getItem('nav-collapsed')) $('sidebar').classList.add('collapsed');
  $('project-select').addEventListener('change', (event) => { setProject(event.target.value); render(); });
  $('user-button').addEventListener('click', () => $('user-menu').classList.toggle('hidden'));
  $('logout').addEventListener('click', async () => { await api('POST', '/api/logout', {}); $('user-menu').classList.add('hidden'); showLogin(); });
  window.addEventListener('hashchange', render);
  api('GET', '/api/me').then((me) => { state.me = me; return enterShell(); }).catch(showLogin);
});
"""

ASSETS = {
    "/": ("text/html; charset=utf-8", INDEX),
    "/index.html": ("text/html; charset=utf-8", INDEX),
    "/static/app.css": ("text/css; charset=utf-8", CSS),
    "/static/app.js": ("application/javascript; charset=utf-8", JS),
}
