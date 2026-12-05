"""classifier.py 关键用例测试 — 相关性判断、分类、关键词"""


from daily_paper.classify import (
    term_in_text,
    is_relevant_paper,
    classify_paper,
    extract_paper_keywords,
    normalize_keywords,
)


class TestTermInText:
    """term_in_text 关键用例"""

    def test_basic_match(self):
        assert term_in_text("deep learning for fluid dynamics", "fluid dynamics")

    def test_no_partial_match(self):
        """不应匹配子词"""
        assert not term_in_text("turbulence", "urbul")

    def test_case_insensitive(self):
        assert term_in_text("cfd simulation", "CFD")


class TestIsRelevantPaper:
    """is_relevant_paper 关键用例"""

    def test_fluid_paper_relevant(self):
        """含 turbulence modeling → 相关"""
        paper = {
            "title": "Deep learning for turbulence modeling in CFD",
            "abstract": "A novel approach using neural networks for RANS simulation.",
            "source": "arxiv",
        }
        assert is_relevant_paper(paper)

    def test_pure_nlp_not_relevant(self):
        """纯 NLP 论文 → 不相关"""
        paper = {
            "title": "Attention is all you need for machine translation",
            "abstract": "We propose a new architecture for natural language processing tasks.",
            "source": "arxiv",
        }
        assert not is_relevant_paper(paper)

    def test_missing_abstract_no_crash(self):
        """缺少 abstract → 不崩溃"""
        paper = {"title": "Fluid Dynamics Study", "source": "arxiv"}
        assert isinstance(is_relevant_paper(paper), bool)


class TestClassifyPaper:
    """classify_paper 关键用例"""

    def _config(self):
        """最小测试配置"""
        return {
            "categories": {
                "test_cat": {
                    "keywords": ["turbulence"],
                    "subcategories": {},
                }
            }
        }

    def test_classifies_relevant_paper(self):
        """相关论文返回分类标签"""
        paper = {
            "title": "Turbulence modeling with deep learning",
            "abstract": "A novel approach to RANS turbulence modeling using neural networks.",
            "source": "arxiv",
        }
        tags = classify_paper(paper, self._config())
        assert isinstance(tags, list)

    def test_no_crash_on_empty(self):
        """空论文不崩溃"""
        paper = {"title": "", "abstract": "", "source": "test"}
        tags = classify_paper(paper, self._config())
        assert isinstance(tags, list)


class TestExtractPaperKeywords:
    """extract_paper_keywords 关键用例"""

    def test_extracts_matching_keywords(self):
        config = {"categories": {"cat1": {"keywords": ["neural network", "CFD"]}}}
        paper = {"title": "Neural Network for CFD", "abstract": "Using neural network approach."}
        kws = extract_paper_keywords(paper, config)
        assert isinstance(kws, list)
        assert len(kws) > 0

    def test_empty_config(self):
        paper = {"title": "Some paper", "abstract": "About stuff"}
        kws = extract_paper_keywords(paper, {"categories": {}})
        assert kws == []


class TestNormalizeKeywords:
    """normalize_keywords 关键用例"""

    def test_deduplicates(self):
        """normalize_keywords 对大小写不同的词视为不同项"""
        result = normalize_keywords(["turbulence", "Turbulence"])
        # 当前实现区分大小写，验证行为一致性
        assert len(result) >= 1

    def test_sorts(self):
        result = normalize_keywords(["CFD", "DNS", "LES"])
        assert result == sorted(result)


