// Run with node --test tests/test_dashboard_trends.js. No server or network needed.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../frontend/dashboard.html'), 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const production = 'mini-14b';
const complete = {
  counts: {xueqiu: 4, weibo: 6, xiaohongshu: 8}, run_count: 2, missing: [], complete: true,
};

function dashboard(payload, chartLoaded = true) {
  const elements = {};
  function element() {
    return {
      style: {}, parentElement: {}, getContext() { return this; },
    };
  }
  const get = id => elements[id] ??= element();
  class Chart {
    constructor(canvas, config) { this.canvas = canvas; canvas.chart = config; }
    destroy() { delete this.canvas.chart; }
  }
  const page = {
    fetch: () => new Promise(() => {}),
    document: {getElementById: get, querySelector: () => null, querySelectorAll: () => []},
    Chart: chartLoaded ? Chart : undefined,
  };
  vm.runInNewContext(script, page);
  page.renderDashboard(payload);
  return {
    get,
    date(day) { get('history-date').value = day; get('history-date').onchange(); },
    cards: () => get('cards').innerHTML,
    status: () => get('collection-health').innerHTML,
    chart: () => get('chart-gold').chart,
  };
}

function snapshot(date, score, n = 10, outlook = n) {
  const llm_profile = {
    market_sentiment_index: score, analyzed_posts: n, known_outlook_posts: outlook, outlook_index: 75,
  };
  const trends = {
    date, index: score, post_count: n, day_ok: n >= 10, outlook_ok: outlook >= 10,
    trend3: {index: 0, post_count: 33, platform_count: 2, reason: ''},
    trend7: {index: -16, post_count: 56, platform_count: 3, reason: ''},
  };
  const details = {llm_profile, trends, platform_breakdown: {weibo: {llm_profile}}, platform_divergence: 0};
  return {date, sectors: {gold: {index: score, details}}};
}

function payload(days) {
  return {
    model_daily_snapshots: {[production]: days},
    model_sector_history: {[production]: {gold: days.map(day => day.sectors.gold.details.trends)}},
    collection_health: Object.fromEntries(days.map(day => [day.date, complete])),
  };
}

test('R2 shows direction counts without comparing to old strength scores', () => {
  const day = snapshot('2026-09-02', 10);
  const details = day.sectors.gold.details;
  details.skipped_posts = 3;
  details.trends.direction_only = true;
  Object.assign(details.llm_profile, {
    direction_only: true, sentiment: {positive: 4, neutral: 3, negative: 3},
  });
  const cards = dashboard(payload([snapshot('2026-09-01', 1), day])).cards();
  assert.match(cards, /正面 4 · 负面 3/);
  assert.match(cards, /中性 3 · 跳过 3/);
  assert.doesNotMatch(cards, /单日未来预期|持仓状况|操作意图|单日原始分较前一日|被套/);
});

test('the selected day stays empty until Mac mini has a snapshot, even with other results', () => {
  const data = payload([snapshot('2026-09-01', 44)]);
  const newer = snapshot('2026-09-02', 88);
  data.model_comparison = {profiles: [{profile: 'macbook-27b', ...newer}]};
  data.model_daily_snapshots['macbook-27b'] = [newer];
  data.model_sector_history['macbook-27b'] = {gold: [newer.sectors.gold.details.trends]};
  data.latest = {profile: production, ...snapshot(newer.date, 77)};
  data.collection_health[newer.date] = complete;
  const ui = dashboard(data);
  assert.match(ui.cards(), /暂无 Mac mini 判定结果/);
  assert.doesNotMatch(ui.cards(), /44|77|88/);
  assert.match(ui.status(), /2026-09-02/);
  assert.match(ui.status(), /合计 18 帖/);
  assert.equal(ui.chart().data.datasets[2].data.at(-1), null);
  ui.date('2026-09-01');
  assert.match(ui.cards(), /\+44/);
  assert.equal(ui.chart().data.labels.at(-1), '09-01');
  assert.equal(ui.chart().data.datasets[2].data.at(-1), 44);
  ui.date(newer.date);
  assert.match(ui.cards(), /暂无 Mac mini 判定结果/);
  assert.equal(ui.chart().data.datasets[2].data.at(-1), null);
});

test('missing day shortcuts always change the visible date and never copy an old reading forward', () => {
  const days = series(4);
  const data = payload(days);
  for (const s of days) s.sectors.storage = s.sectors.semiconductor = s.sectors.gold;
  const history = data.model_sector_history[production];
  history.storage = history.semiconductor = history.gold;
  history.storage[3].trend7.reason = '缺少雪球';
  data.collection_health['2026-09-05'] = complete;
  const ui = dashboard(data);
  assert.match(ui.cards(), /暂无 Mac mini 判定结果/);
  const completeReport = ui.get('complete-report');
  assert.equal(completeReport.hidden, false);
  assert.match(completeReport.textContent, /2026-09-03/);
  completeReport.onclick();
  assert.equal(ui.get('history-date').value, '2026-09-03');
  assert.match(ui.cards(), /关注速度/);
  ui.get('previous-report').onclick();
  assert.match(ui.cards(), /暂无 Mac mini 判定结果/);
  ui.get('previous-report').onclick();
  assert.equal(ui.get('history-date').value, '2026-09-04');
});

