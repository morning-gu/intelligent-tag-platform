# 相似影片参考的开放评测

实验使用 MovieTagsV2_new 的 131 部影片。固定留出《暮光之城》和《盗梦空间》，从其余影片中按种子 42 抽 14 部。剩余 115 部作为参考库。留出片的 GT 不参与提示词。

先在仓库根目录运行梗概相似度测量。模型目录指向本地 BGE-M3。命令计算 16 × 115 个余弦分数，结果按留出片保存。相似度文件也记录完整的影片划分。

```powershell
& .venv/Scripts/python.exe scripts/eval_open_film_references.py probe --dataset-root "<MovieTagsV2_new>" --embedding-model "<bge-m3>" --output data/open-film-references/similarity.json
```

确定阈值后才启动生成。用实际阈值替换 `<相似度阈值>`。可重复传 `--directory` 选择二阶段目录，缺省时选 QR1 全部可用于二阶段的目录。

```powershell
& .venv/Scripts/python.exe scripts/eval_open_film_references.py run --similarities data/open-film-references/similarity.json --min-similarity <相似度阈值> --top-k 5
```

相似度严格大于阈值且排在前 K 的影片进入参考。脚本从 `gt/qr1-scores.csv` 取严格大于 0.8 的标签，以原标签 ID 去重后按 `movietags-qr1.xlsx` 的目录归组。二阶段每次请求只获得当前目录的标签。评测沿用原开放生成、Judge 和开放复评。每次请求实际看到的参考标签记录在影片审计的 `runs[].requests[].reference_tags` 中。运行目录里的 `film_references.json` 保存近邻与筛选参数。
