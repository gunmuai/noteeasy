# NoteEasy 笔记数据结构与反冗余写作规范（`note_payload.json`）

`scripts/render_notes.py` 接收一份 UTF-8 编码的 JSON 文件，同步渲染出原生可编辑的 `.docx` 与印刷级矢量 `.pdf`。

---

## 1. 反冗余高密度写作四条铁律

1. **拒绝四重奏复读**：严禁出现“导读总结一遍 → 正文讲一遍 → 每节小结抄一遍 → 文末速记表再抄一遍”。整份文档遵循 **「考前知识脉络（骨架） → 核心考点精讲（血肉+高清图） → 考前快速自测（检验）」** 的极简三段式。
2. **考前知识脉络只做“骨架串联”**：`knowledge_map` 用于考前 1 分钟扫清“这节课讲了哪几块、它们之间是什么推导/因果关系”，控制在 3~5 个一级节点、每节点 1~3 条短句，确保半页内完整呈现。
3. **配图宁缺毋滥**：只保留包含**公式推导、架构图、代码对比、核心表格、实验波形**的高清关键帧（每节 0~2 张）。讲师纯人像、纯标题封面页（如仅写着“第三章”三个大字）、模糊转场帧一律丢弃。
4. **色块克制原则**：`callout`（`exam_focus` / `pitfall` / `tip`）每节最多 1 个，全篇控制在 2~5 个真正点穴的位置，避免满篇花花绿绿导致重点失焦。

---

## 2. 完整 JSON Schema 示例

行内文本（`points`、`knowledge_map`、`table`、`callout.text`、`quiz`）均原生支持三种行内富文本标记：
- 加粗：`**核心概念**`
- 行内代码：`` `O(n log n)` ``
- 行内数学公式：`$f'(x_0) = 0$`（PDF 通道自动离线渲染上下标、分式线与根号；Word 通道自动转为清晰数学符号排版）

```json
{
  "title": "高等数学：泰勒公式与麦克劳林展开精讲",
  "subtitle": "期末核心考点与求极限避坑指南",
  "meta": {
    "subject_tag": "高等数学 · 一元函数微分学",
    "platform": "Bilibili",
    "speaker": "宋浩老师",
    "duration": "48:20",
    "source_url": "https://www.bilibili.com/video/BV1Eb411u7Fw?p=28",
    "date": "2026-12-27"
  },
  "knowledge_map": [
    {
      "node": "核心思想：用 n 次多项式在 x₀ 邻域逼近复杂可导函数",
      "children": [
        "匹配条件：函数值与 1~n 阶导数值在 x₀ 处完全相等 ⇒ 系数 aₖ = f⁽ᵏ⁾(x₀) / k!",
        "余项分工：佩亚诺余项 o((x-x₀)ⁿ) 算局部极限；拉格朗日余项算区间误差与不等式证明"
      ]
    },
    {
      "node": "五大必背麦克劳林展开（x → 0）与展开阶数对齐法则",
      "children": [
        "基础组：eˣ、sin x（奇次交替）、cos x（偶次交替）",
        "对数与幂组：ln(1+x)、(1+x)^α —— 加减法求极限必须展开至分母同阶"
      ]
    }
  ],
  "sections": [
    {
      "title": "一、泰勒多项式的构造与两类余项选型",
      "timestamp_sec": 255,
      "timestamp_label": "04:15",
      "points": [
        "**高阶切线视角**：一阶近似即线性微分，引入高阶导数匹配后得到唯一逼近多项式 $P_n(x)$。",
        "**佩亚诺余项（定性）**：仅需 $f(x)$ 在 $x_0$ 处存在 $n$ 阶导数，专用于 **$0/0$ 型极限与极值高阶判别**。",
        "**拉格朗日余项（定量）**：要求区间内存在 $n+1$ 阶导数，可视为拉格朗日中值定理的高阶推广。"
      ],
      "formulas": [
        "f(x) = \\sum_{k=0}^{n} \\frac{f^{(k)}(x_0)}{k!}(x - x_0)^k + \\frac{f^{(n+1)}(\\xi)}{(n+1)!}(x - x_0)^{n+1}"
      ],
      "table": {
        "headers": ["余项类型", "数学记号", "条件强弱", "期末高频题型"],
        "rows": [
          ["佩亚诺余项", "$o((x - x_0)^n)$", "仅需点 $x_0$ 处 $n$ 阶可导", "含加减抵消的未定式求极限"],
          ["拉格朗日余项", "$\\frac{f^{(n+1)}(\\xi)}{(n+1)!}(x-x_0)^{n+1}$", "邻域内 $n+1$ 阶可导", "中值定理证明题、近似估值误差界"]
        ]
      },
      "frames": [
        {
          "image_path": "frames/frame_01_00255s.jpg",
          "caption": "图 1：泰勒多项式系数推导与两类余项适用边界对比",
          "timestamp_label": "04:15"
        }
      ],
      "callout": {
        "kind": "pitfall",
        "title": "易错警示",
        "text": "加减法相消求极限时，切忌直接用等价无穷小替换！必须按**上下同阶原则**把分子展开到与分母幂次一致（或首个非零项出现为止）。"
      }
    }
  ],
  "quiz": [
    {
      "question": "计算极限 $\\lim_{x \\to 0} \\frac{e^x - 1 - x - \\frac{1}{2}x^2}{x - \\sin x}$",
      "answer": "等于 $1$。分母 $x - (x - \\frac{x^3}{6} + o(x^3)) = \\frac{x^3}{6} + o(x^3)$ 为 3 阶；故分子 $e^x$ 亦展开至 3 阶得 $\\frac{x^3}{6} + o(x^3)$，比值为 $1$。"
    }
  ]
}
```

---

## 3. 字段速查表

| 字段路径 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `title` | `string` | 是 | 笔记主标题 |
| `subtitle` | `string` | 否 | 一句话副标题（点明课程章节或备考侧重） |
| `meta` | `object` | 否 | `subject_tag`、`platform`、`speaker`、`duration`、`source_url`、`date` |
| `knowledge_map` | `array` | 是 | `[{"node": "一级主线", "children": ["子脉络1", "子脉络2"]}]` |
| `sections[].title` | `string` | 是 | 考点章节标题（建议带 `一、`、`二、` 序号） |
| `sections[].timestamp_sec` | `number` | 否 | 章节起始秒数；配合 `meta.source_url` 自动生成点击回跳原片的超链接 |
| `sections[].points` | `array<string>` | 是 | 核心干货条目列表 |
| `sections[].formulas` | `array<string>` | 否 | 独立居中展示的核心 LaTeX 公式（无需外层 `$$`） |
| `sections[].code_blocks` | `array<object>` | 否 | `[{"language": "python", "code": "..."}]`（编程/算法课使用） |
| `sections[].table` | `object` | 否 | `{"headers": [...], "rows": [[...]]}`，自动渲染为标准学术三线表 |
| `sections[].frames` | `array<object>` | 否 | `[{"image_path": "相对或绝对路径", "caption": "图注", "timestamp_label": "04:15"}]` |
| `sections[].callout` | `object` | 否 | `{"kind": "exam_focus" \| "pitfall" \| "tip", "title": "可选标题", "text": "内容"}` |
| `quiz` | `array<object>` | 否 | `[{"question": "题目", "answer": "简明答案与关键步骤"}]` |
