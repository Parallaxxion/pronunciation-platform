# 隔离负载与真实模型测试

2026-12-02已执行；[结果、环境和限制](../../../../05_相关材料/验收交接/测试证据与限制.md)是当前结论。工具只接受本机独立演示服务，不对已有真实用户库或实验室服务直接加压。安装同目录requirements.txt。

## HTTP流程

从仓库根目录执行，目录名和端口必须与启动器完全匹配。首次先用`--tiers 1 --rounds 1`验证，然后另建新目录做完整档位。不要删除LOADTEST_STARTED标记复用已测数据。

```bash
python -m pip install -r '03_管理端/当前开发/web/requirements-demo.txt'
python -m pip install -r '03_管理端/当前开发/backend/loadtest/requirements.txt'
python '03_管理端/当前开发/web/run_demo.py' --port 8991 --data-dir "$PWD/local-data/私有运行证据/web-load-new" --without-fixtures
```

另一个终端激活同一环境后：

```bash
python '03_管理端/当前开发/backend/loadtest/web_capacity.py' --base http://127.0.0.1:8991 --root "$PWD/local-data/私有运行证据/web-load-new" --output "$PWD/local-data/私有运行证据/web-load-new/capacity.json" --tiers 1,5,10,20,40,80 --rounds 2
python '03_管理端/当前开发/backend/loadtest/read_capacity.py' --base http://127.0.0.1:8991 --root "$PWD/local-data/私有运行证据/web-load-new" --output "$PWD/local-data/私有运行证据/web-load-new/read-capacity.json"
```

Windows将`$PWD/...`换成对应绝对路径，或PowerShell的`$($PWD.Path)/...`。测试依赖psutil读取自己的启动器进程。HTTP阶段禁止启用邮件或识别；注册是准备过程，逐个合成账号本地验证，不测SMTP吞吐。采样登录、未完成题、选题、2秒静音上传、重复回执和本人历史；最终比较管理计数与命题覆盖并校验跨账号音频不可读。

保护：仅127.0.0.1、端口≥8950、名为私有运行证据目录内以web-load-开头的新空目录、存在DEMO_ONLY、正确启动器端口、无真实邮件/识别。分档上限80、每档最多3轮；暂定登录/题库/选题p95≤2秒，上传≤5秒，意外错误率0；首个超预算/异常/超时/资源条件即停止。资源门限可用内存2GiB、进程树RSS5GiB；Web边界检查不即时取消已进入服务的请求。

## 真实诊断队列

先停止HTTP压测，按[操作指南](../../../../05_相关材料/验收交接/复现与操作.md)安装真实模型依赖，并提前下载small权重。当前合成音频生成使用macOS的say；Windows可复现网页和HTTP部分，但不能直接照搬这一合成音频命令。

```bash
python '03_管理端/当前开发/backend/loadtest/asr_capacity.py' --root "$PWD/local-data/私有运行证据/asr-load-new" --tiers 1,2,4,8,16
```

独立子进程、CPU4线程、F0开启/严格声调关闭，模型先热身后计时。共享模型锁的排队是真实行为，不能把等待任务数称为GPU并行度。默认单档120秒硬限、p95完整等待30秒预算、RSS5GiB/可用2GiB保护。只用本机已存在模型，不读取现场录音，不发送邮件。

## 四账号实际服务验收

创建另一个新的、无fixtures、启用diagnosis而关闭SMTP的run_demo环境。提供经授权的16kHz单声道PCM16测试WAV；L1-012题面为“这是我朋友，他叫小明。”。工具会创建4个合成账号并保存音频，仅能针对空演示库运行。

```bash
python '03_管理端/当前开发/web/verify_live.py' --base http://127.0.0.1:8971 --root /绝对路径/新演示目录 --wav /绝对路径/授权测试.wav --output /绝对路径/结果.json
```

默认4账号、openai_whisper:small。服务器可用`--users 8 --expected-model whisper:small`核对Faster-Whisper；每档必须另建空库，账号上限16。完成时间是管理轮询观察上界，包含同步与冷模型加载；不是模型纯推理。

它核查重复回执、完成排除、跨账号保护、4份真实模型结果、冻结题面、管理回放、覆盖一致和ZIP逐文件校验。算法接口通不等于准确率高；真人准确率需另建人工真值集。测试目录、邮箱、令牌、原始音频和数据包不得提交公开仓库。
