import subprocess
import json
import sys
import os
import urllib.request
import urllib.error

def load_llm_config():
    config_path = os.path.expanduser("~/.autocli/config.json")
    try:
        if not os.path.exists(config_path):
            print(f"⚠️ [Agent]: 找不到配置文件 {config_path}")
            return {}
        with open(config_path, "r", encoding="utf-8") as f:
            config = json.load(f)
            return config.get("llm", {})
    except Exception as e:
        print(f"⚠️ [Agent]: 读取 ~/.autocli/config.json 失败: {e}")
        return {}

def call_llm(prompt, llm_config):
    endpoint = llm_config.get("endpoint")
    api_key = llm_config.get("apikey")
    model_name = llm_config.get("modelname", "gpt-4o")
    
    if not endpoint or not api_key:
        return "⚠️ 本地未正确配置 LLM Endpoint 或 ApiKey，无法调用真实模型 API。"
        
    messages = [
        {"role": "system", "content": "You are a senior technical analyst. Read the provided scraped JSON context (which includes full extracted article contents) and provide a comprehensive, evidence-based judgment or summary answering the user's question."},
        {"role": "user", "content": prompt}
    ]
    
    payload = json.dumps({
        "model": model_name,
        "messages": messages,
        "temperature": 0.3
    }).encode("utf-8")
    
    req = urllib.request.Request(endpoint, data=payload, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", f"Bearer {api_key}")
    
    try:
        with urllib.request.urlopen(req, timeout=120) as response:
            res_data = json.loads(response.read().decode("utf-8"))
            return res_data["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as e:
        return f"⚠️ LLM API 请求错误: {e.code} - {e.reason}\nResponse: {e.read().decode('utf-8')}"
    except urllib.error.URLError as e:
        return f"⚠️ LLM 网络调用失败: {getattr(e, 'reason', str(e))}"
    except Exception as e:
        return f"⚠️ LLM 解析出错: {str(e)}"

def call_autocli(*args, **kwargs):
    script_dir = os.path.dirname(os.path.abspath(__file__))
    bin_path = os.path.join(script_dir, "..", "target", "debug", "autocli")
    
    if not os.path.exists(bin_path):
        return {"status": "error", "error": f"找不到二进制文件: {bin_path}，请确保已经先执行过 cargo build"}
        
    cmd = [bin_path]
    cmd.extend(args)
    for k, v in kwargs.items():
        cmd.extend([f"--{k}", str(v)])
        
    cmd.extend(["--format", "json"])
    
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        data = json.loads(result.stdout)
        return {"status": "success", "data": data}
    except subprocess.CalledProcessError as e:
        return {"status": "error", "error": e.stderr}
    except json.JSONDecodeError:
        return {"status": "error", "error": f"无法解析 JSON\n原始输出: {result.stdout}"}

if __name__ == "__main__":
    print("🤖 [Agent 思考中]: 用户想综合评判 Rust 的 Web 框架哪个好，我要去调用本地抓取能力并深入阅读前几篇文章...")
    
    print("🌎 [Agent]: 正在 duckduckgo 搜索 'Rust web framework benchmark'...")
    search_res = call_autocli("duckduckgo", "search", "Rust web framework benchmark")
    
    if search_res["status"] != "success":
        print(f"\n⚠️ [Agent 报警]: 搜索工具调用失败！错误信息:\n{search_res.get('error')}")
        sys.exit(1)
        
    items = search_res["data"]
    # 过滤掉特殊的诸如 'paa' (People Also Ask) 这样的纯文本结果片段
    items = [item for item in items if item.get('url')][:3]  # 取前3条深度阅读
    
    print(f"✅ [Agent]: 成功获取到 {len(items)} 个具有 URL 的搜索结果。开始逐项深入阅读网页内容...")
    
    aggregated_context = []
    
    for idx, item in enumerate(items):
        url = item.get("url")
        title = item.get("title")
            
        print(f"\n   📖 正在深度阅读 [{idx+1}/{len(items)}]: {title}")
        print(f"      🔗 {url}")
        
        # 调用 autocli read 解析目标文章
        read_res = call_autocli("read", url)
        
        if read_res["status"] == "success":
            article_data = read_res["data"]
            # autocli read 返回数组，我们取第一条
            if isinstance(article_data, list) and len(article_data) > 0:
                # 尽量获取纯文本以节省 Token
                textContent = article_data[0].get("textContent", article_data[0].get("content", "内容为空"))
                # 由于文章可能极长，我们截断前 4000 字符用于核心分析
                textContent = textContent[:4000] + ("...\n[内容由于太长而被截断]" if len(textContent) > 4000 else "")
            else:
                textContent = "未提取到正文结构"
        else:
            textContent = f"抓取失败: {read_res.get('error')}"
            
        aggregated_context.append({
            "source": f"搜索结果 {idx+1}",
            "title": title,
            "url": url,
            "search_snippet": item.get("snippet", ""),
            "full_article_content": textContent
        })
        print(f"      ✅ 阅读完毕, 提取字数: {len(textContent)}")
        
    context_str = json.dumps(aggregated_context, ensure_ascii=False, indent=2)
    
    print("\n🤖 [Agent 阶段二开始]: 数据拉取全量完毕，即将发送给底层大模型综合判断...")
    llm_cfg = load_llm_config()
    
    prompt = f"""
请阅读以下 Agent 刚刚利用无头浏览器从 Google 搜索并【逐项点进去阅读全文】提取出来的结构化 JSON 结果。
这些结果包含了搜索摘要和截取的网页部分全文。

任务要求：
1. 结合全文信息，给出一个深度判断或总结：“目前关于 Rust Web 框架的对比和性能结论到底如何？”
2. 在你的回答中，必须要引用出处（指明是综合了哪篇文章或某个来源的实测数据）。
3. 保持专业客观，如果抓取的内容报错或者为截断内容，请推测其核心结论并加以说明。

【抓取返回的深读 JSON 内容】
{context_str}
"""
    llm_response = call_llm(prompt, llm_cfg)
    
    print("\n===============================")
    print("💡 [Agent 结合深读后的真实生成结论]")
    print("===============================\n")
    print(llm_response)
    print("\n===============================")
