// Exercise both pages offline with mixed historical API responses.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {setImmediate: flush} = require('node:timers/promises');

async function page(name, payload) {
  const html = fs.readFileSync(path.join(__dirname, '../frontend', name + '.html'), 'utf8');
  const elements = {};
  const element = id => ({
    value: id === 'period' ? 'daily' : id.endsWith('-filter') ? 'all' : '',
    children: [],
    addEventListener(event, fn) { this['on' + event] = fn; },
    append(child) { this.children.push(child); },
    add(option) { this.append(option); this.value ||= option.value; },
    replaceChildren(...children) { this.children = children; },
  });
  const get = id => elements[id] ??= element(id);
  const requests = [];
  vm.runInNewContext(html.match(/<script>([\s\S]*?)<\/script>/)[1], {
    URL, URLSearchParams,
    window: {location: {href: 'http://localhost/', search: ''}, history: {replaceState() {}}},
    document: {getElementById: get, createElement: element, querySelectorAll: () => []},
    Option: class { constructor(text, value) { this.text = text; this.value = value; } },
    async fetch(url) { requests.push(url); return {ok: true, json: async () => payload}; },
  });
  await flush();
  return {get, requests};
}

const mini = {
  profile: 'mini-14b', analysis_engine: 'llm', sentiment_score: 0.41, sentiment_label: 'greed',
  content_type: 'opinion', intent: 'buy', reasoning: '看好<黄金>', prompt_version: 'v1',
};
const old = {...mini, profile: 'local-consensus-cloud', intent: 'sell', sentiment_score: -0.9, reasoning: '旧判定'};
const post = {title: '帖子标题', sector: 'gold', platform: 'weibo'};

test('R2 posts display native fields and filter by direction, not intent', async () => {
  const r2 = {...mini, direction_only: true, owner: 'author', emotion: 'positive', sentiment_score: 1};
  const {get} = await page('posts', {comparison_date: '2026-09-02', items: [{...post, analyses: [r2]}]});
  const content = get('posts').innerHTML;
  assert.match(content, /正面/);
  assert.match(content, /作者本人/);
  assert.doesNotMatch(content, /仓位|预期|买入|\+100/);
  get('intent-filter').value = 'negative';
  get('intent-filter').onchange();
  assert.match(get('posts').innerHTML, /当前筛选条件下没有帖子/);
});

test('R2 platform rows report directions instead of trades', async () => {
  const record = {date: '2026-09-02', post_count: 4, sentiment_mean: 25, direction_only: true,
    directions: {positive: 2, neutral: 1, negative: 1}};
  const series = [{analysis_profile: 'mini-14b', platform: 'weibo', period: 'daily', sector: 'gold', records: [record]}];
  const {get} = await page('platform_trends', {platform_sentiment_trends: {series}});
  assert.equal(get('breakdown').textContent, '正面 / 中性 / 负面');
  assert.equal(get('rows').children[0].children[5].textContent, '2 / 1 / 1');
});

test('post scores, reasons, filters and counts only use successful Mac mini decisions', async () => {
  const payload = {comparison_date: '2026-09-01', items: [
    {...post, analyses: [old, mini]},
    {...post, title: '旧帖', analyses: [old, {...mini, analysis_engine: 'rules'}]},
    {...post, title: '新闻', analyses: [{...mini, content_type: 'news', reasoning: '报道'}]},
  ]};
  const {get, requests} = await page('posts', payload);
  const posts = () => get('posts').innerHTML;
  assert.match(get('summary').innerHTML, /已判定 2 帖/);
  assert.match(posts(), /\+41/);
  assert.match(posts(), /看好&lt;黄金&gt;/);
  assert.match(posts(), /不计入情绪指数/);
  assert.doesNotMatch(posts(), /旧帖|旧判定|-90|卖出/);
  get('intent-filter').value = 'sell';
  get('intent-filter').onchange();
  assert.match(posts(), /当前筛选条件下没有帖子/);
  get('intent-filter').value = 'all';
  get('search-input').value = '旧判定';
  get('search-input').oninput();
  assert.match(posts(), /当前筛选条件下没有帖子/);
  get('search-input').value = '看好';
  get('search-input').oninput();
  assert.match(posts(), /帖子标题/);
  assert.doesNotMatch(posts(), /新闻/);
  payload.comparison_date = '2026-09-02';
  payload.items = [{...post, analyses: [old, {...mini, analysis_engine: 'llm_failed'}]}];
  get('next-day').onclick();
  await flush();
  assert.equal(requests.at(-1), '/api/post-model-comparison?date=2026-09-02');
  assert.match(posts(), /暂无 Mac mini 判定结果/);
  assert.doesNotMatch(posts(), /帖子标题|旧判定|\+41/);
});

test('platform trends discard other profiles before selecting sectors and retain zero changes', async () => {
  const daily = {analysis_profile: 'mini-14b', platform: 'weibo', period: 'daily', sector: 'gold',
    records: [{date: '2026-09-01', post_count: 2, sentiment_mean: 0, change: 0, buy_count: 1, sell_count: 1}]};
  const other = [{...daily, analysis_profile: 'macbook-27b', sector: 'storage'}, {...daily, analysis_profile: undefined}];
  const trends = {series: [...other, daily, {...daily, period: 'hourly', platform: 'xueqiu'}]};
  const {get} = await page('platform_trends', {platform_sentiment_trends: trends});
  assert.deepEqual(get('sector').children.map(option => option.value), ['gold']);
  const rows = get('rows');
  assert.equal(rows.children.length, 1);
  assert.deepEqual(rows.children[0].children.map(cell => cell.textContent), ['2026-09-01', '微博', 2, 0, 0, '1/1']);
  get('period').value = 'hourly';
  get('period').onchange();
  assert.equal(rows.children[0].children[1].textContent, '雪球');
  const empty = await page('platform_trends', {platform_sentiment_trends: {series: other}});
  assert.equal(empty.get('rows').children.length, 0);
  assert.match(empty.get('status').textContent, /暂无 Mac mini/);
});
