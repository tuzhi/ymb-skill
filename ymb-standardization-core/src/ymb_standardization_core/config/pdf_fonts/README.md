# PDF 字体补偿索引

来源范围为 testdata1（磁盘 `testdata`）的字体枚举，矩阵版本 `20260910143201`。
当前仅发布林尊国招行 PDF 已验证可用的 **SimSun 5.23** 参考索引，兼容名称 `SimSun` / `NSimSun`。`manifest.json` 只登记这 1 份参考；完整字体枚举与原始资源留在开发验证目录。

压缩索引保存参考字体的 Unicode cmap、GID 和轮廓签名，约 2.43 MiB，不包含源字体文件或客户 PDF 正文。索引记录字体版本、来源、字体 SHA-256 和索引 SHA-256。运行时仅从随包索引读取，不下载或搜索系统字体。正常 ToUnicode 读取仍支持其他字体。

正常 ToUnicode 解码不加载参考索引。实际字符解码失败时，Reader 先尝试当前 PDF 内嵌字体 cmap，再检查同名字体的参考索引。每份参考必须独立通过当前字体全部已有 ToUnicode 映射验证，才允许补缺；已有映射保持原值。同字兼容码位以 NFKC 合并，无法唯一确定的字符保持未解析并记录候选。

GID 模式须整体核验编号与字形；编号不一致时使用轮廓模式。轮廓精确匹配优先，微差签名要求拓扑一致且各点坐标差小于 1/1024 em。不支持的字体、无已有映射证据或参考冲突不会强行补偿。

当前支持 Type0 / Identity-H、Identity-V / CIDFontType2 / 内嵌 TrueType glyf 字体。仅修复显式 ToUnicode 的缺项，不修复已经映射但内容错误的字符。成功和失败证据通过 `pdf_unicode_recovery` 进入文件结果；不修改原 PDF。

从已校验的字体目录重建（仓库根目录执行）：

```sh
venv/bin/python bank-statement-standardization/tools/qa/build_pdf_font_indexes.py \
  --catalog artifacts/testdata-font-library-20260917/font_catalog.json \
  --reference-id 120a51d2b14eb588:0 \
  --output ymb-standardization-core/src/ymb_standardization_core/config/pdf_fonts
```

构建必须明确选择参考 ID，并清理旧清单中未选的索引，防止重新引入其他字体。构建需要原始字体资源目录；运行已打包的 Reader 只需本目录和 `fonttools>=4.55,<5`。
