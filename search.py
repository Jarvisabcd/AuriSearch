import os
import json
import time
import sqlite3
import requests
import chromadb
from chromadb.utils import embedding_functions
from openai import OpenAI
from tavily import TavilyClient
import re
from pathlib import Path

from paper_figure_extract import extract_figures_for_query, get_default_figures_root

# ==========================================
# 1. 配置区（从环境变量读取，勿硬编码密钥）
# ==========================================
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "").strip()
OPENAI_BASE_URL = os.environ.get("OPENAI_BASE_URL", "https://openrouter.ai/api/v1").strip()
TAVILY_API_KEY = os.environ.get("TAVILY_API_KEY", "").strip()

if not OPENAI_API_KEY or not TAVILY_API_KEY:
    raise RuntimeError(
        "请设置环境变量 OPENAI_API_KEY 与 TAVILY_API_KEY（可写入 .env，已在 .gitignore 中忽略）"
    )

openai_client = OpenAI(api_key=OPENAI_API_KEY, base_url=OPENAI_BASE_URL)
tavily_client = TavilyClient(api_key=TAVILY_API_KEY)

chroma_client = chromadb.PersistentClient(path="./mof_elec_ultimate_cache")
openai_ef = embedding_functions.OpenAIEmbeddingFunction(
    api_key=OPENAI_API_KEY, api_base=OPENAI_BASE_URL, model_name="text-embedding-3-small"
)
collection = chroma_client.get_or_create_collection(
    name="mof_elec_evolution_memory", embedding_function=openai_ef, metadata={"hnsw:space": "cosine"}
)

# ==========================================
# 2. SQLite 长期材料数据库配置
# ==========================================
DB_PATH = "./mof_materials.db"

