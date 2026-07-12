# -*- coding: utf-8 -*-
"""Generate AuriSearch framework diagram SVG with inter-stage data arrows."""
from pathlib import Path

SVG = r'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="1480" height="920" viewBox="0 0 1480 920" font-family="'SimSun', 'Times New Roman', serif">
  <defs>
    <marker id="arrow" markerWidth="12" markerHeight="8" refX="11" refY="4" orient="auto">
      <polygon points="0 0, 12 4, 0 8" fill="#222"/>
    </marker>
    <marker id="arrow-dash" markerWidth="12" markerHeight="8" refX="11" refY="4" orient="auto">
      <polygon points="0 0, 12 4, 0 8" fill="#555"/>
    </marker>
    <marker id="arrow-feedback" markerWidth="10" markerHeight="7" refX="9" refY="3.5" orient="auto">
      <polygon points="0 0, 10 3.5, 0 7" fill="#777"/>
    </marker>
    <linearGradient id="panelBg" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#f8f8f8"/>
      <stop offset="100%" stop-color="#ececec"/>
    </linearGradient>
    <filter id="shadow" x="-2%" y="-2%" width="104%" height="104%">
      <feDropShadow dx="1" dy="1" stdDeviation="2" flood-color="#000" flood-opacity="0.12"/>
    </filter>
  </defs>

  <text x="740" y="38" text-anchor="middle" font-size="20" font-weight="bold" fill="#1a1a1a">通用材料指定物性跨模态融合文献检索与提取框架</text>
  <text x="740" y="60" text-anchor="middle" font-size="12" fill="#555">AuriSearch 异构多智能体跨模态文献挖掘流水线</text>

  <!-- 阶段 1 -->
  <rect x="20" y="78" width="420" height="780" rx="6" fill="url(#panelBg)" stroke="#888" stroke-width="1.5" filter="url(#shadow)"/>
  <rect x="20" y="78" width="420" height="36" rx="6" fill="#d8d8d8" stroke="#888" stroke-width="1.5"/>
  <rect x="20" y="102" width="420" height="12" fill="#d8d8d8"/>
  <text x="230" y="102" text-anchor="middle" font-size="14" font-weight="bold" fill="#222">阶段 1  用户意图编排与检索策略生成</text>

  <rect x="45" y="130" width="88" height="40" rx="4" fill="#fff" stroke="#666" stroke-width="1"/>
  <text x="89" y="155" text-anchor="middle" font-size="10" fill="#333">目标材料</text>
  <rect x="143" y="130" width="88" height="40" rx="4" fill="#fff" stroke="#666" stroke-width="1"/>
  <text x="187" y="155" text-anchor="middle" font-size="10" fill="#333">检索要求</text>
  <rect x="241" y="130" width="88" height="40" rx="4" fill="#fff" stroke="#666" stroke-width="1"/>
  <text x="285" y="155" text-anchor="middle" font-size="10" fill="#333">物性指标</text>
  <rect x="339" y="130" width="88" height="40" rx="4" fill="#fff" stroke="#666" stroke-width="1"/>
  <text x="383" y="155" text-anchor="middle" font-size="10" fill="#333">备注</text>

  <line x1="230" y1="170" x2="230" y2="192" stroke="#444" stroke-width="1.2" marker-end="url(#arrow)"/>
  <rect x="110" y="192" width="240" height="48" rx="4" fill="#e8e8e8" stroke="#555" stroke-width="1.2"/>
  <text x="230" y="212" text-anchor="middle" font-size="11" font-weight="bold" fill="#222">统一任务规格 T</text>
  <text x="230" y="228" text-anchor="middle" font-size="9" fill="#555">材料范围 + 检索要求 + 物性指标 + 约束备注</text>

  <line x1="230" y1="240" x2="230" y2="262" stroke="#444" stroke-width="1.5" marker-end="url(#arrow)"/>
  <rect x="85" y="262" width="290" height="96" rx="4" fill="#fff" stroke="#444" stroke-width="1.5"/>
  <text x="230" y="284" text-anchor="middle" font-size="12" font-weight="bold" fill="#222">Agent-1  检索策略生成器</text>
  <text x="230" y="302" text-anchor="middle" font-size="9.5" fill="#444">基于 LLM 的多角度检索词设计</text>
  <text x="230" y="318" text-anchor="middle" font-size="9" fill="#666">随机探索策略 · 黑名单回避 · 同义词扩展</text>
  <text x="230" y="334" text-anchor="middle" font-size="9" fill="#666">输出 JSON：{query_i, entities_i} × N</text>

  <rect x="45" y="378" width="150" height="64" rx="3" fill="#f4f4f4" stroke="#999" stroke-width="1" stroke-dasharray="4,2"/>
  <text x="120" y="398" text-anchor="middle" font-size="9" font-weight="bold" fill="#444">策略池轮换</text>
  <text x="120" y="416" text-anchor="middle" font-size="8" fill="#666">综述 / 数据表 / 同义词 / 实验方法</text>
  <rect x="265" y="378" width="150" height="64" rx="3" fill="#f4f4f4" stroke="#999" stroke-width="1" stroke-dasharray="4,2"/>
  <text x="340" y="398" text-anchor="middle" font-size="9" font-weight="bold" fill="#444">已入库材料回避</text>
  <text x="340" y="416" text-anchor="middle" font-size="8" fill="#666">SQLite 已有名称 · avoid_list</text>

  <line x1="230" y1="358" x2="230" y2="462" stroke="#444" stroke-width="1.5" marker-end="url(#arrow)"/>
  <rect x="100" y="462" width="260" height="44" rx="4" fill="#ccc" stroke="#444" stroke-width="1.5"/>
  <text x="230" y="482" text-anchor="middle" font-size="10" font-weight="bold" fill="#111">候选检索词集合 Q = {q₁,…,q_N}</text>
  <text x="230" y="496" text-anchor="middle" font-size="8.5" fill="#444">entities 实体标注并行输出</text>

  <circle cx="438" cy="484" r="5" fill="#222"/>
  <circle cx="438" cy="220" r="4" fill="#555"/>

  <rect x="45" y="530" width="370" height="72" rx="3" fill="#fafafa" stroke="#bbb" stroke-width="1"/>
  <text x="230" y="550" text-anchor="middle" font-size="9" font-weight="bold" fill="#444">阶段 1 输出</text>
  <text x="230" y="568" text-anchor="middle" font-size="8.5" fill="#666">多组差异化检索词及材料/物性实体标注</text>
  <text x="230" y="584" text-anchor="middle" font-size="8" fill="#888">迭代重试：attempts &lt; 6，|valid| &lt; N</text>

  <!-- 阶段1→2 传递区 -->
  <rect x="448" y="148" width="64" height="380" rx="4" fill="#f5f5f5" stroke="#bbb" stroke-width="1" stroke-dasharray="3,2"/>
  <text x="480" y="350" text-anchor="middle" font-size="9" fill="#888" transform="rotate(-90 480 350)">阶段 1 → 阶段 2  数据传递</text>

  <line x1="438" y1="220" x2="512" y2="220" stroke="#555" stroke-width="2.5" marker-end="url(#arrow)"/>
  <rect x="456" y="206" width="44" height="28" rx="3" fill="#fff" stroke="#666" stroke-width="1.2"/>
  <text x="478" y="224" text-anchor="middle" font-size="10" font-weight="bold" fill="#333">T</text>

  <line x1="360" y1="484" x2="438" y2="484" stroke="#222" stroke-width="2"/>
  <line x1="438" y1="484" x2="512" y2="484" stroke="#222" stroke-width="4" marker-end="url(#arrow)"/>
  <rect x="452" y="466" width="56" height="36" rx="4" fill="#ddd" stroke="#222" stroke-width="1.5"/>
  <text x="480" y="482" text-anchor="middle" font-size="11" font-weight="bold" fill="#111">Q</text>
  <text x="480" y="496" text-anchor="middle" font-size="8" fill="#555">检索词</text>

  <!-- 阶段 2 -->
  <rect x="518" y="78" width="420" height="780" rx="6" fill="url(#panelBg)" stroke="#888" stroke-width="1.5" filter="url(#shadow)"/>
  <rect x="518" y="78" width="420" height="36" rx="6" fill="#d8d8d8" stroke="#888" stroke-width="1.5"/>
  <rect x="518" y="102" width="420" height="12" fill="#d8d8d8"/>
  <text x="728" y="102" text-anchor="middle" font-size="14" font-weight="bold" fill="#222">阶段 2  语义去重与双源异步文献采集</text>

  <circle cx="528" cy="484" r="5" fill="#222"/>
  <circle cx="528" cy="220" r="4" fill="#555"/>
  <line x1="528" y1="484" x2="558" y2="484" stroke="#222" stroke-width="2" marker-end="url(#arrow)"/>
  <line x1="528" y1="220" x2="558" y2="220" stroke="#555" stroke-width="2" marker-end="url(#arrow)"/>

  <rect x="558" y="130" width="340" height="128" rx="4" fill="#fff" stroke="#444" stroke-width="1.5"/>
  <text x="728" y="152" text-anchor="middle" font-size="12" font-weight="bold" fill="#222">Agent-2  语义去重裁判</text>
  <text x="728" y="170" text-anchor="middle" font-size="8.5" fill="#666">输入：候选检索词 Q + 任务规格 T</text>
  <rect x="578" y="180" width="140" height="40" rx="3" fill="#eee" stroke="#888" stroke-width="1"/>
  <text x="648" y="198" text-anchor="middle" font-size="9" fill="#333">ChromaDB 向量检索</text>
  <text x="648" y="212" text-anchor="middle" font-size="8" fill="#666">cosine dist ≤ τ₁ → 实体比对</text>
  <rect x="738" y="180" width="140" height="40" rx="3" fill="#eee" stroke="#888" stroke-width="1"/>
  <text x="808" y="198" text-anchor="middle" font-size="9" fill="#333">LLM 语义裁判</text>
  <text x="808" y="212" text-anchor="middle" font-size="8" fill="#666">τ₁ &lt; dist ≤ τ₂ → &lt;REDUNDANT&gt;/&lt;PROCEED&gt;</text>

  <line x1="728" y1="258" x2="728" y2="278" stroke="#444" stroke-width="1.5" marker-end="url(#arrow)"/>
  <rect x="608" y="278" width="240" height="38" rx="4" fill="#ddd" stroke="#555" stroke-width="1.2"/>
  <text x="728" y="296" text-anchor="middle" font-size="10" font-weight="bold" fill="#222">有效检索词 Q* = {q*₁,…,q*_K}</text>

  <line x1="728" y1="316" x2="728" y2="338" stroke="#444" stroke-width="1.5" marker-end="url(#arrow)"/>
  <text x="728" y="334" text-anchor="middle" font-size="10" font-weight="bold" fill="#333">asyncio.gather  并行双源检索</text>

  <rect x="548" y="348" width="175" height="88" rx="4" fill="#fff" stroke="#666" stroke-width="1.2"/>
  <text x="635" y="370" text-anchor="middle" font-size="11" font-weight="bold" fill="#222">Tavily</text>
  <text x="635" y="390" text-anchor="middle" font-size="9" fill="#555">开放网络检索</text>
  <rect x="743" y="348" width="175" height="88" rx="4" fill="#fff" stroke="#666" stroke-width="1.2"/>
  <text x="830" y="370" text-anchor="middle" font-size="11" font-weight="bold" fill="#222">Semantic Scholar</text>
  <text x="830" y="390" text-anchor="middle" font-size="9" fill="#555">学术文献检索</text>

  <line x1="635" y1="436" x2="728" y2="468" stroke="#444" stroke-width="1.2" marker-end="url(#arrow)"/>
  <line x1="830" y1="436" x2="728" y2="468" stroke="#444" stroke-width="1.2" marker-end="url(#arrow)"/>
  <rect x="598" y="468" width="260" height="44" rx="4" fill="#ccc" stroke="#444" stroke-width="1.5"/>
  <text x="728" y="488" text-anchor="middle" font-size="10" font-weight="bold" fill="#111">双源文献片段 Raw_text</text>
  <text x="728" y="502" text-anchor="middle" font-size="9" fill="#444">Tavily ⊕ Semantic Scholar</text>

  <circle cx="926" cy="490" r="5" fill="#222"/>

  <line x1="728" y1="512" x2="728" y2="536" stroke="#444" stroke-width="1.2" marker-end="url(#arrow)"/>
  <rect x="558" y="536" width="340" height="78" rx="4" fill="#fff" stroke="#666" stroke-width="1.2" stroke-dasharray="5,3"/>
  <text x="728" y="558" text-anchor="middle" font-size="11" font-weight="bold" fill="#222">OpenAlex  OA PDF 检索（并行支路）</text>
  <text x="728" y="578" text-anchor="middle" font-size="9" fill="#555">MinerU 版面解析 → 论文图表 {fig_j}</text>

  <circle cx="926" cy="575" r="4" fill="#555"/>

  <rect x="558" y="632" width="340" height="64" rx="3" fill="#fafafa" stroke="#bbb" stroke-width="1"/>
  <text x="728" y="652" text-anchor="middle" font-size="9" font-weight="bold" fill="#444">阶段 2 输出</text>
  <text x="728" y="670" text-anchor="middle" font-size="8.5" fill="#666">Raw_text + Figures + 任务规格 T</text>

  <!-- 阶段2→3 传递区 -->
  <rect x="946" y="430" width="64" height="210" rx="4" fill="#f5f5f5" stroke="#bbb" stroke-width="1" stroke-dasharray="3,2"/>
  <text x="978" y="535" text-anchor="middle" font-size="9" fill="#888" transform="rotate(-90 978 535)">阶段 2 → 阶段 3  数据传递</text>

  <line x1="858" y1="490" x2="926" y2="490" stroke="#222" stroke-width="2"/>
  <line x1="926" y1="490" x2="1010" y2="490" stroke="#222" stroke-width="4" marker-end="url(#arrow)"/>
  <rect x="952" y="472" width="52" height="36" rx="4" fill="#ddd" stroke="#222" stroke-width="1.5"/>
  <text x="978" y="488" text-anchor="middle" font-size="9" font-weight="bold" fill="#111">Raw_text</text>
  <text x="978" y="500" text-anchor="middle" font-size="7" fill="#555">文献片段</text>

  <line x1="898" y1="575" x2="926" y2="575" stroke="#555" stroke-width="2"/>
  <line x1="926" y1="575" x2="1010" y2="575" stroke="#555" stroke-width="2.5" stroke-dasharray="6,3" marker-end="url(#arrow-dash)"/>
  <rect x="952" y="558" width="52" height="34" rx="4" fill="#eee" stroke="#666" stroke-width="1.2" stroke-dasharray="4,2"/>
  <text x="978" y="574" text-anchor="middle" font-size="9" font-weight="bold" fill="#333">{fig_j}</text>
  <text x="978" y="586" text-anchor="middle" font-size="7" fill="#666">论文图表</text>

  <line x1="728" y1="696" x2="728" y2="730" stroke="#888" stroke-width="1.2"/>
  <line x1="728" y1="730" x2="978" y2="730" stroke="#888" stroke-width="1.5" stroke-dasharray="4,3"/>
  <line x1="978" y1="730" x2="978" y2="610" stroke="#888" stroke-width="1.5" stroke-dasharray="4,3" marker-end="url(#arrow-dash)"/>
  <rect x="952" y="612" width="52" height="22" rx="3" fill="#fff" stroke="#888" stroke-width="1"/>
  <text x="978" y="627" text-anchor="middle" font-size="9" font-weight="bold" fill="#444">T</text>

  <!-- 阶段 3 -->
  <rect x="1016" y="78" width="444" height="780" rx="6" fill="url(#panelBg)" stroke="#888" stroke-width="1.5" filter="url(#shadow)"/>
  <rect x="1016" y="78" width="444" height="36" rx="6" fill="#d8d8d8" stroke="#888" stroke-width="1.5"/>
  <rect x="1016" y="102" width="444" height="12" fill="#d8d8d8"/>
  <text x="1238" y="102" text-anchor="middle" font-size="14" font-weight="bold" fill="#222">阶段 3  跨模态结构化抽取与演化记忆反馈</text>

  <circle cx="1026" cy="490" r="5" fill="#222"/>
  <circle cx="1026" cy="575" r="4" fill="#555"/>
  <line x1="1026" y1="490" x2="1056" y2="490" stroke="#222" stroke-width="2" marker-end="url(#arrow)"/>
  <line x1="1026" y1="575" x2="1056" y2="575" stroke="#555" stroke-width="2" stroke-dasharray="5,2" marker-end="url(#arrow-dash)"/>

  <text x="1238" y="138" text-anchor="middle" font-size="10" font-weight="bold" fill="#333">跨模态双分支并行抽取（输入：Raw_text + {fig_j} + T）</text>

  <rect x="1036" y="150" width="190" height="130" rx="4" fill="#fff" stroke="#444" stroke-width="1.5"/>
  <text x="1131" y="172" text-anchor="middle" font-size="11" font-weight="bold" fill="#222">文本模态</text>
  <text x="1131" y="192" text-anchor="middle" font-size="9.5" fill="#444">Agent-3  结构化提取器</text>
  <text x="1131" y="210" text-anchor="middle" font-size="8.5" fill="#666">← 接收 Raw_text + T</text>
  <text x="1131" y="230" text-anchor="middle" font-size="8" fill="#555">mof_name · conductivity_value</text>
  <text x="1131" y="248" text-anchor="middle" font-size="8" fill="#555">original_sentence · doi_url</text>

  <rect x="1240" y="150" width="190" height="130" rx="4" fill="#fff" stroke="#444" stroke-width="1.5"/>
  <text x="1335" y="172" text-anchor="middle" font-size="11" font-weight="bold" fill="#222">图像模态</text>
  <text x="1335" y="192" text-anchor="middle" font-size="9.5" fill="#444">Vision-LLM  图表抽取</text>
  <text x="1335" y="210" text-anchor="middle" font-size="8.5" fill="#666">← 接收 {fig_j} + T</text>
  <text x="1335" y="230" text-anchor="middle" font-size="8" fill="#555">表格 · 曲线 · 柱状图数值</text>

  <rect x="1158" y="296" width="160" height="36" rx="4" fill="#ccc" stroke="#555" stroke-width="1.2"/>
  <text x="1238" y="314" text-anchor="middle" font-size="10" font-weight="bold" fill="#222">跨模态融合 → 记录集 R</text>
  <line x1="1131" y1="280" x2="1188" y2="296" stroke="#444" stroke-width="1.2" marker-end="url(#arrow)"/>
  <line x1="1335" y1="280" x2="1288" y2="296" stroke="#444" stroke-width="1.2" marker-end="url(#arrow)"/>

  <line x1="1238" y1="332" x2="1238" y2="358" stroke="#444" stroke-width="1.5" marker-end="url(#arrow)"/>
  <rect x="1098" y="358" width="280" height="58" rx="4" fill="#fff" stroke="#666" stroke-width="1.2"/>
  <text x="1238" y="380" text-anchor="middle" font-size="11" font-weight="bold" fill="#222">SQLite  规范化去重入库</text>
  <text x="1238" y="400" text-anchor="middle" font-size="9" fill="#555">材料标识 + 物性数值 + 原文证据 + DOI 溯源</text>

  <line x1="1238" y1="416" x2="1238" y2="442" stroke="#444" stroke-width="1.5" marker-end="url(#arrow)"/>
  <rect x="1098" y="442" width="280" height="72" rx="4" fill="#eee" stroke="#666" stroke-width="1.2"/>
  <text x="1238" y="464" text-anchor="middle" font-size="11" font-weight="bold" fill="#222">ChromaDB  向量演化记忆反馈</text>
  <text x="1238" y="484" text-anchor="middle" font-size="9" fill="#555">score=5（有效）/ score=1（无效）</text>
  <text x="1238" y="502" text-anchor="middle" font-size="8" fill="#888">→ 反馈至阶段 2 Agent-2</text>

  <path d="M 1098 478 Q 980 478 980 350 Q 980 200 558 200" fill="none" stroke="#888" stroke-width="2" stroke-dasharray="8,5" marker-end="url(#arrow-feedback)"/>
  <rect x="960" y="318" width="88" height="36" rx="3" fill="#f0f0f0" stroke="#999" stroke-width="1"/>
  <text x="1004" y="334" text-anchor="middle" font-size="8" font-weight="bold" fill="#666">演化记忆</text>
  <text x="1004" y="346" text-anchor="middle" font-size="8" fill="#666">反馈闭环</text>

  <rect x="1118" y="618" width="240" height="68" rx="4" fill="#bbb" stroke="#333" stroke-width="1.5"/>
  <text x="1238" y="642" text-anchor="middle" font-size="11" font-weight="bold" fill="#111">结构化材料性质数据库</text>
  <text x="1238" y="662" text-anchor="middle" font-size="9" fill="#333">材料标识 + 物性数值 + 测试条件 + 原文证据</text>

  <!-- 顶部总流程箭头 -->
  <line x1="440" y1="68" x2="518" y2="68" stroke="#333" stroke-width="2.5" marker-end="url(#arrow)"/>
  <line x1="938" y1="68" x2="1016" y2="68" stroke="#333" stroke-width="2.5" marker-end="url(#arrow)"/>
  <text x="479" y="62" text-anchor="middle" font-size="9" fill="#444">传递：Q, T</text>
  <text x="977" y="62" text-anchor="middle" font-size="9" fill="#444">传递：Raw_text, {fig_j}, T</text>

  <rect x="20" y="878" width="1440" height="32" rx="3" fill="#f0f0f0" stroke="#ccc" stroke-width="1"/>
  <text x="740" y="898" text-anchor="middle" font-size="9" fill="#555">
    粗实线箭头：阶段间主数据传递  |  虚线箭头：并行支路 / 反馈闭环  |  圆点：数据出口/入口锚点  |  灰度配色适用于期刊印刷
  </text>
</svg>'''

out = Path(__file__).with_name("auri_framework_diagram.svg")
out.write_text(SVG, encoding="utf-8")
print("Written:", out)
print("UTF-8 OK:", "通用材料" in out.read_text(encoding="utf-8"))
