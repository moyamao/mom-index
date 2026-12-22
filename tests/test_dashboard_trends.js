// Run with node --test tests/test_dashboard_trends.js. No server or network needed.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../frontend/dashboard.html'), 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const production = 'local-consensus-cloud';
const complete = {
  counts: {xueqiu: 4, weibo: 6, xiaohongshu: 8}, run_count: 2, missing: [], complete: true,
};

function dashboard(payload, chartLoaded = true) {
  const elements = {};
  function element() {
    return {
      style: {}, parentElement: {}, setAttribute() {}, getContext() { return this; },
      replaceChildren(...items) { this.children = items; },
    };
  }
  const get = id => elements[id] ??= element();
  class Chart {
    constructor(canvas, config) { this.canvas = canvas; canvas.chart = config; }
    destroy() { delete this.canvas.chart; }
  }
  const page = {
    fetch: () => new Promise(() => {}),
    document: {getElementById: get, createElement: element}, Chart: chartLoaded ? Chart : undefined,
  };
  vm.runInNewContext(script, page);
  page.renderModelSwitcher(payload);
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

test('production waits for the selected report day, even when only another model has a batch', () => {
  const data = payload([snapshot('2026-09-01', 44)]);
  const newer = snapshot('2026-09-02', 88);
  data.model_comparison = {profiles: [{profile: 'macbook-27b', ...newer}]};
  data.model_daily_snapshots['macbook-27b'] = [newer];
  data.collection_health[newer.date] = complete;
  const ui = dashboard(data);
  assert.match(ui.cards(), /等待生产最终结果/);
  assert.doesNotMatch(ui.cards(), /44|88/);
  assert.match(ui.status(), /2026-09-02/);
  assert.match(ui.status(), /合计 18 帖/);
  ui.get('model-switcher').children[0].onclick();
  assert.match(ui.cards(), /\+88/);
  ui.date('2026-09-01');
  ui.get('model-switcher').children[1].onclick();
  assert.match(ui.cards(), /\+44/);
  assert.equal(ui.chart().data.labels.at(-1), '09-01');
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
  assert.match(legacy.cards(), /\+52/);
  assert.doesNotMatch(legacy.cards(), /贪婪|看涨|中性/);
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

test('legacy comparison does not take over when production has completion history', () => {
  const day = snapshot('2026-09-04', 57);
  const ui = dashboard({
    model_comparison: {comparison_date: day.date, profiles: [{profile: 'macbook-27b', sectors: day.sectors}]},
    production_summary: {latest_by_profile: {[production]: '2026-09-03 23:59:59'}},
    latest: snapshot('2026-09-02', 95),
  });
  assert.match(ui.cards(), /2026-09-04 等待生产最终结果/);
  assert.doesNotMatch(ui.cards(), /95|57/);
  ui.get('model-switcher').children[0].onclick();
  assert.match(ui.cards(), /\+57/);
  assert.match(ui.cards(), /暂不判断/);
});