def init_sqlite_db():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS mof_data (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mof_name TEXT NOT NULL,
            normalized_name TEXT NOT NULL UNIQUE, 
            metal_node TEXT,
            ligand TEXT,
            electronic_conductivity TEXT,
            test_conditions TEXT,
            original_sentence TEXT,
            doi_url TEXT,
            source_query TEXT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()
    conn.close()

def normalize_mof_name(name: str) -> str:
    if not name: return ""
    return re.sub(r'[^a-z0-9]', '', name.lower())

def check_and_insert_mof(mof_data: dict, source_query: str) -> bool:
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    mof_name = mof_data.get("mof_name", "Unknown")
    norm_name = normalize_mof_name(mof_name)
    
    if not norm_name or norm_name == "unknown":
        return False

    cursor.execute("SELECT mof_name, electronic_conductivity FROM mof_data WHERE normalized_name = ?", (norm_name,))
    existing_record = cursor.fetchone()
    
    if existing_record:
        print(f"      🛑 [去重拦截] 数据库已存在: {existing_record[0]} (记录值: {existing_record[1]})")
        conn.close()
        return False
        
    try:
        cursor.execute('''
            INSERT INTO mof_data 
            (mof_name, normalized_name, metal_node, ligand, electronic_conductivity, test_conditions, original_sentence, doi_url, source_query)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            mof_name, norm_name, mof_data.get("metal_node", ""), mof_data.get("ligand", ""),
            mof_data.get("electronic_conductivity", ""), mof_data.get("test_conditions", ""),
            mof_data.get("original_sentence", ""), mof_data.get("doi_url", ""), source_query
        ))
        conn.commit()
        print(f"      ✅ [入库成功] 新材料收录: {mof_name} | {mof_data.get('electronic_conductivity')}")
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()

init_sqlite_db()

# ==========================================
# 3. 搜索引擎 (扩大抓取数量)
# ==========================================
def search_tavily(query: str):
    try:
        # [修改] 提高单次抓取网页数量到 5 个
        res = tavily_client.search(query=query, search_depth="advanced", max_results=5)
        return "\n".join([f"[Tavily]\nTitle: {r.get('title')}\nURL: {r.get('url')}\nContent: {r.get('content')}\n" for r in res.get("results",[])])
    except: return ""

def search_semantic_scholar(query: str):
    try:
        #[修改] 提高单次获取学术摘要数量到 5 篇
        url = f"https://api.semanticscholar.org/graph/v1/paper/search?query={query}&limit=5&fields=title,abstract,externalIds,url"
        headers = {"User-Agent": "Mozilla/5.0"}
        res = requests.get(url, headers=headers, timeout=10)
        if res.status_code == 200:
            result_str = ""
            for p in res.json().get('data',[]):
                doi = p.get('externalIds', {}).get('DOI', 'N/A')
                result_str += f"[S2]\nTitle: {p.get('title')}\nDOI: {doi}\nURL: {p.get('url')}\nAbstract: {p.get('abstract')}\n\n"
            return result_str
        return ""
    except: return ""


# ==========================================
# 4. Agents 定义区
# ==========================================

def agent_generator(user_intent: str, avoid_list: list, num_queries: int = 2) -> list:
    """Agent 1: 带有黑名单回避功能，强制生成全新搜索词"""
    print(f"\n🧠 [Prompt 生成器] 正在酝酿全新的检索思路...")
    
    high_score_examples =[]
    if collection.count() > 0:
        try:
            results = collection.get(where={"score": {"$eq": 5}}, limit=3)
            if results and results['documents']:
                high_score_examples = results['documents']
        except: pass
        
    system_prompt = f"""你是高通量材料学检索专家。请为用户的需求生成 {num_queries} 个精准的英文Google搜索词。
目标：寻找含有【电子电导率（Electronic Conductivity S/cm）】具体数值的文献。

⚠️ 极度重要：你必须避开以下已经在数据库中存在（已被搜索过）的关键词：
{avoid_list if avoid_list else '无'}
请发挥创造力，换用不同的同义词、材料别名、测试方法术语（如 four-probe, pellet）来绕开上述词汇！

必须严格输出 JSON 格式：
{{"queries":[{{"query": "检索词1", "entities": "金属,配体"}}, ...]}}"""

    response = openai_client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[{"role": "system", "content": system_prompt}, {"role": "user", "content": user_intent}],
        response_format={"type": "json_object"}
    )
    try: return json.loads(response.choices[0].message.content).get("queries",[])
    except: return[]

def agent_domain_judge(new_query: str, old_query: str) -> str:
    """Agent 2: 裁判"""
    prompt = f"判断 '{new_query}' 和 '{old_query}' 搜材料文献是否高度重合？重合输出 <REDUNDANT>，有区别输出 <PROCEED>。"
    res = openai_client.chat.completions.create(
        model="gpt-4o-mini", messages=[{"role": "user", "content": prompt}], temperature=0
    )
    return res.choices[0].message.content.strip()

def check_semantic_duplicate(query: str, entities: str) -> bool:
    """提取出的独立漏斗函数：判断词汇是否重复"""
    if collection.count() == 0: return False
    results = collection.query(query_texts=[query], n_results=1, include=["distances", "metadatas", "documents"])
    if not results['distances'] or len(results['distances'][0]) == 0: return False
    
    dist = results['distances'][0][0]
    old_query = results['documents'][0][0]
    
    if dist <= 0.05:
        print(f"   🚫 [向量查重] '{query}' 与历史高度重合 ({old_query})")
        return True
    elif 0.05 < dist <= 0.25:
        if "<REDUNDANT>" in agent_domain_judge(query, old_query):
            print(f"   🚫 [裁判查重] 专家判定 '{query}' 属于冗余搜索。")
            return True
    return False


def agent_extractor(raw_text: str) -> list:
    """Agent 3: 高通量提取器（一次提取多条材料）"""
    if not raw_text.strip(): return[]
    
    prompt = f"""你是化学数据批量提取专家。阅读以下搜集的多个文献片段：
{raw_text[:20000]} 

任务：全局扫描文本，提取出【所有】带有明确电子电导率（Electronic Conductivity）数值的 MOF 材料。
不要漏掉任何一个！如果在一段文本中发现了3个不同的材料，请全部提取出来！如果只提到质子电导，请忽略它。

⚠️ 要求：
1. original_sentence：必须一字不差复制包含数值的英文原句。
2. doi_url：提取该材料所属文献的 DOI 或 URL。

必须返回包含数组的 JSON：
{{
  "mofs":[
    {{
      "mof_name": "MOF名字",
      "metal_node": "金属",
      "ligand": "配体",
      "electronic_conductivity": "数值及单位 (如 1.5 S/cm)",
      "test_conditions": "测试条件",
      "original_sentence": "原文原句...",
      "doi_url": "DOI或URL"
    }},
    ...可以有多个对象...
  ]
}}
如果没有找到任何符合要求的数据，请返回 {{ "mofs":[] }}"""
    
    response = openai_client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": prompt}],
        temperature=0.0,
        response_format={"type": "json_object"}
    )
    try:
        return json.loads(response.choices[0].message.content).get("mofs",[])
    except Exception as e:
        print(f"提取JSON失败: {e}")
        return[]


# ==========================================
# 5. 核心工作流引擎 (带有重试闭环机制)
# ==========================================

def run_high_throughput_pipeline(user_intent: str, target_queries: int = 2):
    print(f"\n{'='*80}\n🚀 启动【高通量大撒网】检索任务 -> {user_intent}\n{'='*80}")
    
    valid_queries = []
    avoid_list =[]
    attempts = 0
    max_attempts = 4 # 最多尝试让模型重写4次
    
    # --- 1. 强制生成全新的搜索词 (带有防撞车重试机制) ---
    while len(valid_queries) < target_queries and attempts < max_attempts:
        needed = target_queries - len(valid_queries)
        generated = agent_generator(user_intent, avoid_list, num_queries=needed)
        
        for item in generated:
            query = item.get("query")
            entities = item.get("entities", "")
            
            is_dup = check_semantic_duplicate(query, entities)
            if is_dup:
                avoid_list.append(query)
                print(f"   🔄 [触发重试] 拉入黑名单，逼迫模型重新换词...")
            else:
                valid_queries.append(item)
                # 为防止同一批次内部重复，刚通过的词也加入 avoid_list
                avoid_list.append(query) 
                
        attempts += 1

    if not valid_queries:
        print("   ❌ 重试多次仍未生成全新的搜索词，可能该领域搜索空间已饱和。")
        return

    # --- 2. 批量搜索与批量入库 ---
    for item in valid_queries:
        query = item.get("query")
        entities = item.get("entities", "")
        print(f"\n🔍 [执行全新检索] -> {query}")
        
        print("   🌐 正在大范围抓取网页与学术文献...")
        raw_data = search_tavily(query) + "\n" + search_semantic_scholar(query)

        print("   🖼️ OpenAlex 检索 OA PDF + MinerU 提取论文图片...")
        try:
            figures, _paper_records, fig_log = extract_figures_for_query(
                query,
                get_default_figures_root(Path(__file__).resolve().parent),
                max_papers=0,
                task_context=user_intent,
                figure_filter={"enabled": False},
            )
            print(f"   {fig_log.replace(chr(10), chr(10) + '   ')}")
            for fig in figures:
                print(
                    f"      📷 {Path(fig['saved_path']).name} "
                    f"← {fig.get('paper_title', '')[:50]} (Figure {fig.get('figure_number')})"
                )
        except Exception as e:
            print(f"   ⚠️ 论文图片流水线跳过: {e}")
        
        print("   🧠 提取大模型正在进行【全量数据筛查】...")
        extracted_mofs = agent_extractor(raw_data)
        
        score = 0
        result_summary = ""
        
        if len(extracted_mofs) > 0:
            score = 5
            print(f"   🎉 逆天产出！本次检索一次性挖掘到 {len(extracted_mofs)} 种带数据的材料！")
            mof_names_found =[]
            
            # 批量入库
            for mof in extracted_mofs:
                inserted = check_and_insert_mof(mof, query)
                if inserted:
                    mof_names_found.append(f"{mof.get('mof_name')}({mof.get('electronic_conductivity')})")
            
            result_summary = "Found: " + ", ".join(mof_names_found) if mof_names_found else "All found were duplicates."
        else:
            score = 1
            result_summary = "No numerical electronic conductivity data found."
            print("   ⚠️ 本次抓取的文本中未包含具体电导数值。")
            
        # --- 3. 经验入库 ---
        collection.add(
            documents=[query],
            metadatas=[{"entities": entities, "score": score, "result": result_summary[:500], "timestamp": int(time.time())}],
            ids=[f"q_{int(time.time() * 1000)}"]
        )
        print("   💾 搜索词经验与分数已同步至大脑。")

# ==========================================
# 6. 测试运行
# ==========================================
if __name__ == "__main__":
    
    print("\n[高通量测试: 寻找含硫(S)或含氮(N)的高导电MOF]")
    # 参数 target_queries=2 意味着程序会死磕，直到找到2个完全没有被搜过的独特关键词才开始执行
    run_high_throughput_pipeline("含有S或N配体的电子导电MOF的具体导电数值", target_queries=2)
    
    print("\n📊[当前 SQLite 数据库中的材料清单汇总]:")
    conn = sqlite3.connect(DB_PATH)
    for row in conn.execute("SELECT mof_name, electronic_conductivity FROM mof_data"):
        print(f"   ➤ MOF: {row[0].ljust(15)} | 导电率: {row[1]}")
    conn.close()