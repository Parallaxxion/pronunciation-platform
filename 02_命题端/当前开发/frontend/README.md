# 前端

新增人工标注工作台：启动命题后端后访问 `http://127.0.0.1:8001/annotation/`，也可从题目管理页进入。支持八类偏误、机器预标复核、金标保存与 JSON 导出。管理端接入、真实录音任务同步及测试方法见 `docs/标注子系统接入与验收.md`。

## 页面

| 文件 | 用途 |
|---|---|
| `index.html` + `app.js` | 命题演示页：命题流水线、等级切换、题目列表、校验/统计/发布/抽题；学生/教师/管理区为演示数据 |
| `manage.html` + `manage.js` + `manage.css` | **真实题目管理工作台**：增删改查、软删除恢复、历史、快照、统计、导出 |

## 启动

先启动后端（项目根目录）：

```powershell
.\run.ps1
# 或
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8001
```

再启动静态页面：

```powershell
python -m http.server 8080 --directory frontend
```

- 命题主页：<http://127.0.0.1:8080/>
- 题目管理工作台：<http://127.0.0.1:8080/manage.html>
- 后端接口：<http://127.0.0.1:8001/docs>

管理页写操作需要把 `PROPOSITION_SERVICE_TOKEN` 填到页面顶部“服务令牌”，令牌只保存在当前标签页的 `sessionStorage`，不会写入仓库。读操作公开。

导入题库后默认状态是 `ready`，不能抽题；在管理页点“发布当前等级”，或调用 `POST /api/pipeline/publish` 后才进入 `published` 可抽状态。

## 说明

- `index.html` 的“题目管理（增删改查）”仍是演示数据；真实数据请用 `manage.html`。
- 管理页所有写操作成功后重新从 `/api/questions` 读取，刷新页面不会丢失；409 会提示版本冲突并重新加载。
- 页面不会把失败显示为成功：401/403/409/422 和网络错误都会显示具体原因。
