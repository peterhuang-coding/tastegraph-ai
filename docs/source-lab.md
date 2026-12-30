# TAPE 取材室 · 从一条新闻回到一张照片

这个模块让编辑从发布方、媒体、馆藏和旧图出发找选题。现有 SQLite 生产库只读打开，新的观察、网页快照、关系索引和审图文件单独放在 `--work` 下。它不接发布队列。以下命令在仓库根目录运行。Python 3.12 已实测。

## 第一次先离线跑

用现有项目的 Python 环境，缺少依赖时在独立虚拟环境安装 `python3 -m pip install -r requirements-source-lab.txt`。把 `DB` 和 `IMG` 指向原项目的真实文件，不要指向本次研究的库。将工作目录放在仓库和公开静态文件目录以外。请勿同时向同一研究目录写入。

```sh
umask 077
WORK="$HOME/.local/share/tape/source-lab"
DB="/path/to/project/data/taste_graph.db"
IMG="/path/to/project/data/images"
tape_source() { python3 -m taste_graph_ai.source_lab --work "$WORK" "$@"; }
tape_source compare --database "$DB" --limit 400
tape_source gaps --database "$DB"
tape_source sync-local --database "$DB"
tape_source index
tape_source query 'JJJJound' --limit 8
tape_source stats
tape_source bridges
tape_source board --media-root "$IMG"
```

打开 `$WORK/TAPE.html`。只导入旧库时，外部信源和选题卡可能为空。`compare` 在同一个读事务里比较两组候选，记录页面、域名、缺失来源和发现时间。`gaps` 单独检查无来源的行，保留歧义，绝不按图片 CDN 猜媒体或回填。`sync-local` 使用 `image_provenance` 中的页面信息，也可加 `--newsroom /path/to/newsroom --media-root /path/to/private-hub` 读取编辑部素材。原图必须位于明确给出的根目录。观察时间、文章发布时间、作品年代和图片拍摄时间分别保留。未知日期留空。

## 扩源时只开放一小批请求

以下是相互独立的研究示例。只有 `collect` 子命令联网，须先核准本轮请求范围。研究源注册表在 `taste_graph_ai/source_lab/catalog.py`。修改它不会自动改变生产站点。不同的命令各有自己的上限，不能拆成多轮来突破一个任务的总预算。

```sh
# 在一个共享预算内发现新闻，最多跟进两条近期发布方详情
tape_source collect --source pr-news --source yanko --source nike --source fast:2026 --follow 2 --budget 16
tape_source index
tape_source leads --limit 20

# 另一个例子，从馆藏找图，从结构化实体找出处
tape_source collect --source cma:sheep --source wd:Q483915 --images 2 --budget 10

# 针对选定的发布方原文，验证图片。默认不留新闻图文件
PAGE='https://about.puma.com/en/newsroom/product-and-brand-news/2025/24-10-2025-puma-and-jjjjound-introduce-capsule-archival-court'
tape_source collect --source "$PAGE" --media-for "$PAGE" --press-images 5 --budget 10
tape_source replay
tape_source index
tape_source show "$PAGE"
tape_source leads
tape_source bridges
tape_source board --media-root "$IMG"
```

