# llm-cli

双通道 LLM 命令行工具。同一套代码对接 **DeepSeek 云端** 与 **本地 Ollama**，换模型只改 `base_url`。

零第三方依赖，只用 Python 标准库 `urllib`。

---

## 为什么写这个

每次想问模型一句话，都要开浏览器、登录、粘贴、再复制结果回来，来回四步。把高频的「问答」和「长文摘要」固化成终端命令，一条命令出结果，不用离开当前窗口。

---

## 特性

| 特性 | 说明 |
|---|---|
| 双通道 | DeepSeek（云端）/ Ollama（本地），都走 OpenAI 兼容的 `/chat/completions` |
| 流式输出 | SSE 逐块解析，边生成边打印，不用等整段回复 |
| 长文分段摘要 | 超过阈值自动切段，逐段提炼后二次合并，绕过上下文窗口限制 |
| 零依赖 | 不需要 `pip install`，标准库直接发 HTTP |

---

## 快速开始

### 1. 配置 API Key

到 DeepSeek 开放平台注册并创建 Key，然后设环境变量：

```bash
# Windows CMD
set DEEPSEEK_API_KEY=sk-xxxxxxxx

# Windows PowerShell
$env:DEEPSEEK_API_KEY="sk-xxxxxxxx"

# macOS / Linux
export DEEPSEEK_API_KEY=sk-xxxxxxxx
```

### 2. 问答

```bash
python llm_cli.py ask "什么是向量数据库"
```

### 3. 文件摘要

```bash
python llm_cli.py sum 文章.txt

# 长文：指定每段字符数，超长自动分段再合并
python llm_cli.py sum 长文.txt --chunk 3000
```

### 4. 切到本地模型（可选）

先装 [Ollama](https://ollama.com)，拉一个模型：

```bash
ollama pull qwen2.5
```

然后指定通道：

```bash
python llm_cli.py ask "解释一下 GIL" --provider ollama
```

参数写在子命令前后都可以。

---

## 实现说明

### 双通道为什么只改 base_url

DeepSeek 和 Ollama 都实现了 OpenAI 的 `/chat/completions` 协议，请求体（`model` / `messages` / `stream` / `temperature`）和响应体结构完全一致。所以差异只剩两处：**地址** 和 **鉴权方式**。

```python
PROVIDERS = {
    "deepseek": {"base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
    "ollama":   {"base_url": "http://localhost:11434/v1",  "model": "qwen2.5"},
}
```

本地推理不需要真实 Key，但 OpenAI 协议要求 `Authorization` 头存在，所以填个占位符即可。

### 流式响应怎么解析

开启 `stream: true` 后，服务端返回 SSE，每一行长这样：

```
data: {"choices":[{"delta":{"content":"你"}}]}
data: {"choices":[{"delta":{"content":"好"}}]}
data: [DONE]
```

逐行读、剥掉 `data:` 前缀、`json.loads` 后取 `choices[0].delta.content`，拼起来就是完整回复。遇到 `[DONE]` 终止。

### 长文本怎么绕过上下文窗口

不能把十万字一次塞进去。做法是三步：

1. 按字符数切段（默认 3000 字一段）
2. 每段单独请求，「提炼要点，不超过 150 字」
3. 把所有段落的要点拼起来，再请求一次「合并成完整摘要，去掉重复」

代价是要多花几次请求，换来的是不管多长的文本都能处理。

---

## 用法总览

```
python llm_cli.py [-h] [--provider {deepseek,ollama}] [--model MODEL] {ask,sum} ...

  ask    单轮问答
  sum    文件摘要，超长自动分段合并
```

---

## License

MIT
