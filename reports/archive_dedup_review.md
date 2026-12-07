# DailyPaper 历史文献去重与复核清单

## 一、本次自动处理汇总

- **自动合并组数（满足高置信门槛并写入 `previous_ids`）**：**0 组**（吸收冗余记录 **0 条**）
- **保留待人工复核组数（未自动合并）**：**14 组**
- **剔除历史遗留非流体噪声记录**：**2 条**

> 自动合并门槛：`arxiv_id` 相同或标题相似度 `>= 0.94`（排除 Comment/Reply/Discussion），且作者至少一个姓氏重合（单作者首字母不冲突），且双方发表年份已知、相差不超过 2 年，且组内最多只有 1 个正式出版商 DOI（预印本/SSRN/Preprints.org/Research Square/bioRxiv/ChemRxiv/Authorea/Zenodo/Figshare 让位于正式期刊 DOI；若存在两个不同正式会议/期刊 DOI 则归入下方复核清单）。

## 二、已剔除的非相关噪声记录（`is_relevant_paper == False`）

| 月份 | ID / DOI | 来源 | 期刊/会议 | 标题 |
|---|---|---|---|---|
| `2026-11` | `10.26118/2782-4586-2026-242-269` | `semantic_scholar` | Journal of Monetary Economics and Management | Institutional factor modeling of investment attractiveness of a high-tech corporate ecosystem in the context of hybrid regulation and geo-economic turbulence: polycausal analysis, machine learning and probabilistic forecasting |
| `2026-11` | `10.26118/2782-4586-2026-10-34` | `semantic_scholar` | Journal of Monetary Economics and Management | Development of a comprehensive methodology for assessing the investment attractiveness of high-tech companies in the e-commerce sector based on factor analysis and mathematical modeling |

## 三、待人工复核的同标题 / 跨版本候选组（未做自动合并）

### 1. Efficient three-dimensional variational data assimilation of multi-plane PIV data
- **匹配维度**：`arxiv_id+title` | **拦截原因**：`year_gap_gt_2 (2020..2026)`

| 月份 | 来源 | ID | DOI | arXiv | 发表日期 | 期刊/会议 | 作者 |
|---|---|---|---|---|---|---|---|
| `2020-03` | `openalex` | `oa-W7202230515` | `10.1016/b978-0-12-820950-9.00008-8` | `2608.07469` | `2020-03-06` | arXiv (Cornell University) | Uttam Cadambi Padmanaban, Samaresh Midya, Ping H |
| `2026-08` | `arxiv` | `2608.07469v1` | `-` | `2608.07469` | `2026-08-07` | - | Uttam Cadambi Padmanaban, Samaresh Midya, Ping H |

### 2. Introduction to Computational Fluid Dynamics
- **匹配维度**：`title` | **拦截原因**：`multiple_distinct_formal_dois (['10.1007/978-3-030-72884-7', '10.1201/9781003663171-1', '10.5860/choice.43-4683'])`

| 月份 | 来源 | ID | DOI | arXiv | 发表日期 | 期刊/会议 | 作者 |
|---|---|---|---|---|---|---|---|
| `2022-01` | `crossref` | `10.1007/978-3-030-72884-7` | `10.1007/978-3-030-72884-7` | `-` | `2022-01-31` | - | Atul Sharma |
| `2023-01` | `semantic_scholar` | `10.5860/choice.43-4683` | `10.5860/choice.43-4683` | `-` | `2023-01-01` | essentials | Karim Ghaib |
| `2026-01` | `crossref` | `10.1201/9781003663171-1` | `10.1201/9781003663171-1` | `-` | `2026-01-08` | Computational Fluid Dynamics | Naseem Uddin |

### 3. Qualification of ANSI/HPS N13.1-2011 Mixing Criteria by Computational Fluid Dynamics Modeling for the 3430 Building Fan Addition and Increased Ventilation Capacity
- **匹配维度**：`title` | **拦截原因**：`multiple_distinct_formal_dois (['10.2172/1989685', '10.2172/1989690'])`