test('other profiles cannot set the report date or override the Mac mini score', () => {
  const mini = snapshot('2026-09-01', 18);
  const data = payload([mini]);
  const other = 'local-consensus-cloud';
  const stale = snapshot(mini.date, -48);
  const newer = snapshot('2026-09-04', 61);
  data.model_daily_snapshots[other] = [stale, newer];
  data.model_sector_history[other] = {gold: [stale.sectors.gold.details.trends]};
  data.latest = {profile: other, ...newer};
  const ui = dashboard(data);
  assert.match(ui.cards(), /\+18/);
  assert.doesNotMatch(ui.get('history-date').innerHTML, /2026-09-04/);
  assert.equal(ui.chart().data.datasets[2].data.at(-1), 18);
  assert.match(ui.get('update-time').textContent, /Mac mini.*2026-09-01/);
});

test('true zero, missing source, low samples and independent outlook counts stay distinct', () => {
  const data = payload([
    snapshot('2026-09-01', 0), snapshot('2026-09-02', 15, 10, 1),
    snapshot('2026-09-03', -62, 3), snapshot('2026-09-04', -41),
  ]);
  data.collection_health['2026-09-04'] = {
    counts: {...complete.counts, weibo: 0}, run_count: 2, missing: ['weibo'], complete: false,
  };
  const ui = dashboard(data);
  assert.match(ui.status(), /缺源 · 微博，暂停综合趋势/);
  assert.match(ui.cards(), /暂不判断/);
  assert.match(ui.cards(), /-41/);
  assert.doesNotMatch(ui.cards(), /较前一日|恐慌|看涨/);
  assert.equal(ui.chart().data.datasets[0].data.at(-1), null);
  ui.date('2026-09-03');
  assert.match(ui.cards(), /有效观点 3 条/);
  assert.doesNotMatch(ui.cards(), /较前一日|恐慌/);
  assert.equal(ui.chart().data.labels.length, 3);
  ui.date('2026-09-02');
  assert.match(ui.cards(), /class="value"[^>]*>0</);
  assert.match(ui.cards(), /明确预期 1 条/);
  assert.doesNotMatch(ui.cards(), /看涨/);
  assert.match(ui.cards(), /较前一日.*\+15/);
  assert.match(ui.cards(), /不可比/);
  assert.equal(ui.chart().data.datasets[2].data[0], 0);
});

test('gaps break every line and disable daily deltas, including in chart tooltips', () => {
  const data = payload([snapshot('2026-09-01', 31), snapshot('2026-09-03', 12)]);
  const ui = dashboard(data);
  assert.doesNotMatch(ui.cards(), /较前一日/);
  const {data: chart, options} = ui.chart();
  assert.equal(chart.datasets.length, 3);
  for (const series of chart.datasets) {
    assert.equal(series.spanGaps, false);
    assert.equal(series.data[1], null);
  }
  assert.doesNotMatch(options.plugins.tooltip.callbacks.afterBody([{dataIndex: 2}]).join(), /较前一日/);
});

test('missing batch, unverified legacy data and zero opinions never create a score', () => {
  const day = snapshot('2026-09-01', null, 0);
  const data = payload([day]);
  data.collection_health[day.date] = {...complete, run_count: 0, complete: false};
  const ui = dashboard(data);
  assert.match(ui.status(), /无采集批次/);
  assert.doesNotMatch(ui.cards(), /<strong[^>]*>0<|看涨|中性/);
  const legacy = dashboard({latest: snapshot('2026-09-01', 52)});
  assert.match(legacy.status(), /采集状态未验证/);
  assert.match(legacy.cards(), /暂无 Mac mini 判定结果/);
  assert.doesNotMatch(legacy.cards(), /\+52|贪婪|看涨|中性/);
});

test('a rejected window shows its own reason, never the daily score', () => {
  const day = snapshot('2026-09-04', 49);
  const trend = day.sectors.gold.details.trends.trend3;
  Object.assign(trend, {index: null, reason: '09-02 缺少微博'});
  const ui = dashboard(payload([day]));
  assert.match(ui.cards(), /class="value"[^>]*>—</);
  assert.match(ui.cards(), /09-02 缺少微博/);
  assert.match(ui.cards(), /33 条观点 · 2 平台/);
  assert.match(ui.cards(), /\+49/);
  assert.equal(ui.chart().data.datasets[0].data[0], null);
  assert.equal(ui.chart().data.datasets[1].data[0], -16);
  const offline = dashboard(payload([day]), false);
  assert.match(offline.cards(), /09-02 缺少微博/);
  assert.match(offline.get('chart-caption').textContent, /图表组件加载失败/);
});

