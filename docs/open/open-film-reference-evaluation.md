# 开放生成与评测中的相似影片参考

在开放任务或开放评测中开启「相似影片参考」（`film_references_enabled`，默认关闭），系统会在全片生成前检索一次相似影片。该开关与网络热梗搜索独立。页面发起的任务直接在线检索，无需预先运行实验脚本。

## 参考片从哪里来

- **生产任务**从 `asset_tag` 读取已挂载的全片标签（`target_type=content`），通过 `tag_define` 取得所属目录和当前标准名，排除停用标签和模板占位词。仅保留当前数据集中可读取梗概且有通用全片标签的影片。独立热梗表 `asset_meme_tag` 不参与检索。
- **开放评测**从参考数据集的 `data/` 读取影片，从 `gt/*.csv` 读取标签相关性。同一影片、同一标签 ID 跨文件取最高分，默认只取严格大于 0.8 且能按 ID 匹配当前工作簿全片目录的标签。参考池路径 `film_references_dataset_root` 留空时使用评测数据集。两个路径指向同一目录时，整批待评影片都从参考池排除。

例如，同一数据集有 131 部影片，选 16 部评测，最多有 115 部可作参考。选中全部影片时，参考池为空。需要给全部影片提供参考时，可另选独立的参考数据集。

## 向量的生成与复用

任务开始时，系统先[构建参考池](../../src/tagplatform/services/generation/open/film_references.py)。已有梗概向量可直接复用，缺失、解码失败或与嵌入器已知维度不符时补算。如果嵌入器尚未确定维度且缓存全部命中，会先编码一条参考片梗概确认维度。随后将向量归一化并组成矩阵。任务中的多部影片共享这份矩阵。

- [生产任务](../../src/tagplatform/tasks/runner.py)按 `asset_id` 读取 `asset_summary_embedding`，将本次补算的向量写回。新片作为查询时只在内存中编码。它有了正式全片标签、在后续任务中成为参考片后，才会按需保存梗概向量。
- [开放评测](../../src/tagplatform/services/eval/film_references.py)按数据集绝对路径和嵌入器名称区分进程内缓存，池内按 `asset_id` 复用向量。重启进程后重新构建。评测不写业务库或数据集目录。

如果原地修改同一影片 ID 的梗概，已有向量不会随文本自动刷新。生产环境切换嵌入模型时，`python -m tagplatform.reembed` 会重建目录和标签向量，并清空库内梗概向量。下次启用参考时按需回填。

## 单片检索与二阶段提示

1. 影片至少有两个场景且有生成目标目录时，进入二阶段前排除当前影片和在目标目录下没有参考标签的影片。新片梗概为空或没有可用参考片时，二阶段照常生成。
2. 对新片梗概编码一次。新片和参考片均使用 `passage`，归一化后以矩阵点积计算余弦相似度。按相似度降序排列，同分按影片 ID 升序排列。默认取相似度严格大于 0.5 的前 5 部。
3. [构造每批提示词](../../src/tagplatform/services/generation/open/render.py)时，只展示在本批目录有标签的参考片，提供片名、梗概、目录路径和标签名。参考片 ID 和相似度只供审计。不同目录批次共享同一份检索结果，过滤后不再补足影片数。

单片审计 `audit/<asset_id>.json` 的 `stage2.film_references` 保存整部影片的参考信息。核对某个请求时，可用 `directory_paths` 将目录 ID 映射为路径，再按 `stage2.requests[].directories` 筛选该批目录。`timing.stages_ms.film_references` 仅记录单片在线检索耗时，不含参考池准备时间。

## 固定留出片的对照实验

以下脚本适合固定影片划分、重复比较不同阈值。它预先计算近邻，再把参考内容传给开放评测。

实验使用 MovieTagsV2_new 的 131 部影片。固定留出《暮光之城》和《盗梦空间》，从其余影片中按种子 42 抽 14 部。剩余 115 部作为参考库。留出片的 GT 不参与提示词。

先在仓库根目录运行梗概相似度测量。模型目录指向本地 BGE-M3。命令计算 16 × 115 个余弦分数，结果按留出片保存。相似度文件也记录完整的影片划分。

```powershell
& .venv/Scripts/python.exe scripts/eval_open_film_references.py probe --dataset-root "<MovieTagsV2_new>" --embedding-model "<bge-m3>" --output data/open-film-references/similarity.json
```

确定阈值后才启动生成。用实际阈值替换 `<相似度阈值>`。`--run-config` 可直接读取基线使用的开放评测启动请求 JSON（与 `POST /api/v1/eval/open/runs` 同格式）。实验固定使用相似度文件中的数据集和留出影片，以及该数据集的 QR1 词典。目录 ID、模态、合批参数、热梗搜索开关与供应商、并发数沿用请求设置。省略配置时使用普通开放评测的默认值，其中空目录范围表示全库。显式传入 `--concurrency` 可覆盖并发数。

基线需要限定目录时，在开放评测页先填写同一份 QR1 工作簿路径，再选择目录。工作簿中 ID 留空的目录在每次加载时会得到相同的 ID。旧请求如果保存了随机目录 ID，需要在该工作簿中重新选择并更新请求；评测启动时会列出失效的 ID。

```powershell
& .venv/Scripts/python.exe scripts/eval_open_film_references.py run --similarities data/open-film-references/similarity.json --min-similarity <相似度阈值> --top-k 5 --run-config "<基线启动请求.json>"
```

脚本先按相似度阈值和前 K 名选片，再从 `gt/qr1-scores.csv` 取相关性严格大于 0.8 的标签，按 `movietags-qr1.xlsx` 的通用全片目录归组，在目录内按名称去重。`policy.dir_ids` 限制生成和库内对齐范围。运行目录中的 `film_references.json` 由实验脚本写入，包含近邻、筛选参数和参考内容。