| 月份 | 来源 | ID | DOI | arXiv | 发表日期 | 期刊/会议 | 作者 |
|---|---|---|---|---|---|---|---|
| `2022-01` | `crossref` | `10.2172/1989685` | `10.2172/1989685` | `-` | `2022-01-01` | - | Sarah Suffield, John Barnett, Steven Gourley |
| `2022-04` | `crossref` | `10.2172/1989690` | `10.2172/1989690` | `-` | `2022-04-01` | - | Sarah Suffield, John Barnett, Steven Gourley |

### 4. Computational Fluid Dynamics for the Prediction of Endograft Thrombosis in the Superficial Femoral Artery
- **匹配维度**：`title` | **拦截原因**：`multiple_distinct_formal_dois (['10.1016/j.jvs.2023.01.114', '10.1177/15266028221091890'])`

| 月份 | 来源 | ID | DOI | arXiv | 发表日期 | 期刊/会议 | 作者 |
|---|---|---|---|---|---|---|---|
| `2022-04` | `crossref` | `10.1177/15266028221091890` | `10.1177/15266028221091890` | `-` | `2022-04-25` | Journal of Endovascular Therapy | Lennart van de Velde, Erik Groot Jebbink, Rob Ha |
| `2023-04` | `crossref` | `10.1016/j.jvs.2023.01.114` | `10.1016/j.jvs.2023.01.114` | `-` | `2023-04-01` | Journal of Vascular Surgery | Lennart van de Velde, Erik Groot Jebbink, Rob Ha |

### 5. PREDICTING AEROSOL DISEASE TRANSMISSION RISK WITH REYNOLDS-AVERAGED NAVIER-STOKES (RANS) AND DEEP LEARNING
- **匹配维度**：`title` | **拦截原因**：`multiple_distinct_formal_dois (['10.29172/07d61576-c924-4d92-9a86-7806f78a518f', '10.4314/swj.v21i3.61'])`

| 月份 | 来源 | ID | DOI | arXiv | 发表日期 | 期刊/会议 | 作者 |
|---|---|---|---|---|---|---|---|
| `2022-05` | `openalex` | `oa-W7221239463` | `10.29172/07d61576-c924-4d92-9a86-7806f78a518f` | `-` | `2022-05-20` | Science World Journal | Joseph Kpop Moses, Nicodemus Kure, Micah Sunom,  |
| `2026-unk` | `semantic_scholar` | `10.4314/swj.v21i3.61` | `10.4314/swj.v21i3.61` | `-` | `2026` | The Scientific World Journal | Joseph Moses, N. Kure, Micah Sunom, Onwubuoya Cl |

### 6. Virtual Process for Evaluating the Influence of Real Combined Module Variations on the Overall Performance of an Aircraft Engine
- **匹配维度**：`title` | **拦截原因**：`multiple_distinct_formal_dois (['10.33737/gpps22-tc-89', '10.33737/jgpps/160055'])`

| 月份 | 来源 | ID | DOI | arXiv | 发表日期 | 期刊/会议 | 作者 |
|---|---|---|---|---|---|---|---|
| `2022-09` | `openalex` | `10.33737/gpps22-tc-89` | `10.33737/gpps22-tc-89` | `-` | `2022-09-14` | Proceedings | Jan Goeing, Hendrik Seehausen, Lennart Stania, N |
| `2023-03` | `openalex` | `10.33737/jgpps/160055` | `10.33737/jgpps/160055` | `-` | `2023-03-13` | Journal of the Global Power and Propulsion | Jan Goeing, Hendrik Seehausen, Lennart Stania, N |

### 7. Variational Quantum Algorithms for Computational Fluid Dynamics
- **匹配维度**：`title` | **拦截原因**：`year_gap_gt_2 (2022..2025)`

