"""
auto_adapter_agent.py — 自进化适配器 Agent

核心流程：
  1. 检查本地是否已有目标 Adapter
  2. 如果缺失 → 调用 LLM 生产初版 YAML
  3. 执行验证 → 如果失败 → 用 autocli read 真实抓取目标网页 DOM
  4. 将报错 + 真实 DOM + 已有成功模板 喂给 LLM 做反思修复
  5. 最多尝试 MAX_RETRIES 轮自愈

依赖：
  - ./target/debug/autocli  (已编译的 AutoCLI 二进制)
  - ~/.autocli/config.json  (LLM endpoint/apikey/modelname)
  - ../prompts/generate-adapter.md (YAML 生成规范)
"""
import subprocess
import json
import sys
import os
import urllib.request
import urllib.error

MAX_RETRIES = 2  # 最多自愈修复次数

# ─────────────────────────────────────────────
# 基础工具函数
# ─────────────────────────────────────────────

def load_llm_config():
    """读取 ~/.autocli/config.json 的 LLM 配置段"""
    config_path = os.path.expanduser("~/.autocli/config.json")
    try:
        if not os.path.exists(config_path):
            print(f"⚠️ [Agent]: 找不到配置文件 {config_path}")
            return {}
        with open(config_path, "r", encoding="utf-8") as f:
            return json.load(f).get("llm", {})
    except Exception as e:
        print(f"⚠️ [Agent]: 读取配置失败: {e}")
        return {}


def call_llm(prompt, llm_config, *, system_msg=None, temperature=0.1):
    """真实调用 OpenAI-compatible LLM API"""
    endpoint = llm_config.get("endpoint")
    api_key = llm_config.get("apikey")
    model_name = llm_config.get("modelname", "gpt-4o")

    if not endpoint or not api_key:
        return "⚠️ 本地未正确配置 LLM Endpoint 或 ApiKey。"

    sys_content = system_msg or (
        "You are an expert at generating AutoCLI YAML adapters. "
        "You write valid YAML strictly following the user's instructions."
    )
    messages = [
        {"role": "system", "content": sys_content},
        {"role": "user", "content": prompt},
    ]

    payload = json.dumps({
        "model": model_name,
        "messages": messages,
        "temperature": temperature,
    }).encode("utf-8")

    req = urllib.request.Request(endpoint, data=payload, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", f"Bearer {api_key}")

    try:
        with urllib.request.urlopen(req, timeout=300) as response:
            res_data = json.loads(response.read().decode("utf-8"))
            return res_data["choices"][0]["message"]["content"]
    except Exception as e:
        return f"⚠️ LLM 调用出错: {str(e)}"


def get_bin_path():
    """获取 autocli 二进制路径"""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(script_dir, "..", "target", "debug", "autocli")


def call_autocli(*args, timeout=30):
    """
    调用 ./target/debug/autocli，返回 dict:
      {"status": "success"|"error", "data": ..., "stdout": ..., "stderr": ...}
    """
    bin_path = get_bin_path()
    if not os.path.exists(bin_path):
        return {"status": "error", "error": f"找不到: {bin_path}"}

    cmd = [bin_path] + list(args) + ["--format", "json"]
    print(f"🛠️  [CLI]: {' '.join(cmd)}")

    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout
        )
        if result.returncode != 0:
            return {
                "status": "error",
                "error": result.stderr.strip(),
                "stdout": result.stdout.strip(),
            }
        data = json.loads(result.stdout) if result.stdout.strip() else []
        return {"status": "success", "data": data, "stdout": result.stdout}
    except subprocess.TimeoutExpired:
        return {"status": "error", "error": "命令执行超时"}
    except json.JSONDecodeError:
        return {"status": "error", "error": f"JSON 解析失败", "stdout": result.stdout}
    except Exception as e:
        return {"status": "error", "error": str(e)}


# ─────────────────────────────────────────────
# 核心 Agent 逻辑
# ─────────────────────────────────────────────

def check_adapter_exists(site_name, command_name):
    """检查 ~/.autocli/adapters/ 下是否已存在"""
    adapter_path = os.path.expanduser(
        f"~/.autocli/adapters/{site_name}/{command_name}.yaml"
    )
    return os.path.exists(adapter_path), adapter_path


def load_reference_adapter():
    """
    加载一个已知能正确工作的 DOM 解析型 adapter 作为 Few-Shot 参考模板。
    这里用 google/search.yaml，因为它是 DOM 提取搜索结果的标准范例。
    """
    script_dir = os.path.dirname(os.path.abspath(__file__))
    ref_path = os.path.join(script_dir, "..", "adapters", "google", "search.yaml")
    try:
        with open(ref_path, "r", encoding="utf-8") as f:
            return f.read()
    except Exception:
        return ""


def load_generation_rules():
    """加载 generate-adapter.md 规范"""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    prompt_file = os.path.join(script_dir, "..", "prompts", "generate-adapter.md")
    try:
        with open(prompt_file, "r", encoding="utf-8") as f:
            return f.read()
    except Exception as e:
        print(f"⚠️ [Agent]: 读取 generate-adapter.md 失败: {e}")
        return ""


