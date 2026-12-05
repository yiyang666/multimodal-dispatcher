# Qwen4 GGUF 单卡部署

本方案使用 `Qwen4-35B-A3B` Q4_K_M、支持 Qwen4 的 llama.cpp CUDA13 镜像和 Dispatcher。
文本、图片理解从 `/v1/chat/completions` 调用；图像/视频生成继续由 ComfyUI 负责。

## 版本和资源

- 主权重采用 `ggml-org/Qwen4-35B-A3B-GGUF` 的三个 Q4_K_M 分片，另配 Q8_0 mmproj。
- 首次下载时固定 Hugging Face 完整 commit SHA；每个文件验证元数据中的 SHA256。
- llama.cpp 必须含 Qwen4 支持（上游 PR #33626）；九月的 b11011 不能作为运行版本。
- `QWEN4_LLAMA_IMAGE` 填入验证通过的 CUDA13 镜像 digest，不用浮动 `latest` 做正式部署。
- 初始上下文 32768、单并发；嵌入表在 CPU 侧按需加载。磁盘大小不等于常驻显存。
- 32GB 显卡先验收显存峰值与速度，再扩大上下文；原生1M并非部署承诺。
- baseline 不启用 MTP，基线完成后再下载匹配 MTP 头，对比吞吐、首字延迟和显存。

## 下载顺序

在服务器上先检查 `ip route`，由有线网卡下载。以下命令中的网卡与数据路径按环境填写：

```bash
python3 deploy/download_qwen4.py \
  --interface "$DOWNLOAD_INTERFACE" \
  --output "$QWEN4_MODELS"
```

默认依次尝试 Hugging Face 官方和 hf-mirror，始终绑定指定网卡。下载低于256KiB/s持续90秒
或连接失败时重试，再切换镜像源。`.part` 文件支持续传；已完成文件校验失败时停止，不覆盖。
脚本只写下载目录并调用 curl，不会自行切换 Wi-Fi 或修改系统路由。

服务器已有 `aria2c` 时可增加 `--connections 8` 使用并行 Range 下载；仍绑定同一指定网卡、
固定 revision 并在完成后校验整个文件的 SHA256。默认单连接 curl。切换前先停止原下载进程及其
子进程，禁止两个下载器同时写同一个 `.part`；aria2 的续传控制文件也应保留。

有线及镜像均不通时，部署人员才切换已保存的 Visitor-B，再将 `--interface` 改成 Wi-Fi
网卡并重跑。下载结束恢复之前的 Wi-Fi；管理SSH连接和下载出口分别确认。

`download-manifest.json` 记录 repo、revision、大小和 SHA256，作为部署版本记录保留在模型目录。
重跑时复用固定 revision，不会混入新的分片。

## 后端和注册

在服务器未跟踪的环境文件中提供：

```dotenv
QWEN4_LLAMA_IMAGE=ghcr.io/ggml-org/llama.cpp@sha256:<verified-digest>
QWEN4_MODELS=/path/to/verified/models
QWEN4_LOCAL_PORT=8081
QWEN4_CONTEXT=32768
QWEN4_CONTAINER=qwen4-server
```

使用 `deploy/qwen4-compose.yaml` 预先创建后端容器，由 Dispatcher 按请求启动：

```bash
docker compose --env-file /path/to/private.env -f deploy/qwen4-compose.yaml config -q
docker compose --env-file /path/to/private.env -f deploy/qwen4-compose.yaml create qwen4-server
```

把 `config/models.example.yaml` 的 `qwen4-agent-example` 复制到实际的未跟踪注册表，改成
自己的稳定 ID 并启用。容器名、Docker网络地址与 Compose 必须一致。`upstream_model` 对应
容器命令的 `--alias qwen4-35b-a3b`，`release: stop` 用于切换或空闲时释放显存。

服务只把诊断端口绑定 `127.0.0.1`，业务客户端通过 Dispatcher 访问。自定义 Compose项目名和
部署路径留在环境配置，公共样例不包含真实IP、私有路径或凭据。

## 验收顺序

1. `modelctl health/list` 确认注册，`modelctl use <ID>` 确认冷启动和 `/health` 正常。
2. 中文多轮问答与确定性算术，记录首字延迟、生成速率和显存峰值。
3. SSE 请求收到增量数据及 `[DONE]`，结束后在途计数回到0。
4. `tools` / `tool_choice` 返回有效工具调用，随后用 `tool` 消息回填完成第二轮。
5. `response_format` JSON schema约束，确认实际结果可解析且符合预期字段。
6. 生成本地非敏感测试图，以 base64 data URL 调用，确认识图功能。
7. 接近32K的长输入与多轮历史，明确保留输出余量；超限请求应可控失败。
8. 经 Dispatcher 切换到 ComfyUI 并完成一张普通测试图，再切回Qwen4；验证显存释放。
9. `modelctl release` 后容器停止；重启后再次激活并检查配置持久性。

所有结果记录权重revision、镜像digest、Dispatcher tag、参数、耗时、用量及错误。
视频理解、128K上下文、MTP分别单独验收，不由32K文本通过推断它们也通过。

## 发布与部署

本地 develop 完成代码、样例和验证后发布新 tag。服务器先备份已有差异，确认通用差异已进入
发布版本，再检出固定 tag；服务器禁止新建源码补丁或提交。重新构建 Dispatcher时使用该tag，
真实注册表和父 Compose按机器单独维护。升级前确认无在途请求与ComfyUI排队任务。

## 参考

- [Qwen官方模型](https://huggingface.co/Qwen/Qwen4-35B-A3B)
- [ggml-org GGUF与嵌入表说明](https://huggingface.co/ggml-org/Qwen4-35B-A3B-GGUF)
- [llama.cpp Qwen4支持](https://github.com/ggml-org/llama.cpp/pull/33626)
- [llama.cpp服务参数](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)
