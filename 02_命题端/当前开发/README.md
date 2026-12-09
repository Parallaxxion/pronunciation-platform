# 中文发音智能诊断与评价系统——命题子系统

2026-11-30 总仓库集成：已同步 `02命题端@14ece3e` 的 0.4.0 服务和 7,701 题，完成 LF/CRLF 发布兼容、覆盖写回校验、批量发布快照与保留录音计数的升级回归。启动、接口和验收证据见 [三端集成核验_20261130.md](docs/三端集成核验_20261130.md)。历史日报和下方早期测试数字保留为原组交付记录，以该核验记录区分本次复测范围。

## 一、项目简介

命题子系统负责为中文发音智能诊断与评价系统建设分级跟读题库，并向学生子系统提供题目抽取服务。

## 二、主要职责

本子系统负责：

- 分级跟读题库建设
- 题目出题
- 题目校验
- 题库统计
- 根据缺口补题
- 合格题目入库
- 按等级抽题
- 按历史覆盖程度推荐抽题

本子系统不负责：

- 学生注册
- 学生录音
- 语音识别
- 发音评分
- 偏误诊断
- 管理端录音导出

## 三、命题流水线

```text
出题
→ 校验
→ 统计
→ 补题
→ 再次校验和统计
→ 达标
→ 入库
→ 抽题
```

只有通过校验且统计达标的题目，才可以正式入库并提供给学生端使用。

## 四、当前进度（2026-11-26）

- 已完成一级至七级题库整理、校验、统计与发布门禁；七至九级合并到第七级。
- 已完成 SQLite 数据库与 FastAPI 查询/校验/统计/发布/抽题接口。
- 已完成按等级抽题与按覆盖程度抽题（权重 `w = max(0, C - rec_count)`）。
- **新增题目管理**：新增/编辑/软删除/恢复/历史版本/不可变快照/批量导入。
- **新增覆盖写回**：管理端覆盖快照在事务内更新 `rec_count`，同版本重放、旧版本与同版本异内容均拒绝。
- **新增统计与导出**：`/api/statistics`、`/api/export/questions`、`scripts/export_bank.py`、`scripts/verify_export.py`。
- **新增服务令牌、审计与幂等**：`PROPOSITION_SERVICE_TOKEN`/`PROPOSITION_READER_TOKEN`、操作记录与撤销、`Idempotency-Key`、`expected_version` 409。
- **新增真实管理工作台**：`frontend/manage.html`（增删改查、恢复、历史、快照、统计、导出）。
- 测试：原接口 46/46、九级契约 34/34、管理接口 54/54 通过。

快速启动（项目根目录）：

```powershell
python -m pip install -r requirements.txt
python scripts/bootstrap_db.py   # 首次：建库并导入 1—7 级
.\run.ps1
# 另开终端
python -m http.server 8080 --directory frontend
```

页面无题时先运行 `python scripts/check_env.py`，它会检查数据库、后端和接口；`backend/bank.db` 是本地生成文件，不在 Git 仓库中。

- 命题主页：<http://127.0.0.1:8080/>
- 题目管理工作台：<http://127.0.0.1:8080/manage.html>
- 完整接口与权限说明：[docs/接口补足_20261126.md](docs/接口补足_20261126.md)
- 题库人工核验后的更新流程：[docs/题库更新流程_20261126.md](docs/题库更新流程_20261126.md)

本子系统不负责学生注册、录音、语音识别、发音评分、偏误诊断和管理端录音导出；这些由学生端与管理端提供。

联调端口按三组总仓库约定：学生端 `8000`、命题端 `8001`、管理端 `8765`。
题目接口同时保留旧字段 `id/text`，并提供统一字段 `question_id/question_version/content_revision/display_text`；`tokens` 中提供规范化 `py`、展示用 `display_py` 和 `display_start`。

## 五、目录结构

```text
data/       等级配置、字表和语法点配置
banks/      各等级题库文件
scripts/    出题、校验、统计和流水线脚本
reports/    校验报告、统计报告和补题计划
docs/       项目说明、分工和联调文档
backend/    后端和数据库代码
frontend/   命题人员端网页代码
```

## 六、一级题库

当前已有一级题库，主要文件包括：

```text
banks/level1/final.json
data/levels/level1.json
reports/level1/
```

一级题库需要满足：

- 题目字段完整
- 文本和逐字拼音对应
- 无重复编号
- 无重复文本
- 字表范围符合要求
- 语法点标注与句子一致
- 校验不合格数量为零
- 统计指标达到要求

## 七、题目字段

题目数据主要包含：

```text
id                 题目唯一编号
level              题目等级
text               题目文本
tokens             汉字和逐字拼音
grammar            语法点编号
status             题目状态
rec_count          有效录音数量
last_selected_at   最近抽取时间
```

示例：

```json
{
  "id": "L1-001",
  "level": 1,
  "text": "我姓王，你姓什么？",
  "tokens": [
    {"c": "我", "py": "wǒ"},
    {"c": "姓", "py": "xìng"}
  ],
  "grammar": ["G1-04"],
  "status": "published",
  "rec_count": 0,
  "last_selected_at": null
}
```

## 八、运行一级题库流水线

在项目根目录执行：

```powershell
python scripts/pipeline.py --level 1 --bank banks/level1/final.json --tag check
```

也可以分别执行：

```powershell
python scripts/validate.py --level 1 --bank banks/level1/final.json --tag check
python scripts/stats.py --level 1 --bank banks/level1/final.json --tag check
```

## 九、三人分工

- 谷财佾：数据、题库、校验、统计和人工抽检
- 李勃霖：后端、数据库和题目抽取接口
- 何思颖：前端、联调、文档和进度统筹

## 十、协作流程

每天开始工作前：

```text
Fetch origin
→ Pull origin
```

完成修改后：

```text
Commit
→ Push origin
```

提交信息应说明本次完成的具体内容。


## 12月8日接入更新

标注工作台已并入当前代码，一级台账使用补充包更正版。总仓库接入及低覆盖分工见[接入说明](../../05_相关材料/命题组接入_20261208/README.md)。