def fetch_real_page_dom(url):
    """
    用 autocli read 真实抓取目标网页的纯文本 DOM 内容。
    这样 LLM 就能看到真正的 HTML 结构而不是靠猜。
    """
    print(f"🌐 [Agent 实地勘察]: 正在用 autocli read 打开 {url} 抓取真实 DOM...")
    result = call_autocli("read", url, timeout=20)

    if result["status"] == "success":
        raw = result.get("stdout", "")
        # 截取前 6000 字符，够 LLM 理解结构即可
        return raw[:6000] + ("\n...[DOM 过长已截断]" if len(raw) > 6000 else "")
    else:
        return f"[抓取失败: {result.get('error', '未知错误')}]"


def extract_yaml_from_response(response_text):
    """从 LLM 的 Markdown 回复里提取纯 YAML 代码块"""
    # 打印 LLM 原始返回的前 500 字符用于调试
    print(f"\n🔬 [DEBUG] LLM 原始返回 (前500字符):\n{response_text[:500]}\n")

    if "```yaml" in response_text:
        return response_text.split("```yaml")[1].split("```")[0].strip()
    elif "```yml" in response_text:
        return response_text.split("```yml")[1].split("```")[0].strip()
    elif "```" in response_text:
        return response_text.split("```")[1].split("```")[0].strip()
    # 最后尝试：直接找 site: 开头的那一行到末尾
    lines = response_text.strip().split("\n")
    for i, line in enumerate(lines):
        if line.strip().startswith("site:"):
            return "\n".join(lines[i:]).strip()
    return response_text.strip()


def save_adapter(yaml_path, yaml_content):
    """将 YAML 写入磁盘"""
    os.makedirs(os.path.dirname(yaml_path), exist_ok=True)
    with open(yaml_path, "w", encoding="utf-8") as f:
        f.write(yaml_content)
    print(f"💾 [Agent]: YAML 已保存至 {yaml_path}")


def generate_first_draft(site_name, command_name, target_url, llm_cfg):
    """
    第一轮生成：用超精简 prompt (<800 token) 避免远端模型断连。
    不包含 DOM 内容（太长），只给结构性提示。DOM 留给自愈阶段使用。
    """
    prompt = f"""生成 AutoCLI YAML：为 DuckDuckGo 搜索解析 DOM。

参考（Google 搜索的写法）：
site: google
name: search
domain: google.com
strategy: public
browser: true
args:
  keyword:
    type: str
    required: true
    positional: true
columns: [title, url, snippet]
pipeline:
  - navigate:
      url: "https://www.google.com/search?q=${{{{ args.keyword | urlencode }}}}"
      settleMs: 2000
  - evaluate: |
      (function() {{
        var results = [];
        document.querySelectorAll('#rso a').forEach(function(link) {{
          var h3 = link.querySelector('h3');
          if (!h3) return;
          results.push({{ title: h3.textContent, url: link.href, snippet: '' }});
        }});
        return results;
      }})()

现在为 DuckDuckGo 生成类似的 YAML。要点：
- site: {site_name}, name: {command_name}, domain: duckduckgo.com
- navigate url: https://duckduckgo.com/?q=${{{{ args.keyword | urlencode }}}}
- settleMs: 3000
- DuckDuckGo 搜索结果在 article[data-testid="result"] 中
- 每个结果的标题在 a[data-testid="result-title-a"] 的 h2 中
- 链接在同一个 a 标签的 href 中
- 摘要在 div[data-result="snippet"] span 中

直接输出 YAML，以 site: 开头，不要解释："""

    print(f"🧠 [Agent 第一轮生成]: 超精简 prompt → {llm_cfg.get('modelname')}...")
    response = call_llm(prompt, llm_cfg)
    yaml_content = extract_yaml_from_response(response)
    print(f"📋 [DEBUG] 提取后的 YAML (前300字符):\n{yaml_content[:300]}\n")
    return yaml_content


def heal_adapter(site_name, command_name, target_url, search_query,
                 old_yaml, error_msg, llm_cfg, attempt):
    """
    自愈修复：将上一轮的 YAML + 报错现场 + 真实 DOM 再次喂给 LLM 进行修正。
    """
    real_dom = fetch_real_page_dom(f"https://duckduckgo.com/?q={search_query}")
    reference = load_reference_adapter()

    prompt = f"""
你之前为 {site_name} 生成的 YAML Adapter 在执行时出错了（第 {attempt} 次失败）。
我现在需要你根据错误信息和真实的页面 DOM 修正它。

【上一轮生成的 YAML（有 Bug）】
```yaml
{old_yaml}
```

【AutoCLI 执行报错输出】
```
{error_msg}
```

【目标网页真实 DOM（autocli read 抓取）】
```
{real_dom}
```

【已知能正确工作的参考模板 — google/search.yaml】
```yaml
{reference}
```

【诊断要求】
1. 分析报错是**传参问题**（如缺少 required arg）还是**网站 DOM 选择器写错了**。
2. 如果输出为空数组，说明选择器没有命中任何元素，你需要根据真实 DOM 调整选择器。
3. DuckDuckGo 的搜索结果是 SSR，不存在 XHR API，**必须用 DOM 解析**。
4. 生成修复后的完整 YAML，直接以 `site: {site_name}` 开头，不要解释：
"""
    print(f"🩺 [Agent 自愈第 {attempt} 轮]: 将报错 + 真实 DOM 喂给 LLM 重新诊断修复...")
    response = call_llm(prompt, llm_cfg)
    return extract_yaml_from_response(response)