| 月份 | 来源 | ID | DOI | arXiv | 发表日期 | 期刊/会议 | 作者 |
|---|---|---|---|---|---|---|---|
| `2022-09` | `openalex` | `10.48550/arxiv.2209.04915` | `10.48550/arxiv.2209.04915` | `2209.04915` | `2022-09-11` | arXiv (Cornell University) | Dieter Jaksch, Peyman Givi, Andrew J. Daley, Tho |
| `2025-05` | `crossref` | `10.52843/cassyni.qx2xbp` | `10.52843/cassyni.qx2xbp` | `-` | `2025-05-21` | AIAA Journal | Dieter Jaksch, Peyman Givi, Andrew J. Daley, Tho |

### 8. Computational Fluid Dynamics
- **匹配维度**：`title` | **拦截原因**：`multiple_distinct_formal_dois (['10.1002/14356007.i07_i01.pub2', '10.1002/9781394343300.ch6', '10.1016/b978-0-12-824022-9.00049-8', '10.1201/9781003049272-12', '10.1201/9781003337898-8', '10.47577/book13792'])`

| 月份 | 来源 | ID | DOI | arXiv | 发表日期 | 期刊/会议 | 作者 |
|---|---|---|---|---|---|---|---|
| `2022-09` | `crossref` | `10.1201/9781003337898-8` | `10.1201/9781003337898-8` | `-` | `2022-09-01` | Dew Water | Daniel Beysens |
| `2023-01` | `crossref` | `10.1016/b978-0-12-824022-9.00049-8` | `10.1016/b978-0-12-824022-9.00049-8` | `-` | `2023-01-19` | Microfluidics | Bastian E. Rapp |
| `2023-03` | `crossref` | `10.1002/14356007.i07_i01.pub2` | `10.1002/14356007.i07_i01.pub2` | `-` | `2023-03-23` | Ullmann's Encyclopedia of Industrial Chemi | Anja R. Paschedag |
| `2023-03` | `crossref` | `10.1201/9781003049272-12` | `10.1201/9781003049272-12` | `-` | `2023-03-22` | Design and Analysis of Thermal Systems | Malay Kumar Das, Pradipta K. Panigrahi |
| `2026-05` | `crossref` | `10.1002/9781394343300.ch6` | `10.1002/9781394343300.ch6` | `-` | `2026-05-01` | Rotating Disc Cavity Flow and Heat Transfe | Naseem Uddin |
| `2026-08` | `crossref` | `10.47577/book13792` | `10.47577/book13792` | `-` | `2026-08-12` | Technium Books | Jaikishor Mavai |

### 9. Development of Machine-Learnt Turbulence Closures for Wake Mixing Predictions in Low-Pressure Turbines
- **匹配维度**：`title` | **拦截原因**：`multiple_distinct_formal_dois (['10.1115/1.4066919', '10.1115/gt2022-82531'])`

| 月份 | 来源 | ID | DOI | arXiv | 发表日期 | 期刊/会议 | 作者 |
|---|---|---|---|---|---|---|---|
| `2022-10` | `openalex` | `10.1115/gt2022-82531` | `10.1115/gt2022-82531` | `-` | `2022-10-28` | Volume 10C: Turbomachinery — Design Method | Yuri Frey Marioni, Paolo Adami, Raul Vázquez Día |
| `2024-10` | `semantic_scholar` | `10.1115/1.4066919` | `10.1115/1.4066919` | `-` | `2024-10-17` | Journal of turbomachinery | Yuri Frey Marioni, Paolo Adami, Raul Vázquez Día |

### 10. Discussion of “Some Insights on Flow over Sharp-Crested Weirs Using Computational Fluid Dynamics: Implications for Enhanced Flow Measurement”
- **匹配维度**：`title` | **拦截原因**：`comment_or_discussion_title`