test('legacy batches, summaries, keywords and unscoped history cannot take over', () => {
  const day = snapshot('2026-09-04', 57);
  const ui = dashboard({
    collection_health: {[day.date]: complete},
    model_comparison: {comparison_date: day.date, profiles: [{profile: production, sectors: day.sectors}]},
    production_summary: {production_profile: 'local-consensus-cloud', final_posts: 123},
    latest: {profile: 'local-consensus-cloud', ...snapshot(day.date, 95)},
    sector_history: {gold: [day.sectors.gold.details.trends]},
    keyword_history: {gold: {keywords: ['旧关键词']}},
  });
  assert.match(ui.cards(), /2026-09-04 暂无 Mac mini 判定结果/);
  assert.doesNotMatch(ui.cards(), /95|57/);
  assert.equal(ui.chart(), undefined);
  assert.match(ui.get('pipeline-grid').innerHTML, /暂无 Mac mini 判定进度/);
  assert.match(ui.get('keyword-panel').innerHTML, /暂无 Mac mini 关键词历史数据/);
  assert.equal(ui.get('keyword-mini-grid-gold').innerHTML, undefined);
});

test('Mac mini progress and keyword history render without secondary model controls', () => {
  const data = payload([snapshot('2026-09-01', 12)]);
  data.production_summary = {
    production_profile: production, collected_posts: 10, mini_done: 8, mini_insufficient: 2,
    mini_failed: 0, model_name: 'test-14b', prompt_version: 'v3', version_since: '2026-08-20', older_versions: true,
    latest_by_profile: {[production]: '2026-09-02 00:15:00', 'macbook-27b': '2026-09-02 00:33:00'},
    final_posts: 99,
  };
  data.keyword_history = {gold: {analysis_profile: production, keywords: ['黄金'], weekly: {黄金: [{week: '2026-08-31', index: 12}]}}};
  const ui = dashboard(data);
  const grid = ui.get('pipeline-grid').innerHTML;
  assert.match(grid, /累计采集<\/span><strong>10</);
  assert.match(grid, /判定成功<\/span><strong>8</);
  assert.match(grid, /信息不足<\/span><strong>2</);
  assert.match(grid, /判定失败<\/span><strong>0</);
  assert.doesNotMatch(grid, /99/);
  assert.match(ui.get('pipeline-flow').textContent, /test-14b.*v3.*00:15:00/);
  assert.match(ui.get('pipeline-flow').textContent, /2026-08-20.*累计进度含旧版本，情绪指数只用 R2/);
  assert.doesNotMatch(ui.get('pipeline-flow').textContent, /00:33:00/);
  assert.match(ui.get('keyword-mini-grid-gold').innerHTML, /黄金/);
  assert.equal(ui.get('keyword-mini-gold-0').chart.data.datasets[0].data[0], 12);
  assert.doesNotMatch(html, /model-switcher|model-comparison|macbook|27b|云端|复判|初判|模型对照/i);
});

function series(n) {
  return Array.from({length:n}, (_, i) =>
    snapshot(new Date(Date.UTC(2026, 8, i + 1)).toISOString().slice(0, 10), 9));
}

test('same-window percentiles include ties at half weight and exclude future, current and stale days', () => {
  const snapshots = series(65);
  snapshots.forEach((s, i) => {
    const {trend3, trend7} = s.sectors.gold.details.trends;
    // Day 64 compares days 4..63. Day 65 is later and the first three days are stale.
    trend3.index = i < 3 ? -99 : i < 18 ? -1 : i < 42 ? 0 : i === 63 ? 0 : 3.1;
    trend7.index = i === 63 ? 2 : 1.8;
  });
  const data = payload(snapshots);
  const ui = dashboard(data);
  ui.date(snapshots[63].date);
  const html = ui.cards();
  assert.equal(html.match(/历史有效 60 天/g).length, 2);
  assert.match(html, /3 日情绪.*?[\s\S]*?-3\.1 点\/日[\s\S]*?45%/); // (15 + 24 / 2) / 60
  assert.match(html, /7 日情绪.*?[\s\S]*?\+0\.2 点\/日[\s\S]*?100%/);
  const {data: {datasets}, options} = ui.chart();
  const tooltip = options.plugins.tooltip.callbacks.label;
  assert.match(tooltip({dataset:datasets[0], dataIndex:63, parsed:{y:0}}).join(), /-3\.1 点\/日.*45%/);
  ui.date(snapshots[19].date);
  assert.match(ui.cards(), /历史有效 19 天，不足 20 天/);
  assert.doesNotMatch(ui.cards(), /rank-track/);
  ui.date(snapshots[20].date);
  assert.match(ui.cards(), /历史有效 20 天/);
  assert.match(ui.cards(), /rank-track/);
});