# ─────────────────────────────────────────────
# 主程序
# ─────────────────────────────────────────────

if __name__ == "__main__":
    target_site_name = "duckduckgo"
    target_command = "search"
    target_url = "https://duckduckgo.com/?q=Rust+web+framework"
    search_query = "Rust web framework"

    print(f"🤖 [Agent]: 用户要求去 '{target_site_name}' 搜索 '{search_query}'...")

    exists, yaml_path = check_adapter_exists(target_site_name, target_command)
    llm_cfg = load_llm_config()

    if exists:
        print(f"✅ [Agent]: 发现已有适配器 {yaml_path}，直接尝试执行...")
    else:
        print("💡 [Agent]: 本地缺失该适配器！启动 自适应生成 流程...")
        print("-> 读取 generate-adapter.md 规范")
        print("-> 读取 google/search.yaml 参考模板")
        print("-> 使用 autocli read 抓取目标网页真实 DOM")
        print("-> 调用 ~/.autocli/config.json 配置的 LLM\n")

        yaml_content = generate_first_draft(
            target_site_name, target_command, target_url, llm_cfg
        )

        if not yaml_content or "site:" not in yaml_content:
            print("⚠️ [Agent]: 初版生成失败，未返回合法 YAML，任务终止。")
            sys.exit(1)

        print("🎉 [Agent]: 初版 Adapter 已生成！")
        save_adapter(yaml_path, yaml_content)

    # ── 验证 + 自愈循环 ──────────────────────────
    current_yaml = open(yaml_path, "r").read() if os.path.exists(yaml_path) else ""

    for attempt in range(MAX_RETRIES + 1):
        print(f"\n{'='*40}")
        print(f"🚀 [Agent 执行验证 (第 {attempt + 1} 次)]")
        print(f"{'='*40}")

        result = call_autocli(target_site_name, target_command, search_query, timeout=30)

        if result["status"] == "success":
            data = result.get("data", [])
            if isinstance(data, list) and len(data) > 0:
                print(f"\n🏆 [Agent 完全胜利]: 成功获取到 {len(data)} 条结构化数据！\n")
                for item in data[:3]:
                    title = item.get("title", item.get("name", ""))
                    url = item.get("url", item.get("link", ""))
                    snippet = item.get("snippet", item.get("body", ""))[:100]
                    print(f"  🔍 {title}")
                    print(f"     🔗 {url}")
                    if snippet:
                        print(f"     📄 {snippet}...")
                    print()
                break
            else:
                err_msg = (
                    f"命令执行成功但返回了空数组 []。\n"
                    f"原始 stdout: {result.get('stdout', '')[:500]}"
                )
        else:
            err_msg = result.get("error", "未知错误")

        # 检查是否还能再试
        if attempt >= MAX_RETRIES:
            print(f"\n❌ [Agent]: 已达到最大重试次数 ({MAX_RETRIES})，自愈失败。")
            print(f"   最后一次错误: {err_msg[:300]}")

            # 最终诊断
            print("\n🤔 [Agent 最终诊断]: 调用 LLM 给出最终建议...")
            diagnosis = call_llm(
                f"""AutoCLI 动态适配器在 {MAX_RETRIES + 1} 次尝试后仍然失败。
最后的错误: {err_msg[:500]}
当前的 YAML:
```yaml
{current_yaml}
```
请简要分析：1) 根因是什么？2) 建议下一步去怎么做？""",
                llm_cfg,
                system_msg="You are a world-class SRE. Give concise diagnosis.",
            )
            print(f"\n{'='*40}")
            print("🩺 [Agent 最终诊断报告]")
            print(f"{'='*40}\n")
            print(diagnosis)
            sys.exit(1)

        # 执行自愈
        print(f"\n⚠️ [Agent]: 执行失败: {err_msg[:200]}")
        print(f"🔄 [Agent]: 启动自愈修复 (第 {attempt + 1} 轮)...")

        new_yaml = heal_adapter(
            target_site_name, target_command, target_url, search_query,
            current_yaml, err_msg, llm_cfg, attempt + 1,
        )

        if new_yaml and "site:" in new_yaml:
            current_yaml = new_yaml
            save_adapter(yaml_path, new_yaml)
        else:
            print("⚠️ [Agent]: 自愈生成的内容不包含合法 YAML，跳过本轮...")
