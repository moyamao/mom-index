# 板块情绪与独立前瞻验证

## 看板怎么读

Mac mini 的 `/dashboard.html` 实时查询 MySQL，`/forward.html` 展示最近导出的快照。两页共用同一套板块计算。对比时看同一个北京时间报告日，并留意快照生成时间。最新报告日若缺源，可跳到最近有数据的日期，或两个关注指标都有值的日期。

- 只使用 Mac mini 生产模型成功的 R2 判定，按板块、平台和帖子编号保留最新一条。单日、3 日、7 日均为 100 ×（正面数 − 负面数）÷ 窗口内有效帖数。中性计入分母，跳过项和资讯不计。旧版本不能补齐 R2 窗口。滚动窗口每天都须采集齐三平台并有该板块有效观点，合计至少 30 条，来自至少两个平台。变化速度为同一窗口相对昨天的变化，昨天缺失则留空。
- 历史百分位只比较此前 60 个自然日的同板块、同窗口有效值。低于当前分数的天数加上同分天数的一半，再除以有效天数。有效天数不足 20 时不显示。高百分位表示相对近期偏高，情绪分本身仍可能是负的。
- 在最新报告日展开「LoRA 二版 · 独立前瞻验证」查看独立记录。两页只读 Mac mini 上已发布的验证摘要。晚到的补抓数据可以更新板块卡片，不能改写当时锁定的信号或跳过记录。历史日期隐藏验证区。

## 更新已迁移的 Mac mini

在 MacBook 运行以下命令，按 SSH 提示输入密码。

```bash
cd ~/python/mom-index && /usr/bin/python3 -Bu scripts/update_r2_dashboards.py
```

脚本会备份相关文件，只更新看板代码，读取已有摘要重新导出快照并重启 Web。它会对比两页近 30 日的板块读数，校验独立账本和摘要文件保持不变。若采集或验证任务占用锁，等任务结束后再运行。以后若仅需重新导出快照，可在 Mac mini 项目目录运行 `./.venv/bin/python -Bu scripts/install_collection_recovery.py --refresh-preview`。不需要启动模型。

## 固定的验证规则

| 板块 | 唯一验证指标 | 等权对照组合 |
| --- | --- | --- |
| 存储 | 截至当天的 7 个自然日情绪水平 | MU、SNDK、WDC |
| 半导体 | 截至当天的 3 个自然日情绪减去截至昨天的 3 日情绪 | NVDA、AMD、AVGO、INTC |

1. 首次运行当天为首个可验证的报告日。最多使用前 6 日预热窗口，历史回测收益不入账。每个报告日只接收次日北京时间 06:00 前已发布、采集、写入并完成生产分析的帖子。按板块、平台和帖子编号去重，用相同输入的历史二版分类缓存，新增输入才调用本地模型。请求异常最多重试两次，保留失败原因。
2. 沿用回测时的配对条件。雪球、微博和小红书每天均有真实帖子入库。窗口每天两个模型均有该板块有效观点，各自累计至少 30 条观点且覆盖至少两个公共平台。二版情绪为 100 × (正面数 − 负面数) ÷ 有效观点数，含中性、排除跳过项，保留一位小数。缺源或样本不足时记录原因，不补零。
3. 在次日美股开盘前将信号写入本机账本，再读取行情。次日休市、来不及锁定或数据不合格时直接跳过，当天记录不再改写。假日和提前收市依据 [NYSE 2026 至 2028 年日历](https://ir.theice.com/press/news-details/2025/NYSE-Group-Announces-2026-2027-and-2028-Holiday-and-Early-Closings-Calendar/) 和 [NYSE 2027 至 2029 年日历](https://ir.theice.com/press/news-details/2026/NYSE-Group-Announces-2027-2028-and-2029-Holiday-and-Early-Closings-Calendar/default.aspx)。使用 2030 年数据前须扩展日历。
4. 按次日开盘买入价至第 1、3、5 个交易日收盘价计算各股区间涨跌幅，再取等权平均。首日计入天数。收盘后等 MySQL 的 `stocks_daily` 全部成分行情到齐才结算，不换股、不替换日期。重跑只处理未结算部分。
5. 每个板块和期限分别计数。信号、收益均非零时比较方向，方向相同算命中。样本数满 20 后显示 Spearman 秩相关系数，恒定序列无法计算。相邻的多日收益可能重叠，样本数不能当作独立试验次数。

## 独立验证任务

每日按系统本地时间 07:10、13:15、19:40 检查，登录加载时也检查一次。保持用户登录，在开盘前至少有一次机器唤醒并可读 Mac mini 的 MySQL。重复检查不会重复计入信号。模型仅在有新输入时于本机 127.0.0.1 的 19372 端口临时启动，结束自动关闭。

迁移后在 Mac mini 查看任务状态和日志。

```bash
launchctl print "gui/$(id -u)/com.mhy.mom_index_forward_r2"
tail -n 30 ~/python/mom-index/private/forward-mini/logs/forward_r2.log
```

- 迁移后的任务目录为 `~/python/mom-index/private/forward-mini`。请保留该目录下的底模、适配器、独立推理程序和 `private/forward-r2/ledger.sqlite`。看板读取其中的 `outputs/sentiment-forward/summary.json`。已注册时无需重复安装。
- 如需停用，以下命令会卸载当前用户的验证任务并移出登录启动目录，保留模型和实验数据。

```bash
launchctl bootout "gui/$(id -u)/com.mhy.mom_index_forward_r2"
mv -i "$HOME/Library/LaunchAgents/com.mhy.mom_index_forward_r2.plist" "$HOME/com.mhy.mom_index_forward_r2.plist.disabled"
```