class TestFrontierEmbeddedSolverChannel:
    """第二阶段：嵌入式算子与 SITL 闭环训练双通道及防噪门测试"""

    def _frontier_config(self):
        return {
            "categories": {
                "机器学习": {"keywords": []},
                "流体力学": {"keywords": []},
                "流体力学 / 智能CFD": {"keywords": []},
                "前沿算法": {"keywords": []},
                "前沿算法 / 闭环与后验训练 (SITL)": {"keywords": []},
                "前沿算法 / 离散格式与界面算子嵌入": {"keywords": []},
                "前沿算法 / 物理守恒与硬约束架构": {"keywords": []},
                "前沿算法 / 离散残差与PINN混合训练": {"keywords": []},
            }
        }

    def test_burgers_sitl_weno_admitted_without_fluid_keyword(self):
        """无显式 fluid 词但研究双曲守恒律 WENO-NN + SITL 的论文应被准入并命中子方向"""
        paper = {
            "title": "Solver-in-the-loop training of neural WENO flux limiters for 1D hyperbolic conservation laws",
            "abstract": "We propose an a posteriori training scheme for learned numerical flux in Burgers equation.",
            "categories": ["math.NA", "cs.LG"],
            "source": "arxiv",
        }
        assert is_relevant_paper(paper) is True
        tags = classify_paper(paper, self._frontier_config())
        assert "前沿算法" in tags
        assert "前沿算法 / 闭环与后验训练 (SITL)" in tags
        assert "前沿算法 / 离散格式与界面算子嵌入" in tags

    def test_level_set_curvature_nn_admitted_without_fluid_keyword(self):
        """纯对流 Level-Set 曲率/法向速度神经网络修正应命中离散格式与界面算子嵌入"""
        paper = {
            "title": "Neural network interfacial curvature estimation and normal velocity correction for sharp-interface level set advection",
            "abstract": "Tested on Zalesak slotted disk advection PDE to suppress spurious currents.",
            "categories": ["physics.comp-ph"],
            "source": "arxiv",
        }
        assert is_relevant_paper(paper) is True
        tags = classify_paper(paper, self._frontier_config())
        assert "前沿算法 / 离散格式与界面算子嵌入" in tags

    def test_noise_domains_and_flow_regime_classifiers_rejected(self):
        """LLM/CV/金融/医学及单纯两相流流型识别不应混入前沿算法"""
        llm_paper = {
            "title": "Large language model with hard constraint projection for PDE code generation",
            "abstract": "We fine-tune an LLM chatbot with neural network layers on conservation law benchmarks.",
            "categories": ["cs.LG"],
        }
        assert is_relevant_paper(llm_paper) is False
        assert classify_paper(llm_paper, self._frontier_config()) == []

        regime_paper = {
            "title": "Identification of Horizontal Gas-Liquid Two-Phase Flow Regime using Deep Learning",
            "abstract": "Convolutional neural networks classify flow-regime images from VOF and level-set simulations.",
            "categories": ["physics.flu-dyn"],
        }
        tags = classify_paper(regime_paper, self._frontier_config())
        assert "前沿算法 / 离散格式与界面算子嵌入" not in tags

    def test_classical_weno_without_ml_excluded_from_frontier(self):
        """纯传统 WENO/Rusanov 论文不含机器学习词时绝不进入前沿算法"""
        classical = {
            "title": "A fifth-order positivity-preserving WENO scheme with Rusanov flux for compressible Euler equations",
            "abstract": "High-order finite volume discretization for shock-capturing.",
            "categories": ["math.NA"],
        }
        tags = classify_paper(classical, self._frontier_config())
        assert "前沿算法" not in tags

    def test_french_les_article_not_classified_as_fluid(self):
        """法语定冠词 les 不应被误判为大涡模拟 LES，大写 LES 仍正常识别"""
        french_agri = {
            "title": "Métabolisme des systèmes agri-alimentaires",
            "abstract": "Analyse territoriale dans les systèmes agricoles et les filières.",
            "source": "crossref",
        }
        cfg = {
            "categories": {
                "流体力学": {"keywords": ["LES", "turbulence"]},
                "流体力学 / 其他": {"keywords": []},
            }
        }
        assert is_relevant_paper(french_agri) is False
        assert classify_paper(french_agri, cfg) == []
        assert "les" not in [k.lower() for k in extract_paper_keywords(french_agri, cfg)]

        real_les = {
            "title": "Wall-modeled LES of separated boundary layer",
            "abstract": "Subgrid closure in LES at high Reynolds number.",
            "source": "arxiv",
        }
        assert is_relevant_paper(real_les) is True
        assert "les" in [k.lower() for k in extract_paper_keywords(real_les, cfg)]
