# 本机 OpenAI Whisper 接入（2026-11-30）

新增可选 `ASR_BACKEND=openai_whisper`，使用 OpenAI Whisper 的真实 PyTorch 推理与本地权重。原 `whisper` 仍指 faster-whisper/CTranslate2，`sensevoice`、`paraformer` 仍使用 FunASR，原有分支不变。

本机已有官方 `small.pt`，因此采用此适配可避免重新下载另一格式的模型。不能把 `.pt` 直接作为 faster-whisper 的 CTranslate2 模型目录。此方案运行在本机，不能将此前实验室服务器的推理耗时写成本机结果。

## 环境与配置

本次专用环境位于项目私有目录 `.integration-private/asr-venv`，使用 Python 3.14.6，复用已安装的 PyTorch 2.14.0、NumPy 2.4.6、Numba 0.65.1；新依赖只安装到该环境，未更改原 Conda 或管理端环境。实际安装 OpenAI Whisper `20250625`、praat-parselmouth `0.4.7` 及统一 Web 的 `requirements-demo.txt`。

在独立环境中安装依赖：

```bash
python -m pip install --index-url https://pypi.org/simple openai-whisper==20250625 praat-parselmouth==0.4.7 -r "03_管理端/当前开发/web/requirements-demo.txt"
```

启动服务前设置：

```bash
export ASR_BACKEND=openai_whisper
export ASR_MODEL=small
export ASR_DEVICE=cpu
export ASR_CPU_THREADS=4
export OPENAI_WHISPER_MODEL_PATH="$HOME/.cache/whisper/small.pt"
export OMP_NUM_THREADS=4
export MKL_NUM_THREADS=4
export TONE_EVIDENCE=1
export TONE_REPORT=off
```

可将 `NUMBA_CACHE_DIR` 指向本项目私有缓存目录，避免把运行缓存写进共享 Python 环境。启动统一 Web 时使用上述专用环境的 Python，并使用新的独立数据目录及 `--enable-diagnosis`；不覆盖已有数据库或录音。

`OPENAI_WHISPER_MODEL_PATH` 是已有本地权重文件；未设置时只查找用户缓存下的同名 `.pt`。文件缺失直接失败，不自动下载权重。`ASR_MODEL` 保留公开模型名称，诊断版本不会包含本地绝对路径。CPU 线程数限 1—32，默认 4，仅在选择此后端时设置。

## 实际检查与边界

| 检查 | 本次结果 |
| --- | --- |
| 本地模型完整性 | `small.pt` 共 483,617,219 字节，SHA-256 `9ecf779972d90ba49c06d968637d720dd632c55bbf19d441fb42bf17a411e794`，与官方模型清单一致 |
| 真实模型加载 | CPU、4 线程成功，实测约 0.99 秒 |
| 合成输入推理 | 1 秒内存静音实际执行模型，约 2.31 秒，返回空文本；仅验证执行路径，不代表真实语音效果 |
| 适配单元测试 | 8 项通过，使用明确 mock；覆盖本地加载、词时间戳、无参考答案提示、缺文件/非法线程数/无效输出失败 |
| 真实录音 | 本适配准备阶段未读取、改写或测试用户真实录音；须在独立网站另行完成本人录音验收 |

识别只接收音频，不把参考题文作为 `initial_prompt` 或热词。中文、beam size 5、temperature 0、关闭前文依赖、CPU 使用 FP32；词级时间戳归一为现有 `text/start/end` 结构供声调证据定位。ASR 无中文文本时原诊断层明确失败，不构造零偏误结果。

`TONE_REPORT=off` 表示声调只保留证据，不自动上报声调错误；“声调偏误 0”不证明声调正确。本次检查也不构成算法准确率或跨设备验收。

官方依据：[OpenAI Whisper 模型加载与校验](https://github.com/openai/whisper/blob/main/whisper/__init__.py)、[faster-whisper 模型格式与用法](https://github.com/SYSTRAN/faster-whisper)。