| 入口 | 能回答的问题 | 止于哪里 |
|---|---|---|
| [PR TIMES](https://prtimes.jp/sitemap-news.xml) | 谁发布了什么、哪天有活动，详情具体哪段提到人名 | 索引只算线索。稿件是发布方说法，转载同一通稿不算两次独立证实 |
| [Yanko Design](https://www.yankodesign.com/feed/) | 文章里哪些照片指向同一件产品，文中链到了哪家工作室 | 只读给定订阅的文章，文中外链仅作线索。新闻图片默认仅核文件 |
| [Nike](https://about.nike.com/en/newsroom)、[Fast Retailing](https://www.fastretailing.com/eng/group/news/2026.html)、[PUMA](https://about.puma.com/) | 哪些是品牌公告、官方图，何时发布 | 索引、正文和图片分别验收。新闻室展示不代表图片可以公开复用 |
| [Cleveland Museum of Art](https://openaccess-api.clevelandart.org/) | 纹样或形制更早出现在哪里 | 只取有图的 CC0 记录，保留作品号和原页。年代不能当作新闻时间 |
| [Wikidata](https://www.wikidata.org/wiki/Wikidata:Data_access) | 哪些品牌和公司可能有历史关系 | 按 QID 查父子公司、持有关系，保留时间限定与参考数量。无引证须另查，不能推出合作 |
| [Commons](https://commons.wikimedia.org/wiki/Commons:Reusing_content_outside_Wikimedia) | 可否找到作者、原始文件和明确许可 | 只读指定文件页，检查单一许可、作者及文件主机。刊发前另核署名与相同方式共享等具体条件 |

`collect` 接受重复的 `--source`。品牌和 Commons 只允许注册的原文路径。`--budget` 为 1 到 40，计入 robots、详情和图片。`--follow` 为 0 到 4。HTTPS、站点路径范围、公共地址检查、TLS 校验、站点爬取规则、同域至少 6 秒及全局至少 1.2 秒间隔一起生效。遇到拒绝、重定向、限速或无法验证的规则，查看 `requests` 下的结果并停在已取得的证据。没有代理绕行、登录或自动换域重试。文档至多 2 MiB，图片至多 12 MiB、3600 万像素。显式 `--refresh` 仍受缓存窗口和条件请求限制。不要删除历史绕过冷却。

- `--images N` 用于馆藏，`--commons-images N` 用于指定文件页。`--press-images N` 用于品牌或发布方，`--feed-images N` 只适用于已有成功回执、路径匹配的订阅文章。每次四类合计最多 10 张。
- 只有原文和使用情境都明确时才对一篇新闻加 `--media-for URL --review-copies`，保存在 `private-review`，供本地审阅。默认只记录验证结果。不能把图片的 URL、能下载、可审阅、可公开刊发混为同一状态。
- 旧图用 `tape_source verify-archive --database "$DB" --media-root "$IMG" --article '原文完整网址'` 逐篇复查。原文与图片引用必须同时匹配已有记录，并核本地字节及内容标识。只有关联 ID 不能当作实图。

## 下钻时看什么

1. 先看 `leads.json`。以实际发布时间筛选近 48 小时有可用时间的索引项，区分档案材料、跨领域、销售线索并分散发布方。`show URL` 回到原始出处。索引日期与首次发现时间分列。
2. `observations` 存原始来源与版本，`receipts` 把每个观察映射到请求快照。`index` 从这些证据派生 `articles / mentions / links`。同一 URL 改标题也会使旧索引失效。每批导入、验图完成后先重建，再重算报告和页面。`replay` 在本地校验原文长度、SHA-256 和重解析结果，输出变化时先看解析器差异。
3. `bridges.json` 单独统计有采集回执的外部条目与异站旧档的交集。先看双名共现，再看明确人名或系列，最后看背景与图案。展开行可找到两端页面和命中文字。相同通用品牌不能独立证明关联。高频词有展开上限，结果并非所有可能关系。编辑主动对照、近似图、公司结构线索各列一组，不计入双名共现。
4. `audit-images` 仅比较已核对的本地图片。63 位低频指纹距离不超过 12 且亮度相关性至少 0.90 的对照进入复审。相似不证明同一底片或相互影响。完全相同的字节另按 SHA-256 识别。颜色、裁剪、水印或同一布景都可能改变判断。
5. 每组给编辑一个可证伪的问题，写出能证实的事实、仍须核对的推断和图源。没有足够实图就保留线索。手工策划可选 `board --cases private.json --logo local.svg`，格式校验见 `board.py` 的 `_cases`。每张照片要用完整 SHA 和说明，必须能回指所列来源。无策划文件也可检索原始材料。图片和 HTML 仅在本地查看。

```sh
tape_source index
tape_source audit-images --media-root "$IMG" --media-root /path/to/private-hub
tape_source bridges
tape_source board --media-root "$IMG" --media-root /path/to/private-hub
```

## 接入原采集器的边界

保留原有唯一 worker 和原有默认 `fifo`。`scripts/crawl_loop_6h.py --article-images` 把详情页正文、推荐区、导航分开，在图片上限之前排除非正文图片，仍可发现相关页面。`scripts/daily_ingestion.py --selection balanced` 是有写入能力的生产选项，不属于上述离线命令。启用前需单独核准，先部署配套代码与依赖。不能并跑第二个 worker。

新策略用批准来源和页面分散候选，优先给近 48 小时发现的图片约五分之三的位置，空位由旧档补。记录选择清单、来源绑定、已预留位置和暂停站点，恢复同一批时不重新抽取。下载阶段单批 400 次网络请求上限包含 robots。遇到不确定的传输状态宁可留待核对。切回旧策略应在本批终结后，从下一批恢复默认参数，不得删除进度重试。

上线效果要分别比较实际成功图数、按原文验证的图组、来源缺失率、近两日新闻、重复和受限比例，以及有至少四张合适图片、来源清楚的可编辑题数。候选分布改善不能直接推断下载量、曝光或互动。离线回归命令为 `python3 -m pytest -q`，测试使用合成材料和模拟传输，无需生产账号。
