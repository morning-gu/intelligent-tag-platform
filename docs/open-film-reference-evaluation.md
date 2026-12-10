# 相似影片参考的开放评测

实验使用 MovieTagsV2_new 的 131 部影片。固定留出《暮光之城》和《盗梦空间》，从其余影片中按种子 42 抽 14 部。剩余 115 部作为参考库。留出片的 GT 不参与提示词。

先在仓库根目录运行梗概相似度测量。模型目录指向本地 BGE-M3。命令计算 16 × 115 个余弦分数，结果按留出片保存。相似度文件也记录完整的影片划分。

```powershell
& .venv/Scripts/python.exe scripts/eval_open_film_references.py probe --dataset-root "<MovieTagsV2_new>" --embedding-model "<bge-m3>" --output data/open-film-references/similarity.json
```

确定阈值后才启动生成。用实际阈值替换 `<相似度阈值>`。`--run-config` 可直接读取基线使用的开放评测启动请求 JSON（与 `POST /api/v1/eval/open/runs` 同格式）。实验固定使用相似度文件中的数据集和留出影片、该数据集的 QR1 词典；其余设置沿用请求中的目录 ID、置信度、模态、合批参数、热梗搜索开关与供应商、并发数。省略配置时使用普通开放评测的默认值，其中空目录范围表示全库。显式传入 `--concurrency` 可覆盖并发数。

基线需要限定目录时，在开放评测页先填写同一份 QR1 工作簿路径，再选择目录。工作簿中 ID 留空的目录在每次加载时会得到相同的 ID。旧请求如果保存了随机目录 ID，需要在该工作簿中重新选择并更新请求；评测启动时会列出失效的 ID。

```powershell
& .venv/Scripts/python.exe scripts/eval_open_film_references.py run --similarities data/open-film-references/similarity.json --min-similarity <相似度阈值> --top-k 5 --run-config "<基线启动请求.json>"
```

相似度严格大于阈值且排在前 K 的影片进入参考。脚本从 `gt/qr1-scores.csv` 取严格大于 0.8 的标签，以原标签 ID 去重后按 `movietags-qr1.xlsx` 的目录归组。二阶段每次请求只获得本次生成目录的参考标签。若只想给部分目录提供参考，可重复传 `--directory <目录名称>`；生成和库内对齐的范围始终由基线的 `policy.dir_ids` 决定。评测沿用原开放生成、Judge 和开放复评。每次请求实际看到的参考标签记录在影片审计的 `runs[].requests[].reference_tags` 中。运行目录里的 `film_references.json` 保存近邻与筛选参数。