test('speed and percentile respect missing windows, true zeros, coverage, and date gaps', () => {
  const days = series(25);
  const data = payload(days);
  data.collection_health[days[0].date] = {...complete, complete:false};
  const invalid = days[23].sectors.gold.details.trends.trend3;
  Object.assign(invalid, {index: 100, reason: '采集不足'});
  const ui = dashboard(data);
  const cards = ui.cards();
  assert.match(cards, /昨日窗口无有效值/);
  assert.match(cards, /历史有效 22 天/);
  assert.match(cards, /历史有效 23 天/);
  assert.match(cards, />0 点\/日</);
  assert.equal(cards.match(/>50%<\/b>/g).length, 2);
  assert.doesNotMatch(cards, /-100 点\/日/);
  ui.date(days[23].date);
  assert.match(ui.cards(), /采集不足/);
  assert.match(ui.cards(), /历史百分位 <b>—<\/b>/);
  const gap = dashboard(payload([...days.slice(0, 23), days[24]]));
  assert.equal(gap.cards().match(/昨日窗口无有效值/g).length, 2);
  assert.equal(gap.cards().match(/历史有效 23 天/g).length, 2);
});

test('two production windows get the correct visual focus even without a connected validation file', () => {
  const day = snapshot('2026-09-01', -4);
  day.sectors.storage = day.sectors.semiconductor = day.sectors.gold;
  const data = payload([day]);
  const ui = dashboard(data);
  assert.match(ui.cards(), /7 日情绪<span class="focus-tag">关注水平/);
  assert.match(ui.cards(), /3 日情绪<span class="focus-tag">关注速度/);
  assert.equal(ui.cards().match(/focus-tag/g).length, 2);
  assert.match(ui.get('forward-validation').innerHTML, /尚未接入/);
  data.forward_validation = {version:1, started:'2026-09-01', updated_at:'2026-09-02 08:30:00', rows:[]};
  const empty = dashboard(data).get('forward-validation').innerHTML;
  assert.match(empty, /等待首批样本/);
  assert.doesNotMatch(empty, /-16|0 点|IC \+|命中/);
});

test('latest-only independent validation respects status, maturity and IC sample gates', () => {
  const data = payload(series(2));
  data.forward_validation = {
    version:1, started:'2026-09-01', updated_at:'2026-09-03 09:00:00',
    rows:[
      {date:'2026-09-01', entry:'2026-09-02', sector:'storage', status:'locked', value:0,
        outcomes:{1:{status:'ready',ret:0}, 3:{status:'ready',ret:1.21}, 5:{status:'missing',ret:9.11}}},
      {date:'2026-09-02', sector:'semiconductor', status:'locked', value:-5.3, locked_at:'2026-09-03 06:21:00',
        outcomes:{1:{status:'pending',ret:2.01}}},
      {date:'2026-09-02', sector:'storage', status:'skipped', value:72, reason:'<b>缺平台</b>'},
    ],
    stats:{storage:{1:{n:19, ic:0.888, hit:6, calls:16}, 3:{n:20, ic:-0.125, hit:0, calls:20}}}
  };
  const ui = dashboard(data);
  const panel = ui.get('forward-validation');
  assert.equal(panel.hidden, false);
  assert.match(panel.innerHTML, /更新于 2026-09-03 09:00:00/);
  assert.match(panel.innerHTML, /-5\.3 点\/日/);
  assert.match(panel.innerHTML, /&lt;b&gt;缺平台&lt;\/b&gt;/);
  assert.match(panel.innerHTML, /跳过/);
  assert.match(panel.innerHTML, /19 个样本/);
  assert.match(panel.innerHTML, /命中 6\/16/);
  assert.match(panel.innerHTML, /IC -0\.125/);
  assert.match(panel.innerHTML, /命中 0\/20/);
  assert.match(panel.innerHTML, />0 点</);
  assert.match(panel.innerHTML, />0%<.*\+1\.21%.*缺行情/);
  assert.match(panel.innerHTML, /待结算/);
  assert.doesNotMatch(panel.innerHTML, /0\.888|9\.11%|2\.01%|72 点/);
  assert.doesNotMatch(ui.cards(), /-5\.3|LoRA/);
  ui.date('2026-09-01');
  assert.equal(panel.hidden, true);
  assert.equal(panel.innerHTML, '');
  ui.date('2026-09-02');
  assert.match(panel.innerHTML, /\+1\.21%/);
});
