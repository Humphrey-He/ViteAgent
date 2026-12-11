# MedHallu

原始 `pqa_labeled` 固定于 Hub revision `515060458a945c633debc6fd5baac7764416b724`，上游 PubMedQA `pqa_labeled` 固定于 `9001f2853fb87cab8d220904e0de81ac6973b318`。数据卡声明 MIT。首批 30 条试点采用固定 seed 和按幻觉类别配额的确定性抽样，保留原始 Parquet 行号及双层来源信息。规范化数据在被 Git 忽略的 `data/processed/benchmarks/medhallu/pqa_labeled_pilot.jsonl`。

`pqa_artificial` 另存为 5 条扩展，固定使用独立 seed、命名空间和文件路径，不与 labeled 试点混用。两批数据均完成敏感信息模式扫描及三条人工 spot check，保留 MIT 归属、上游修订和处理说明。`pqa_artificial` 明确标注为合成基准样本。许可文本和归属说明见 [`../../licenses/README.md`](../../licenses/README.md)。
