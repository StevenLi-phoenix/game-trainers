# 开发文档

踩过的坑和验证方法见 [notes.md](notes.md)。

## 开发

`uv run pytest`。样本存档目录用环境变量 `F1M24_SAMPLES` 指定，没有样本时相关测试会跳过。格式说明见 [docs/save-format.md](save-format.md)，踩过的坑见 [docs/notes.md](notes.md)。

存档外壳布局、士气各表的联动关系和“用触发器持续生效”的思路参考了 [IUrreta/DatabaseEditor](https://github.com/IUrreta/DatabaseEditor)（GPL-3.0，commit `dd3a0c7`），代码为独立实现。
