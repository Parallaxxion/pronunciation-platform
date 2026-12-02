# 恢复已有三端演示服务（POSIX/Linux）

`preview_supervisor.py` 用于已有独立演示目录的断线恢复：启动学生、命题、管理和同步四个进程，脱离终端运行；一个进程退出时只重启该进程。它不执行初始化、题库导入、重新发布或种子数据命令，也不生成新令牌。

**2026-12-02补充：已在实验室独立验收库使用通用守护版完成启动、SIGKILL学生子进程自动恢复与导出校验**，见[服务器记录](../../../../05_相关材料/验收交接/服务器验收与恢复.md)。

历史2026-11-30状态：当时通用版仅完成本机 POSIX 生命周期测试，实验室使用固定路径私有版。此限制已由12月2日的通用版实机记录更新；两次部署的数据集不同，不能混用证据。Windows 继续使用已有前台启动方式，不调用本脚本。

## 使用前提

- Python 3.10 以上，四个服务需要的依赖已在指定虚拟环境安装。`--python` 保留虚拟环境的可执行文件路径，不把软链接改成系统解释器。
- `--release` 是匹配版本的仓库目录；管理源码位于其中的 `03_管理端/当前开发/backend` 和 `web`。
- `--preview-root` 必须是已有独立演示数据目录，包含 `DEMO_ONLY`、学生副本 `student/backend/app/main.py`、命题副本 `proposition/backend/main.py`、`student-audio` 和以下四个现有 SQLite 文件：`student-data/student.db`、`management/management.sqlite3`、`question-bank.db`、`coverage-proposition-v2.sqlite3`。脚本只读检查文件头和位置，不代替备份完整性验证。
- 原有四个令牌文件必须存在且与各服务配置一致：`access-token.txt`、`student-sync-token.txt`、`proposition-token.txt`、`student-stats-token.txt`。只接受当前用户所有、权限不超过 `600` 的普通文件，不接受令牌软链接。
- 数据、环境文件与私有日志目录均放源码目录之外；环境文件权限 `600`，私有目录权限 `700`。不要把它们提交公开仓库。运行日志可能包含业务输出，也应按私有资料保管。
- 先确认旧启动器和四个业务进程均已按计划停止。脚本不会接管或杀死不属于自己的旧进程；端口占用会拒绝启动。它也不提供数据库迁移、容器重建、长期持久存储、HTTPS、SMTP 或健康探测。

## 私有环境文件

`--environment-file` 是 UTF-8 JSON，支持备份流程保存的四个环境对象数组，或以 `student`、`proposition`、`management`、`sync` 为键的对象。每个环境变量值都是字符串；文件是配置数据，不使用 shell `source`，也不提供自定义执行命令。

| 角色 | 必须对应已有目录和身份的字段 |
|---|---|
| student | `STUDENT_DATA_DIR`、`STUDENT_AUDIO_DIR`、`STUDENT_SERVICE_TOKEN`、`STUDENT_STATS_TOKEN` |
| proposition | `BANK_DB`、`PROPOSITION_SERVICE_TOKEN` |
| management | `ADMIN_DATA_DIR`、`ADMIN_TOKEN`、`PROPOSITION_SERVICE_TOKEN`、`STUDENT_STATS_TOKEN` |
| sync | `ADMIN_DATA_DIR`、`ADMIN_TOKEN`、`STUDENT_SERVICE_TOKEN`、`PROPOSITION_SERVICE_TOKEN` |

数据字段须指向上述 preview-root 下对应位置；学生进程不得携带管理令牌，管理 HTTP 进程不得携带录音同步令牌。数组形式按这些字段识别角色，出现缺失或歧义即拒绝。算法模型缓存、离线开关、学生数据用途等其他原有环境设置需要保留。启动器不继承当前终端的任意环境变量，避免过期身份或代理配置混入。

三个服务始终绑定 `127.0.0.1`，必须使用互不重复的非特权端口。指定端口后，内部服务地址和预览页面来源会统一设置为对应回环地址；这是演示用途，不沿用正式公网来源。`PORTAL_DEMO=1` 固定启用。

## 先检查，再恢复

以下均为占位目录，请换成自己已经部署的目录；不要照此创建空库或新令牌来通过检查。

```bash
python3 preview_supervisor.py \
  --preview-root /srv/shengcai/preview \
  --release /srv/shengcai/release \
  --python /srv/shengcai/venv/bin/python \
  --private-dir /srv/shengcai/private \
  --environment-file /srv/shengcai/private/service-environments.json \
  --admin-port 18766 --student-port 18767 --proposition-port 18768 \
  --check
```

`--check` 不启动进程、不写数据库、不创建日志目录或锁文件。它验证配置、现有数据和身份；不检查端口是否空闲、不证明服务 HTTP 健康，也不证明算法效果。

确认检查通过后，用相同命令去掉 `--check`。默认双次 fork 后脱离终端，标准输入关闭；返回 `detached_supervisor_started` 及 PID 表示守护进程已进入启动流程，仍需检查三个服务健康与同步状态。已有 systemd 等进程管理器时可以加 `--foreground`，不要同时使用两套守护。

私有目录会保存：

- `preview-supervisor.pid`：本次守护 PID；正常停止后移除。
- `preview-supervisor-status.json`：四个进程 PID、运行标志、重启计数和最近退出码。这里的 `running` 仅表示进程存在，不是 HTTP 或业务验收。
- `preview-supervisor.log`：退出码和重试事件，不打印环境原值、令牌或命令行。
- `preview-student.log`、`preview-proposition.log`、`preview-management.log`、`preview-sync.log`：各服务自己的输出。维护者应安排私有日志轮转和空间监控。

独占锁放在数据根目录 `.preview-supervisor.lock`，即使更换日志目录也不能重复启动。**不要删除正在运行的锁文件**；进程结束时操作系统会释放锁，保留文件是正常状态。

服务退出或启动失败会按 2、4、8……最多 60 秒退避重试；运行超过 5 分钟后连续失败计数重置。其他服务继续运行。脚本不会自动重启“进程仍在但业务卡住”的服务，也不会因算法慢而伪造结果。

停止时先读取 PID 文件，并用 `ps -p <PID> -o pid=,args=` 确认确属本项目守护，再执行 `kill -TERM <PID>`。守护会停止自己的四个进程组，最多等待 10 秒后清理残留，保留停止状态和退出码。不要凭过期 PID 直接杀进程，也不要使用范围过大的 `pkill`。

恢复后至少核对管理 `/api/health`、学生 `/api/health`、命题 `/api/levels`、学院蓝页面、受保护音频回放及 `integration-status.json`。检查既有题目版本、录音数和覆盖计数保持一致；不必重传或删除真实录音来测试恢复。

## 本机验证范围

`python -m pytest tests/test_preview_supervisor.py -q`（在 backend 目录）共 9 项通过：只读预检不改数据、虚拟环境软链接保留、`python -O` 下仍拒绝缺 marker/缺库/错误令牌/不安全权限/重复端口/错误同步目录，兼容四环境备份格式，以及真实小进程的脱离终端、独占锁、单服务重启不影响其他 PID、SIGTERM 停止与锁释放。生命周期测试只使用临时 SQLite 和无业务小进程，不生成算法结果。

12月2日的 Linux 实机验证使用当前通用工具，结果见本文开头的服务器记录。更换环境或依赖后应重新核验；本机生命周期测试不替代业务验收。