| 月份 | 来源 | ID | DOI | arXiv | 发表日期 | 期刊/会议 | 作者 |
|---|---|---|---|---|---|---|---|
| `2023-04` | `crossref` | `10.1061/jidedh.ireng-10027` | `10.1061/jidedh.ireng-10027` | `-` | `2023-04-01` | Journal of Irrigation and Drainage Enginee | Li Yao, Sha Shi, Hao Chen, Arniza Fitri |
| `2023-04` | `crossref` | `10.1061/jidedh.ireng-9986` | `10.1061/jidedh.ireng-9986` | `-` | `2023-04-01` | Journal of Irrigation and Drainage Enginee | Xiaoming Zhu, Jing Si |

### 11. Data-Driven Transient Growth Analysis
- **匹配维度**：`title` | **拦截原因**：`disjoint_authors (['frame', 'kai'] vs ['mao', 'wang'])`

| 月份 | 来源 | ID | DOI | arXiv | 发表日期 | 期刊/会议 | 作者 |
|---|---|---|---|---|---|---|---|
| `2025-07` | `arxiv` | `2507.02525v1` | `-` | `2507.02525` | `2025-07-03` | - | Zhicheng Kai, Peter Frame, Aaron Towne |
| `2025-09` | `arxiv` | `2509.18974v1` | `-` | `2509.18974` | `2025-09-23` | - | Yin Wang, Xuerui Mao |

### 12. Computational Fluid Dynamics Techniques
- **匹配维度**：`title` | **拦截原因**：`multiple_distinct_formal_dois (['10.1201/9781003664345-3', '10.1201/9781003760528'])`

| 月份 | 来源 | ID | DOI | arXiv | 发表日期 | 期刊/会议 | 作者 |
|---|---|---|---|---|---|---|---|
| `2026-02` | `crossref` | `10.1201/9781003760528` | `10.1201/9781003760528` | `-` | `2026-02-20` | - | W.G. Habashi, M.M Hafez |
| `2026-09` | `crossref` | `10.1201/9781003664345-3` | `10.1201/9781003664345-3` | `-` | `2026-09-11` | Mathematical Modeling and Simulation of Co | Basit Rahman, Sahin Ahmed |

### 13. Online learning of subgrid-scale models for quasi-geostrophic turbulence in planetary interiors
- **匹配维度**：`title` | **拦截原因**：`multiple_distinct_formal_dois (['10.1103/lcd6-p52d', '10.5194/egusphere-egu26-4279'])`

| 月份 | 来源 | ID | DOI | arXiv | 发表日期 | 期刊/会议 | 作者 |
|---|---|---|---|---|---|---|---|
| `2026-03` | `crossref` | `10.5194/egusphere-egu26-4279` | `10.5194/egusphere-egu26-4279` | `-` | `2026-03-13` | EGU General Assembly Conference Abstracts | Alexandre Fournier, Hugo Frezat, Thomas Gastine |
| `2026-09` | `semantic_scholar` | `10.1103/lcd6-p52d` | `10.1103/lcd6-p52d` | `2511.14581` | `2026-09-21` | Physical Review Fluids | Anonymous |

### 14. Fundamentals of Fluid Dynamics
- **匹配维度**：`title` | **拦截原因**：`multiple_distinct_formal_dois (['10.1016/b978-0-443-44330-5.00006-2', '10.1201/9781003664345-1'])`

| 月份 | 来源 | ID | DOI | arXiv | 发表日期 | 期刊/会议 | 作者 |
|---|---|---|---|---|---|---|---|
| `2026-09` | `crossref` | `10.1201/9781003664345-1` | `10.1201/9781003664345-1` | `-` | `2026-09-11` | Mathematical Modeling and Simulation of Co | Atul Kumar Shukla, Mukesh Kumar Awasthi, Dhananj |
| `2027-unk` | `crossref` | `10.1016/b978-0-443-44330-5.00006-2` | `10.1016/b978-0-443-44330-5.00006-2` | `-` | `2027` | Slosh Dynamics | Musaddiq Al Ali |
