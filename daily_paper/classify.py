"""
论文分类模块：从 fetch_papers.py 提取的分类常量与函数。

包含：
- 分类相关常量（FLUID_RELATED_TAGS, FLUID_RELATED_TERMS, ...）
- 术语匹配与子域评分函数
- 论文分类、关键词提取、规范化函数
"""

import functools
import hashlib
import json
import logging
import os
import re
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# ═══════════════════════════════════════════════════════════
#  分类常量
# ═══════════════════════════════════════════════════════════

FLUID_RELATED_TAGS = {
    "多相流",
    "空气动力学",
    "智能流体力学",
    "流体力学",
    "CFD与机器学习交叉",
}

FLUID_RELATED_TERMS = [
    "cfd",
    "computational fluid dynamics",
    "fluid dynamics",
    "fluid mechanics",
    "flow simulation",
    "flow field",
    "flow modeling",
    "flow computation",
    "turbulence",
    "rans",
    "les",
    "large eddy simulation",
    "large-eddy simulation",
    "dns",
    "multiphase flow",
    "two-phase flow",
    "compressible flow",
    "boundary layer",
    "boiling",
    "pool boiling",
    "film boiling",
    "rising bubble",
    "bubble dynamics",
    "volume of fluid",
    "沸腾",
    "aerodynamics",
    "aerodynamic",
    "hypersonic",
    "supersonic",
    "hydrodynamics",
    "hydrodynamic",
    "cavitation",
    "vortex-induced",
    "airfoil",
    "navier-stokes",
    "navier–stokes",
    "écoulement",
    "écoulements",
    "mécanique des fluides",
    "aérodynamique",
    "aérodynamiques",
    "lattice boltzmann",
    "finite volume",
    "porous media",
    "blood flow",
    "heat transfer",
    "combustion",
    "wind turbine",
    "precipitation",
    "reacting flow",
    # 中文术语 — 让知网/万方等中文源的论文能通过相关性过滤
    "计算流体力学",
    "流体力学",
    "流体动力学",
    "流场",
    "流动机理",
    "流动控制",
    "流动数值",
    "湍流",
    "雷诺平均",
    "大涡模拟",
    "直接数值模拟",
    "多相流",
    "两相流",
    "空气动力学",
    "气动",
    "翼型",
    "纳维斯托克斯",
    "navier-stokes方程",
    "格子玻尔兹曼",
    "有限体积",
    "数值模拟",
    "多孔介质",
    "血流",
    "传热",
    "燃烧",
    "风力机",
    "风机",
    "降水",
    "反应流",
    "水动力",
    "空化",
    "涡激振动",
    "高超声速",
    "超声速",
    "边界层",
    "尾流",
    "绕流",
]

FLUID_RELATED_CATEGORIES = {
    "physics.flu-dyn",
    "physics.ao-ph",
}


SUBDOMAIN_RULES = {
    # ===== 智能CFD 子分类（方法优先，ML 论文归入此类） =====

    "流体力学 / 智能CFD / 代理模型与算子学习": {
        "strong": [
            "surrogate model", "surrogate modelling", "surrogate modeling",
            "neural operator", "fourier neural operator", "fno", "deeponet",
            "operator learning", "emulator", "proxy model", "flow field prediction",
            "reduced-order", "reduced order", "rom", "pod", "autoencoder",
            "koopman", "data-driven solver", "end-to-end solver",
            "graph neural network", "gnn", "latent space",
            "field prediction", "flow prediction",
            "reduced-complexity", "variational autoencoder", "cvae",
            "transfer learning", "foundation model",
            # 中文术语
            "代理模型", "代理预测", "降阶模型", "降维模型",
            "本征正交分解", "算子学习", "神经算子",
            "傅里叶神经算子", "koopman算子",
            "数据驱动代理", "流场预测",
        ],
        "context": [
            "navier-stokes", "computational fluid dynamics", "cfd",
            "parametric flow", "fluid simulation", "flow simulation",
            "pde solver", "neural network", "deep learning",
            "machine learning", "data-driven", "flow field",
            "spatiotemporal", "flow data",
        ],
        "negative": [
            "language model", "large language model", "recommendation",
            "protein", "molecular", "medical image",
        ],
    },

    "流体力学 / 智能CFD / 湍流建模与闭合": {
        "strong": [
            "turbulence modeling", "turbulence modelling", "turbulent closure",
            "rans closure", "reynolds stress", "eddy viscosity", "les subgrid",
            "subgrid-scale", "sgs model", "wall model", "data-driven turbulence",
            "closure model", "subgrid stress", "turbulence scheme",
            "closure for rans", "subgrid parametrization",
            # 中文术语
            "湍流闭合", "湍流闭合模型", "湍流模型",
            "雷诺应力", "涡黏性", "涡粘性",
            "亚网格", "亚格子", "壁面模型",
            "数据驱动湍流", "湍流模拟", "湍流建模",
        ],
        "context": [
            "rans", "les", "dns", "turbulent flow", "boundary layer",
            "machine learning", "data-driven", "neural network", "deep learning",
            "cfd", "navier-stokes",
        ],
        "negative": ["language model", "social network"],
    },

    "流体力学 / 智能CFD / 数值方法增强": {
        "strong": [
            "learned numerical scheme", "neural numerical method", "learned discretization",
            "learned flux", "flux limiter", "weno", "differentiable solver",
            "neural solver", "solver-in-the-loop", "stabilization",
            "numerical viscosity", "closure coefficient",
            # 中文术语
            "数值通量", "通量限制器", "可微求解器",
            "神经求解器", "数值粘性",
            "数值格式", "离散格式", "数值离散",
        ],
        "context": [
            "conservation law", "pde", "navier-stokes", "cfd", "shock", "mesh",
            "finite volume", "finite difference",
            "machine learning", "data-driven", "neural network", "deep learning",
        ],
        "negative": ["image classification", "language model"],
    },

    "流体力学 / 智能CFD / 加速求解与超分辨": {
        "strong": [
            "accelerated simulation", "fast cfd", "speedup", "efficient solver",
            "coarse grid", "coarse-grid", "super-resolution", "high-resolution reconstruction",
            "downscaling", "multigrid", "real-time simulation", "flow matching",
            # 中文术语
            "加速求解", "快速计算", "超分辨", "超分辨率",
            "粗网格", "多重网格", "实时仿真", "实时模拟",
            "降尺度", "流场超分辨",
        ],
        "context": [
            "cfd", "flow simulation", "navier-stokes", "fluid simulation", "solver",
            "machine learning", "data-driven", "neural network", "deep learning",
        ],
        "negative": ["video super-resolution", "image super-resolution"],
    },

    "流体力学 / 智能CFD / 物理信息神经网络": {
        "strong": [
            "physics-informed neural network", "pinn", "physics-informed",
            "physics-guided neural", "physics-constrained neural",
            "hard constraint projection", "variational pinn", "cpinn",
            "physics-embedded", "physics-encoded",
            "physics-informed machine learning", "residual-guided",
            "cusp-capturing", "interface-gated", "fv-pinn",
            "finite-volume physics-informed", "optimizing a discrete loss",
            "odil", "video-conditioned physics-informed",
            # 中文术语
            "物理信息神经网络", "物理约束神经网络",
            "物理引导神经网络", "物理嵌入",
            "pinn方程", "pinn求解",
        ],
        "context": [
            "navier-stokes", "cfd", "pde", "fluid", "flow",
            "neural network", "deep learning",
            "machine learning", "data-driven", "flow field",
            "multiphase", "two-phase", "bubble", "droplet",
            "boiling", "phase change", "heat transfer", "mass transfer",
            "interface", "level set", "vof", "phase field",
        ],
        "negative": ["image classification", "materials design"],
    },

    "流体力学 / 智能CFD / 流场重建与数据驱动": {
        "strong": [
            "flow field reconstruction", "uncertainty quantification",
            "data assimilation", "sparse sensor", "sparse measurement",
            "inverse problem", "state estimation", "flow estimation",
            "neural kalman", "ensemble kalman", "sensor placement",
            "field reconstruction", "probabilistic prediction",
            "sparse data", "diffusion model for flow",
            # 中文术语
            "流场重建", "流场重构", "流场反演",
            "不确定性量化", "数据同化",
            "稀疏传感", "稀疏测量", "反问题",
            "状态估计", "流场估计",
            "卡尔曼", "概率预测",
            "扩散模型",
        ],
        "context": [
            "navier-stokes", "cfd", "fluid", "flow", "pde",
            "neural network", "machine learning",
            "data-driven", "deep learning", "flow field", "spatiotemporal",
        ],
        "negative": ["image reconstruction", "video generation", "video classification", "human action"],
    },

    "流体力学 / 智能CFD / 流动控制与强化学习": {
        "strong": [
            "flow control", "active flow control", "reinforcement learning",
            "deep reinforcement learning", "drl",
            "closed-loop control", "optimal control", "active control",
            "drag reduction control",
            # 中文术语
            "流动控制", "主动流动控制", "主动控制",
            "强化学习", "深度强化学习",
            "闭环控制", "最优控制",
            "减阻控制", "减阻",
        ],
        "context": [
            "navier-stokes", "cfd", "fluid", "flow", "turbulent",
            "wake", "boundary layer",
            "machine learning", "data-driven", "neural network", "deep learning",
        ],
        "negative": ["robot", "autonomous driving", "game"],
    },

    # ===== 领域方向（纯传统/非ML论文，ML论文被 negative 排除） =====

    "流体力学 / 气动优化设计": {
        "strong": [
            "aerodynamic optimization", "aerodynamic design optimization",
            "airfoil optimization", "wing optimization", "shape optimization",
            "inverse design", "drag reduction", "lift enhancement",
            "topology optimization", "adjoint optimization", "design optimization",
            # 中文术语
            "气动优化", "气动外形优化", "气动设计优化",
            "翼型优化", "机翼优化", "形状优化",
            "反设计", "拓扑优化", "伴随优化",
            "气动减阻", "增升",
        ],
        "context": ["airfoil", "wing", "aerodynamics", "drag", "lift", "uav", "aircraft",
                    "翼型", "机翼", "气动", "减阻", "飞行器"],
        "negative": [
            "building design", "chip design",
            "machine learning", "neural network", "deep learning",
        ],
    },

    "流体力学 / 湍流与流动机理": {
        "strong": [
            "turbulence", "turbulent flow", "isotropic turbulence",
            "convective turbulence", "vortex", "vortices",
            "boundary-layer flow", "flow instability",
            "linear amplification", "resolvent analysis",
            "jet flow", "shear flow", "wake flow", "mixing layer",
            # 中文术语
            "湍流机理", "湍流结构", "各向同性湍流",
            "涡旋", "旋涡", "涡结构",
            "边界层流动", "流动不稳定性",
            "射流", "剪切流", "尾流", "混合层",
            "流动机理",
        ],
        "context": ["flow", "fluid", "navier-stokes", "physics.flu-dyn",
                    "流动", "流体", "边界层"],
        "negative": [
            "language model", "transformer", "photonic", "crystal", "materials design",
            "machine learning", "neural network", "deep learning",
        ],
    },

    "流体力学 / 多相流理论": {
        "strong": [
            "multiphase flow", "multiphase flows", "two-phase flow", "two-phase flows",
            "phase separation", "phase field", "interface capturing", "interface tracking",
            "vof", "level set", "lattice boltzmann", "sph", "dem",
            "cavitation", "boiling", "droplet", "bubble", "spray",
            # 中文术语
            "多相流", "两相流",
            "相分离", "相场", "界面捕获", "界面追踪", "界面跟踪",
            "level set方法", "水平集",
            "格子玻尔兹曼", "空化", "空蚀",
            "沸腾", "液滴", "气泡", "雾化",
        ],
        "context": ["fluid", "flow", "navier-stokes", "cfd", "流体", "流动"],
        "negative": [
            "semantic segmentation",
            "machine learning", "neural network", "deep learning",
        ],
    },

    "流体力学 / 空气动力学理论": {
        "strong": [
            "aerodynamics", "airfoil", "wing aerodynamics", "uav aerodynamics",
            "aircraft aerodynamics", "compressible flow", "hypersonic flow",
            "shock wave", "boundary layer", "aeroelasticity",
            "fluid-structure interaction", "fsi",
            # 中文术语
            "空气动力学", "翼型", "机翼气动",
            "无人机气动", "飞行器气动",
            "可压缩流", "高超声速", "高超音速",
            "激波", "气动弹性",
            "流固耦合",
        ],
        "context": ["flow", "fluid", "cfd", "navier-stokes", "流动", "流体"],
        "negative": [
            "wireless", "network traffic",
            "machine learning", "neural network", "deep learning",
        ],
    },

    "流体力学 / 环境与地球物理流体": {
        "strong": [
            "weather forecasting", "climate", "precipitation",
            "atmospheric flow", "ocean flow", "ocean circulation",
            "sea ice", "geophysical flow", "environmental fluid",
            "coastal hydrodynamics", "storm", "convective-scale",
            "seasonal forecast", "atmospheric dynamics",
            # 中文术语
            "天气预报", "气候", "降水",
            "大气流动", "海洋流动", "海洋环流",
            "海冰", "地球物理流体", "环境流体",
            "海岸水动力", "风暴", "大气动力学",
        ],
        "context": ["fluid", "flow", "simulation", "navier-stokes", "cfd", "流体", "流动"],
        "negative": [
            "semiconductor", "electronics", "market",
            "machine learning", "neural network", "deep learning",
        ],
    },

    "流体力学 / 生物与医学流体": {
        "strong": [
            "blood flow", "cardiovascular", "aneurysm", "aortic",
            "biomedical flow", "cilia", "cilium", "ciliary",
            "microfluidic", "biolocomotion", "respiratory flow",
            "hemodynamics", "ventricular flow",
            # 中文术语
            "血流", "心血管", "动脉瘤", "主动脉",
            "生物医学流体", "纤毛",
            "微流体", "微流控",
            "呼吸流", "血流动力学", "心室流",
        ],
        "context": ["fluid", "flow", "simulation", "navier-stokes", "cfd", "流体", "流动"],
        "negative": [
            "image segmentation", "clinical trial",
            "machine learning", "neural network", "deep learning",
        ],
    },

    "流体力学 / 燃烧与传热": {
        "strong": [
            "combustion", "reacting flow", "detonation",
            "fire simulation", "heat transfer", "thermal convection",
            "radiation transfer", "flame", "thermal flow",
            # 中文术语
            "燃烧", "反应流", "爆轰",
            "火灾模拟", "传热", "对流传热",
            "辐射传热", "火焰", "热流",
        ],
        "context": ["fluid", "flow", "simulation", "navier-stokes", "cfd", "流体", "流动"],
        "negative": [
            "battery thermal", "electronics cooling",
            "machine learning", "neural network", "deep learning",
        ],
    },

    "流体力学 / 风能与海洋工程流体": {
        "strong": [
            "wind turbine", "offshore wind", "floating offshore",
            "wake modeling", "wind farm", "floating wind",
            "fatigue loading", "wave-structure", "marine hydrodynamics",
            "ocean energy", "wind energy",
            # 中文术语
            "风力机", "风力发电机", "海上风电", "漂浮式风电",
            "尾流建模", "风电场", "漂浮式风机",
            "波浪结构", "海洋水动力",
            "海洋能", "风能",
        ],
        "context": ["fluid", "flow", "simulation", "cfd", "turbulent", "流体", "流动"],
        "negative": [
            "power electronics", "grid connection",
            "machine learning", "neural network", "deep learning",
        ],
    },

    "流体力学 / 计算流体力学方法": {
        "strong": [
            "finite volume method", "finite element method",
            "mesh generation", "adaptive mesh refinement",
            "high-order scheme", "open-source solver",
            "error estimation", "richardson extrapolation",
            "grid convergence", "discretization error",
            # 中文术语
            "有限体积法", "有限元法", "有限体积", "有限元",
            "网格生成", "自适应网格", "网格加密",
            "高阶格式", "开源求解器",
            "误差估计", "网格收敛",
            "离散误差", "数值方法",
        ],
        "context": ["cfd", "navier-stokes", "numerical", "computational fluid dynamics",
                    "数值", "网格", "离散"],
        "negative": ["machine learning", "neural network", "deep learning", "surrogate"],
    },
}

PARENT_TAGS = {
    # 智能CFD 子分类（父路径: 流体力学 → 流体力学 / 智能CFD）
    "流体力学 / 智能CFD / 代理模型与算子学习": ["流体力学", "流体力学 / 智能CFD"],
    "流体力学 / 智能CFD / 湍流建模与闭合": ["流体力学", "流体力学 / 智能CFD"],
    "流体力学 / 智能CFD / 数值方法增强": ["流体力学", "流体力学 / 智能CFD"],
    "流体力学 / 智能CFD / 加速求解与超分辨": ["流体力学", "流体力学 / 智能CFD"],
    "流体力学 / 智能CFD / 物理信息神经网络": ["流体力学", "流体力学 / 智能CFD"],
    "流体力学 / 智能CFD / 流场重建与数据驱动": ["流体力学", "流体力学 / 智能CFD"],
    "流体力学 / 智能CFD / 流动控制与强化学习": ["流体力学", "流体力学 / 智能CFD"],
    # 领域方向（父路径: 流体力学）
    "流体力学 / 气动优化设计": ["流体力学"],
    "流体力学 / 湍流与流动机理": ["流体力学"],
    "流体力学 / 多相流理论": ["流体力学"],
    "流体力学 / 空气动力学理论": ["流体力学"],
    "流体力学 / 环境与地球物理流体": ["流体力学"],
    "流体力学 / 生物与医学流体": ["流体力学"],
    "流体力学 / 燃烧与传热": ["流体力学"],
    "流体力学 / 风能与海洋工程流体": ["流体力学"],
    "流体力学 / 计算流体力学方法": ["流体力学"],
    # 前沿求解与训练算法（父路径: 前沿算法）
    "前沿算法 / 闭环与后验训练 (SITL)": ["前沿算法"],
    "前沿算法 / 离散格式与界面算子嵌入": ["前沿算法"],
    "前沿算法 / 物理守恒与硬约束架构": ["前沿算法"],
    "前沿算法 / 离散残差与PINN混合训练": ["前沿算法"],
}

# 关键词规范化映射：同义词/全称 → 规范缩写形式
KEYWORD_CANONICAL = {
    # PINN 系列
    "physics-informed neural network": "PINN",
    "physics-informed": "PINN",
    "physics-guided": "PINN",
    "physics-constrained": "PINN",
    "variational pinn": "PINN",
    "cpinn": "PINN",
    "physics-embedded": "PINN",
    "pinn": "PINN",
    # 算子/代理模型
    "fourier neural operator": "FNO",
    "fno": "FNO",
    "neural operator": "Neural Operator",
    "graph neural network": "GNN",
    "gnn": "GNN",
    "reduced-order model": "ROM",
    "reduced-order": "ROM",
    "reduced order": "ROM",
    "rom": "ROM",
    "proper orthogonal decomposition": "POD",
    "pod": "POD",
    # CFD
    "computational fluid dynamics": "CFD",
    "cfd": "CFD",
    # 湍流模拟方法
    "large eddy simulation": "LES",
    "direct numerical simulation": "DNS",
    "reynolds-averaged navier-stokes": "RANS",
    # 控制与学习
    "deep reinforcement learning": "DRL",
    "drl": "DRL",
    "reinforcement learning": "RL",
    # 流固耦合
    "fluid-structure interaction": "FSI",
    "fsi": "FSI",
    # 其他缩写
    "discrete element method": "DEM",
    "dem": "DEM",
    "smoothed particle hydrodynamics": "SPH",
    "sph": "SPH",
    "volume of fluid": "VOF",
    "vof": "VOF",
    "lattice boltzmann": "LBM",
    "lattice boltzmann method": "LBM",
    "variational autoencoder": "VAE",
    "cvae": "VAE",
    "autoencoder": "AE",
    "generative adversarial network": "GAN",
    "convolutional neural network": "CNN",
    "recurrent neural network": "RNN",
    # 拼写变体统一
    "surrogate modelling": "surrogate model",
    "surrogate modeling": "surrogate model",
    "turbulence modelling": "turbulence modeling",
    "aerodynamic design optimization": "aerodynamic optimization",
    "two-phase flows": "two-phase flow",
    "multiphase flows": "multiphase flow",
    "solver-in-the-loop": "SITL",
    "solver in the loop": "SITL",
    "a posteriori training": "SITL",
    "a-posteriori training": "SITL",
}


def _compile_terms_regex(terms: List[str]) -> re.Pattern:
    parts = [re.escape(t.lower().strip()).replace(r"\ ", r"\s+") for t in terms if t and t.strip()]
    parts.sort(key=len, reverse=True)
    return re.compile(rf"(?<![a-z0-9])(?:{'|'.join(parts)})(?![a-z0-9])")


FRONTIER_ROOT_TAG = "前沿算法"

FRONTIER_ML_TERMS = [
    "machine learning", "deep learning", "neural network", "neural networks",
    "neural-network", "learned", "learning-based", "data-driven", "data-informed",
    "differentiable solver", "differentiable solvers", "differentiable physics",
    "differentiable simulation", "differentiable cfd",
    "solver-in-the-loop", "solver in the loop", "solver-consistent",
    "physics-informed", "pinn", "pinns", "neural operator", "deeponet",
    "fourier neural operator", "graph neural", "autoencoder", "reinforcement learning",
    "symbolic regression",
    "机器学习", "深度学习", "神经网络", "神经算子", "物理信息神经网络",
    "数据驱动", "可微求解", "可微物理", "闭环训练", "后验训练", "强化学习",
]

NUMERICAL_DISCRETIZATION_ANCHORS = [
    "pde", "pdes", "partial differential", "conservation law", "conservation laws",
    "hyperbolic", "burgers", "advection", "convection-diffusion",
    "finite volume", "finite-volume", "finite difference", "finite-difference",
    "finite element", "finite-element", "discontinuous galerkin",
    "spectral method", "lattice boltzmann", "stencil", "upwind", "cfl",
    "time-stepping", "time integration", "runge-kutta",
    "riemann", "rusanov", "godunov", "hllc", "weno",
    "euler equation", "euler equations", "navier-stokes", "shallow water",
    "level set", "level-set", "volume of fluid", "volume-of-fluid", "vof", "phase field",
    "sharp interface", "sharp-interface", "immersed boundary", "ghost fluid",
    "cut-cell", "cut cell", "front tracking", "interface capturing", "interface reconstruction",
    "moving-boundary", "moving boundary", "shock-capturing", "shock capturing", "curvature",
    "偏微分方程", "守恒律", "双曲", "有限体积", "有限差分", "有限元", "间断伽辽金",
    "迎风", "通量", "黎曼", "激波", "水平集", "界面捕捉", "界面重构", "清晰界面", "浸入边界",
]

STRICT_NON_FLUID_PDE_TERMS = [
    "partial differential", "conservation law", "conservation laws",
    "hyperbolic", "burgers", "euler equation", "euler equations", "navier-stokes", "shallow water",
    "finite volume", "finite-volume", "finite difference", "finite-difference", "discontinuous galerkin",
    "riemann", "rusanov", "godunov", "hllc", "weno", "flux limiter", "slope limiter", "shock-capturing",
    "level set", "level-set", "volume of fluid", "volume-of-fluid",
    "sharp interface", "sharp-interface", "interface reconstruction", "moving-boundary", "moving boundary",
    "偏微分方程", "守恒律", "双曲", "有限体积", "有限差分", "间断伽辽金", "黎曼", "水平集", "清晰界面",
]

NON_PDE_NOISE_BLACKLIST = [
    "special issue", "in honor of", "editorial", "corrigendum", "erratum",
    "flow regime", "flow-regime", "flow pattern identification", "regime identification",
    "continual learning", "catastrophic forgetting", "elastic weight consolidation",
    "large language model", "llm", "llms", "chatbot", "question answering",
    "machine translation", "sentiment analysis", "natural language processing",
    "speech recognition", "text-to-image", "object detection", "face recognition",
    "person re-identification", "pose estimation", "action recognition",
    "autonomous driving", "autonomous vehicle", "traffic forecasting",
    "recommendation system", "collaborative filtering", "click-through",
    "stock market", "portfolio", "option pricing", "utility dominance",
    "protein", "molecular dynamics", "drug discovery", "gene expression", "genomic",
    "tumor", "cancer", "pathology", "retinal", "pulmonary", "emboli", "ctpa", "ct scan", "eeg", "ecg",
    "deformable-manipulation", "robotic manipulation",
    "malware", "intrusion detection", "blockchain", "federated learning",
    "quantum circuit", "qubit", "lithium-ion", "state of charge", "bearing fault",
]

FRONTIER_OPERATOR_COUPLE_TERMS = [
    "curvature", "interfacial curvature", "interface curvature",
    "interface reconstruction", "plic", "normal velocity", "advection",
    "reinitialization", "spurious current", "spurious currents", "parasitic current", "parasitic currents",
    "flux", "limiter", "weno", "rusanov", "riemann", "godunov", "hllc", "roe flux",
    "shock-capturing", "shock capturing", "shock sensor", "shock indicator", "troubled-cell",
    "artificial viscosity", "numerical viscosity", "numerical dissipation",
    "stencil", "learned discretization", "learned numerical", "neural numerical",
    "ghost fluid", "cut-cell", "cut cell", "velocity correction",
    "曲率", "界面重构", "法向速度", "对流", "重初始化", "寄生流",
    "通量", "限制器", "黎曼", "激波", "人工粘性", "人工黏性", "数值耗散", "离散格式", "速度修正", "虚拟流体",
]

FRONTIER_SUBDOMAIN_RULES = {
    "前沿算法 / 闭环与后验训练 (SITL)": {
        "strong": [
            "solver-in-the-loop", "solver in the loop", "in-the-loop training", "solver-consistent",
            "a posteriori training", "a-posteriori training", "a posteriori learning",
            "a posteriori closure",
            "closed-loop data", "dagger", "unrolled training", "unrolled differentiation",
            "differentiable solver", "differentiable solvers", "differentiable schwarz",
            "differentiable physics", "differentiable cfd",
            "differentiable simulation", "differentiable finite volume", "differentiable fluid",
            "pushforward trick", "push-forward", "truncated backpropagation",
            "multi-step rollout",
            "adjoint-based training", "discrete adjoint", "curriculum rollout",
            "ensemble kalman inversion",
            "闭环训练", "后验训练", "可微求解器", "可微物理", "可微流体", "多步展开",
        ],
    },
    "前沿算法 / 离散格式与界面算子嵌入": {
        "strong": [
            "neural weno", "weno-nn", "learned weno", "data-driven weno", "weno",
            "rusanov", "riemann solver", "riemann solvers", "neural riemann", "godunov", "hllc", "roe flux",
            "learned flux", "neural flux", "numerical flux", "multidimensional fluxes",
            "flux limiter", "slope limiter", "neural limiter",
            "shock-capturing", "shock capturing", "shock sensor", "shock indicator", "troubled-cell",
            "artificial viscosity", "numerical viscosity", "numerical dissipation",
            "learned discretization", "learned numerical scheme", "neural numerical method", "learned stencil",
            "sharp interface", "sharp-interface", "level set", "level-set",
            "volume of fluid", "volume-of-fluid", "vof", "plic", "interface reconstruction",
            "learned curvature", "curvature estimation", "interface curvature", "interfacial curvature",
            "normal velocity", "reinitialization", "spurious currents", "parasitic currents",
            "ghost fluid", "cut-cell", "cut cell", "moving-boundary", "moving boundary",
            "数值通量", "通量限制器", "斜率限制器", "黎曼求解器", "激波捕捉", "激波判别",
            "人工粘性", "人工黏性", "数值耗散", "离散格式",
            "清晰界面", "水平集", "界面重构", "界面捕捉", "曲率估计", "法向速度", "寄生流", "虚拟流体",
        ],
    },
    "前沿算法 / 物理守恒与硬约束架构": {
        "strong": [
            "hard constraint", "hard-constrained", "hard constraint projection",
            "conservation layer", "conservative neural", "strictly conservative",
            "mass-conserving", "momentum-conserving", "energy-conserving",
            "divergence-free", "divergence-consistent", "solenoidal", "projection layer",
            "entropy-stable", "entropy stability", "entropy-conservative", "entropy condition",
            "positivity-preserving", "bound-preserving", "maximum principle",
            "galilean invariant", "galilean-invariant", "frame-invariant",
            "e(3)-equivariant", "se(3)-equivariant", "so(3)-equivariant", "symmetry-preserving",
            "skew-symmetric", "antisymmetric", "structure-preserving", "symplectic", "hamiltonian neural",
            "硬约束", "守恒层", "严格守恒", "质量守恒", "能量守恒", "无散", "投影层",
            "熵稳定", "熵守恒", "保正", "保界", "伽利略不变", "保结构", "对称保持", "辛网络",
        ],
    },
    "前沿算法 / 离散残差与PINN混合训练": {
        "strong": [
            "discrete pinn", "discrete residual", "discretized residual",
            "finite-volume pinn", "fvm-pinn", "fv-pinn", "can-pinn", "coupled-automatic-numerical",
            "variational pinn", "vpinn", "weak-form residual", "weak-form pinn",
            "cpinn", "xpinn", "domain decomposition pinn",
            "spectral bias", "fourier feature", "fourier features", "multi-scale fourier",
            "causal training", "causal pinn", "gradient pathology",
            "hybrid neural-cfd", "hybrid solver", "coarse-grid correction", "defect correction",
            "离散残差", "有限体积pinn", "变分pinn", "弱形式", "谱偏置", "傅里叶特征",
            "因果训练", "混合求解", "粗网格修正", "缺陷修正",
        ],
    },
}

_FRONTIER_ML_RE = _compile_terms_regex(FRONTIER_ML_TERMS)
_NUMERICAL_ANCHOR_RE = _compile_terms_regex(NUMERICAL_DISCRETIZATION_ANCHORS)
_STRICT_NON_FLUID_PDE_RE = _compile_terms_regex(STRICT_NON_FLUID_PDE_TERMS)
_NON_PDE_NOISE_RE = _compile_terms_regex(NON_PDE_NOISE_BLACKLIST)
_FRONTIER_OPERATOR_COUPLE_RE = _compile_terms_regex(FRONTIER_OPERATOR_COUPLE_TERMS)
_FRONTIER_RULES_RE = {
    label: _compile_terms_regex(rule["strong"])
    for label, rule in FRONTIER_SUBDOMAIN_RULES.items()
}


def classify_frontier_subdomains(text: str, require_strict_pde: bool = False) -> Dict[str, Dict]:
    """Evaluate strict 3-gate embedded-solver & SITL frontier rules on normalized paper text."""
    if not text:
        return {}
    if not _FRONTIER_ML_RE.search(text):
        return {}
    anchor_hits = list(dict.fromkeys(_NUMERICAL_ANCHOR_RE.findall(text)))
    if not anchor_hits:
        return {}
    if require_strict_pde and not _STRICT_NON_FLUID_PDE_RE.search(text):
        return {}
    if _NON_PDE_NOISE_RE.search(text):
        return {}

    matched: Dict[str, Dict] = {}
    for label, pattern in _FRONTIER_RULES_RE.items():
        strong_hits = list(dict.fromkeys(pattern.findall(text)))
        if not strong_hits:
            continue
        if label == "前沿算法 / 离散格式与界面算子嵌入" and not _FRONTIER_OPERATOR_COUPLE_RE.search(text):
            continue
        matched[label] = {
            "score": len(strong_hits) * 3 + min(len(anchor_hits), 3),
            "strong_hits": strong_hits[:8],
            "context_hits": anchor_hits[:8],
            "negative_hits": [],
        }
    return matched

# ═══════════════════════════════════════════════════════════
#  术语匹配
# ═══════════════════════════════════════════════════════════


@functools.lru_cache(maxsize=8192)
def _compiled_term_matcher(norm_term: str) -> Tuple[str, re.Pattern]:
    parts = norm_term.split()
    anchor = max(parts, key=len) if parts else norm_term
    escaped = re.escape(norm_term).replace(r"\ ", r"\s+")
    pattern = re.compile(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])")
    return anchor, pattern


def term_in_text(text: str, term: str) -> bool:
    norm_term = (term or "").lower().strip()
    if not norm_term or not text:
        return False
    anchor, pattern = _compiled_term_matcher(norm_term)
    if anchor and anchor not in text:
        return False
    return pattern.search(text) is not None


# ═══════════════════════════════════════════════════════════
#  分类辅助函数
# ═══════════════════════════════════════════════════════════


_UPPERCASE_LES_RE = re.compile(r"(?<![A-Za-z0-9])LES(?![A-Za-z0-9])")
_FINANCIAL_NOISE_RE = re.compile(
    r"\bcash[\s\-]+flows?\b|\bcorporate\s+finance\b|\bstock\s+returns?\b|\bmonetary\s+economics\b",
    re.I,
)
_HARD_FLUID_ANCHOR_RE = re.compile(
    r"\b(?:navier[\s\-–]+stokes|computational\s+fluid|aerodynamic|airfoil|turbulen|"
    r"multiphase\s+flow|two[\s\-]+phase\s+flow|fluid\s+flows?|fluid\s+dynamics|fluid\s+mechanics|"
    r"fluid\s+transport|lattice\s+boltzmann|porous\s+media|pore[\s\-]+scale|microchannels?|"
    r"reynolds\s+number|mach\s+number|wind\s+tunnel|pool\s+boiling|film\s+boiling|volume\s+of\s+fluid|"
    r"fluid[\s\-]+structure\s+interaction|elastohydrodynamic\w*|hemodynamic\w*|blood\s+flow|hydraulic\s+fractur\w*)\b|"
    r"aérodynamique\w*|流体力学|流场|湍流|空气动力学|多相流|两相流|沸腾传热|流固耦合|弹流润滑|血流动力学|水力压裂|格子玻尔兹曼|多孔介质|微通道",
    re.I,
)

_METHOD_ORIGIN_CLAUSE_RE = re.compile(
    r"\b(?:originally|initially|traditionally|commonly|widely|historically)\s+"
    r"(?:designed|developed|proposed|introduced|used|applied|employed)\s+(?:for|in)\s+[^.;]{0,80}",
    re.I,
)

# 跨学科界面/相变几何术语：在医学图像分割、固体相场断裂、相变存储器中也高频出现，必须搭配第二条流体/传热/CFD 证据才放行
CROSS_DISCIPLINARY_INTERFACE_TERMS = [
    "droplet",
    "phase change",
    "interfacial",
    "level set",
    "vof",
    "phase field",
    "sharp interface",
    "cut-cell",
    "相变",
    "气泡",
    "液滴",
    "水平集",
    "相场",
    "清晰界面",
]

_INTERFACE_FLUID_COOCCUR_RE = re.compile(
    r"\b(?:fluids?|flows?|navier[\s\-–]+stokes|stokes|cfd|turbulen\w*|reynolds|weber|capillary|marangoni|"
    r"surface\s+tension|convection|convective|heat\s+transfer|boiling|evaporation|condensation|"
    r"incompressible|compressible|hydrodynamic\w*|aerodynamic\w*|liquids?|vapors?|vapours?|"
    r"gas[\s\-]+liquid|air[\s\-]+water|free[\s\-]+surface|multiphase|two[\s\-]+phase|meniscus|jet|spray)\b|"
    r"流体|流动|流场|液体|蒸汽|气液|毛细|表面张力|马兰戈尼|传热|对流|蒸发|冷凝|不可压缩|可压缩|多相|两相|斯托克斯",
    re.I,
)

_NON_FLUID_DISCIPLINE_NOISE_RE = re.compile(
    r"\b(?:brittle\s+fracture|crack\s+propagation|crack\s+growth|fracture\s+mechanics|fracture\s+toughness|"
    r"phase[\s\-]+change\s+memory|chalcogenide|non[\s\-]+volatile\s+memory|memristor|"
    r"brain\s+tumou?rs?|tumou?r\s+segmentation|mri\s+segmentation|medical\s+image\s+segmentation|"
    r"image\s+segmentation|lesion\s+segmentation|retinal\s+vessel)\b|"
    r"脆性断裂|裂纹扩展|相变存储器|肿瘤分割|医学图像分割|脑肿瘤",
    re.I,
)


def has_fluid_domain_evidence(low_text: str, raw_text: str = "", paper_categories=None) -> bool:
    """判定论文是否具备流体力学领域证据：纯流体词直接放行，跨学科界面/相场词要求流体/传热共现且排除固体断裂/医学分割/存储器件噪声。"""
    scope_txt = raw_text or low_text or ""
    noise_scope = _METHOD_ORIGIN_CLAUSE_RE.sub(" ", scope_txt)
    if _NON_FLUID_DISCIPLINE_NOISE_RE.search(noise_scope) and not _HARD_FLUID_ANCHOR_RE.search(scope_txt):
        return False
    if paper_categories and any(str(cat).lower() in FLUID_RELATED_CATEGORIES for cat in paper_categories):
        return True
    if contains_any(low_text, FLUID_RELATED_TERMS, raw_text):
        return True
    if contains_any(low_text, CROSS_DISCIPLINARY_INTERFACE_TERMS, raw_text) and _INTERFACE_FLUID_COOCCUR_RE.search(scope_txt):
        return True
    return False


def _raw_paper_text(paper: Dict) -> str:
    parts = [
        paper.get("title", ""),
        paper.get("abstract", ""),
        " ".join(str(cat) for cat in paper.get("categories", []) or []),
        paper.get("conference", ""),
        paper.get("venue", ""),
    ]
    return " ".join(str(p) for p in parts if p)


def _has_uppercase_les(raw_text: str) -> bool:
    if not raw_text or "LES" not in raw_text:
        return False
    return _UPPERCASE_LES_RE.search(raw_text) is not None


def paper_term_in_text(low_text: str, term: str, raw_text: str = "") -> bool:
    norm_term = (term or "").lower().strip()
    if norm_term == "les":
        if raw_text:
            return _has_uppercase_les(raw_text)
        return term_in_text(low_text, term)
    return term_in_text(low_text, term)


def paper_text(paper: Dict) -> str:
    return _raw_paper_text(paper).lower()


def contains_any(text: str, terms: list, raw_text: str = "") -> bool:
    return any(paper_term_in_text(text, term, raw_text) for term in terms)


def score_subdomains(paper_text: str, subdomain_rules: dict, fluid_terms, paper_categories, raw_text: str = "") -> dict:
    """计算论文在各子域的匹配分数。"""
    scores = {}
    if fluid_terms is FLUID_RELATED_TERMS:
        has_fluid_context = has_fluid_domain_evidence(paper_text, raw_text, paper_categories)
    else:
        has_fluid_context = contains_any(paper_text, fluid_terms, raw_text) or any(
            str(cat).lower() in FLUID_RELATED_CATEGORIES
            for cat in paper_categories or []
        )
    if not has_fluid_context:
        return scores

    for label, rule in subdomain_rules.items():
        strong_hits = [term for term in rule["strong"] if paper_term_in_text(paper_text, term, raw_text)]
        context_hits = [term for term in rule["context"] if paper_term_in_text(paper_text, term, raw_text)]
        negative_hits = [term for term in rule.get("negative", []) if paper_term_in_text(paper_text, term, raw_text)]
        score = len(strong_hits) * 3 + len(context_hits) - len(negative_hits) * 4

        # 智能CFD 子类要求至少有一个 context 匹配（流体/CFD 场景词），
        # 防止仅凭 ML 术语就误分类。
        if "智能CFD" in label and not context_hits:
            score -= 3
        if strong_hits and score >= 3:
            scores[label] = {
                "score": score,
                "strong_hits": strong_hits[:8],
                "context_hits": context_hits[:8],
                "negative_hits": negative_hits[:5],
            }
    return scores


_NON_PAPER_ARTIFACT_TITLE_PREFIXES = (
    'review for "',
    'decision letter for "',
    'author response for "',
    "peer review report",
    "withdrawn:",
    "withdrawn ",
    "retracted:",
    "retraction:",
    "retraction of:",
    "correction:",
    "correction to:",
    "erratum:",
    "erratum to",
    "corrigendum:",
    "corrigendum to",
    "expression of concern:",
    "editorial board",
)
_PEER_REVIEW_DOI_RE = re.compile(r"/v\d+/(?:review|decision|response)\d*$", re.I)


def is_non_paper_artifact(paper: Dict) -> bool:
    """Identify peer-review attachments, decision letters, errata, and retractions."""
    doi = str(paper.get("doi") or "").strip()
    if doi and _PEER_REVIEW_DOI_RE.search(doi):
        return True
    pub_types = {str(t).strip().lower() for t in (paper.get("publication_types") or [])}
    if pub_types & {"peer-review", "paratext", "erratum", "corrigendum", "retraction"}:
        return True
    title_low = re.sub(r"\s+", " ", str(paper.get("title") or "")).strip().lower()
    if any(title_low.startswith(pref) for pref in _NON_PAPER_ARTIFACT_TITLE_PREFIXES):
        return True
    return False


def is_relevant_paper(paper: Dict) -> bool:
    if is_non_paper_artifact(paper):
        return False
    raw_scope_check = f"{paper.get('title', '')} {paper.get('abstract', '')} {paper.get('venue', '')}"
    if _FINANCIAL_NOISE_RE.search(raw_scope_check) and not _HARD_FLUID_ANCHOR_RE.search(raw_scope_check):
        return False
    tags = set(paper.get("tags") or [])
    if tags & FLUID_RELATED_TAGS:
        return True
    if any(
        tag in ("流体力学", FRONTIER_ROOT_TAG)
        or str(tag).startswith("流体力学 /")
        or str(tag).startswith(f"{FRONTIER_ROOT_TAG} /")
        for tag in tags
    ):
        return True

    raw_txt = f"{paper.get('title', '')} {paper.get('abstract', '')}"
    text = raw_txt.lower()
    if has_fluid_domain_evidence(text, raw_txt, paper.get("categories")):
        return True
    return bool(classify_frontier_subdomains(paper_text(paper), require_strict_pde=True))


INTELLIGENT_METHOD_TERMS = [
    "machine learning", "deep learning", "neural network", "neural operator",
    "operator learning", "physics-informed", "pinn", "data-driven",
    "reinforcement learning", "transfer learning", "surrogate model",
    "reduced-order model", "reduced order model", "autoencoder", "deep autoencoder",
    "differentiable solver", "learned numerical", "data assimilation",
    "transformer", "graph neural", "gnn", "diffusion model", "foundation model",
    "large language model", "llm", "convolutional neural", "cnn",
    "gaussian process", "kriging", "bayesian optimization",
    "机器学习", "深度学习", "神经网络", "神经算子", "算子学习",
    "物理信息神经网络", "物理约束深度学习", "物理增强",
    "数据驱动", "强化学习", "迁移学习", "代理模型", "智能预测模型",
    "降阶模型", "降维模型", "自动编码器", "可微求解器", "数据同化",
    "多保真数据", "流场智能预测", "智能流动控制",
    "图神经网络", "卷积神经网络", "扩散模型", "大模型", "基础模型",
    "高斯过程", "克里金", "贝叶斯优化",
]


# ``FLUID_RELATED_TERMS`` is deliberately broad because it is also used for
# general site navigation and non-ML fluid classification.  It contains terms
# such as "数值模拟" and "降水" that are useful in that setting, but are not
# enough to prove that a machine-learning paper is about CFD.  The Chinese
# portal intake must use this narrower gate, otherwise a query like
# "计算力学学报 + 神经网络" admits structural- or geotechnical-mechanics
# papers before their abstracts have been enriched.
INTELLIGENT_CFD_CONTEXT_TERMS = [
    "cfd", "computational fluid dynamics", "fluid dynamics", "fluid mechanics",
    "navier-stokes", "flow field", "flow simulation", "turbulence", "rans", "les",
    "large eddy simulation", "large-eddy simulation", "dns",
    "aerodynamics", "aerodynamic", "airfoil", "compressible flow", "multiphase flow",
    "hydrodynamics", "hydrodynamic", "hypersonic", "supersonic", "cavitation",
    "vortex-induced", "boundary layer", "turbomachinery",
    "计算流体力学", "流体力学", "流体动力学", "流场", "流动", "湍流", "雷诺平均",
    "大涡模拟", "直接数值模拟", "空气动力学", "气动", "翼型", "可压缩流", "激波",
    "多相流", "两相流", "纳维斯托克斯", "格子玻尔兹曼", "绕流", "尾流", "边界层",
    "水动力", "空化", "涡激振动", "高超声速", "超声速", "叶轮机械",
]


def is_intelligent_cfd_paper(paper: Dict) -> bool:
    """Strict admission gate: a real fluid/CFD problem AND an intelligent method."""
    raw_txt = _raw_paper_text(paper)
    text = raw_txt.lower()
    return (
        contains_any(text, INTELLIGENT_METHOD_TERMS, raw_txt)
        and contains_any(text, INTELLIGENT_CFD_CONTEXT_TERMS, raw_txt)
    )


# ═══════════════════════════════════════════════════════════
#  论文分类
# ═══════════════════════════════════════════════════════════


def classify_paper(paper: Dict, config: Dict) -> List[str]:
    """Classify into the smallest CFD/fluid subdomain using strict scored rules."""
    raw_txt = _raw_paper_text(paper)
    text = raw_txt.lower()
    ordered_tags = []
    categories = config.get("categories", {})

    def add_tag(category_name: str):
        if category_name in categories and category_name not in ordered_tags:
            ordered_tags.append(category_name)

    has_fluid = has_fluid_domain_evidence(text, raw_txt, paper.get("categories", []) or [])
    has_ml = contains_any(text, INTELLIGENT_METHOD_TERMS, raw_txt)
    has_icfd = has_ml and contains_any(text, INTELLIGENT_CFD_CONTEXT_TERMS, raw_txt)
    frontier_scores = classify_frontier_subdomains(text, require_strict_pde=not has_fluid)

    if not has_fluid and not frontier_scores:
        paper["classification_score"] = {}
        return []

    if has_ml or frontier_scores:
        add_tag("机器学习")
    if has_fluid:
        add_tag("流体力学")
    if has_icfd:
        add_tag("流体力学 / 智能CFD")

    scores = {}
    has_fluid_context = has_fluid
    if has_fluid_context:
        for label, rule in SUBDOMAIN_RULES.items():
            if "智能CFD" in label and not has_icfd:
                continue
            strong_hits = [term for term in rule["strong"] if paper_term_in_text(text, term, raw_txt)]
            context_hits = [term for term in rule["context"] if paper_term_in_text(text, term, raw_txt)]
            negative_hits = [term for term in rule.get("negative", []) if paper_term_in_text(text, term, raw_txt)]
            score = len(strong_hits) * 3 + len(context_hits) - len(negative_hits) * 4
            if "智能CFD" in label and not context_hits:
                score -= 3
            if strong_hits and score >= 3:
                scores[label] = {
                    "score": score,
                    "strong_hits": strong_hits[:8],
                    "context_hits": context_hits[:8],
                    "negative_hits": negative_hits[:5],
                }

    combined_scores = {**scores, **frontier_scores}
    paper["classification_score"] = combined_scores

    if has_fluid:
        if not scores:
            # 兜底：流体论文未匹配任何子域时归入"其他"
            add_tag("流体力学 / 其他")
        else:
            sorted_labels = sorted(scores, key=lambda label: scores[label]["score"], reverse=True)
            primary = sorted_labels[0]
            for parent in PARENT_TAGS.get(primary, []):
                add_tag(parent)
            add_tag(primary)

            # Keep a small number of secondary leaf tags only when they are clearly distinct.
            primary_score = scores[primary]["score"]
            for label in sorted_labels[1:]:
                if scores[label]["score"] >= max(5, primary_score - 2):
                    for parent in PARENT_TAGS.get(label, []):
                        add_tag(parent)
                    add_tag(label)

    if frontier_scores:
        add_tag(FRONTIER_ROOT_TAG)
        for label in sorted(frontier_scores, key=lambda k: frontier_scores[k]["score"], reverse=True):
            for parent in PARENT_TAGS.get(label, []):
                add_tag(parent)
            add_tag(label)

    return ordered_tags


def refresh_site_classification(paper: Dict, config: Dict) -> None:
    """Enrich in-memory site projection with frontier solver/SITL tags without altering raw archives."""
    categories = config.get("categories", {}) if isinstance(config, dict) else {}
    frontier_scores = classify_frontier_subdomains(paper_text(paper))
    if not frontier_scores:
        return
    tags = list(paper.get("tags") or [])
    if FRONTIER_ROOT_TAG in categories and FRONTIER_ROOT_TAG not in tags:
        tags.append(FRONTIER_ROOT_TAG)
    for label in sorted(frontier_scores, key=lambda k: frontier_scores[k]["score"], reverse=True):
        if label in categories and label not in tags:
            tags.append(label)
    paper["tags"] = tags


# ═══════════════════════════════════════════════════════════
#  关键词提取
# ═══════════════════════════════════════════════════════════


def extract_paper_keywords(paper: Dict, config: Dict) -> List[str]:
    """
    提取「自定义预设关键词」（原有逻辑，仅做注释优化）
    """
    # 拼接标题+摘要，保留原大小写副本以防法语冠词 les 被误判为 LES
    raw_txt = f"{paper.get('title', '')} {paper.get('abstract', '')}"
    text = raw_txt.lower()
    all_keywords = []

    # 收集你yaml中所有分类的关键词（包含新增的中英文）
    categories = config.get("categories", {})
    for cat_info in categories.values():
        all_keywords.extend([kw.lower() for kw in cat_info.get("keywords", [])])

    # 提取文本中存在的关键词（去重）
    extracted = list({kw for kw in all_keywords if paper_term_in_text(text, kw, raw_txt)})

    # 补充新增的高频核心关键词（兼容你的yaml扩充）
    core_keywords = [
        # 流体新增
        "计算流体力学", "数值模拟", "数值计算", "物理信息神经网络", "代理模型", "rom",
        # ML新增
        "深度学习", "神经网络", "强化学习", "迁移学习", "监督学习", "无监督学习",
        # 基础核心
        "cfd", "fluid dynamics", "turbulence", "aerodynamics", "multiphase flow",
        "machine learning", "deep learning", "pinn", "neural network"
    ]
    for kw in core_keywords:
        if term_in_text(text, kw) and kw.lower() not in extracted:
            extracted.append(kw.lower())

    # 最多保留10个关键词（适配新增词汇，多保留2个）
    return extracted[:10]


def normalize_keywords(keywords: List[str]) -> List[str]:
    """将同义关键词合并为规范缩写形式，去重并排序"""
    normalized = set()
    for kw in keywords:
        canonical = KEYWORD_CANONICAL.get(kw.lower().strip(), kw)
        normalized.add(canonical)
    return sorted(normalized)


def extract_official_keywords(result) -> List[str]:
    """
    提取论文标注的「官方关键词」（从摘要/评论中匹配 Keywords: xxx 格式）
    匹配规则：支持 Keywords/Key words/关键词 等中英文标注格式
    """
    official_kw = []
    # 拼接可能包含关键词的文本：摘要 + 评论（ArXiv论文的comment字段可能包含期刊/关键词标注）
    text_parts = [
        result.summary.replace("\n", " ").strip(),  # 摘要
        result.comment if result.comment else ""    # 评论字段
    ]
    full_text = " ".join(text_parts).lower()

    # 正则匹配：匹配 "Keywords: xxx,xxx" 或 "Key words: xxx" 或 "关键词：xxx" 等格式
    kw_pattern = r'(?:key\s*words?|关键词)\s*:\s*([^.;\n]+)'
    matches = re.findall(kw_pattern, full_text, re.IGNORECASE)

    if matches:
        # 拆分关键词、去重、清理空格
        for match in matches:
            keywords = re.split(r'[,;]', match)
            keywords = [kw.strip() for kw in keywords if kw.strip()]
            official_kw.extend(keywords)

    # 最终处理：去重 + 转小写（统一格式）
    official_kw = list(set([kw.lower() for kw in official_kw]))
    return official_kw


# ═══════════════════════════════════════════════════════════
#  分类报告
# ═══════════════════════════════════════════════════════════


def compute_classifier_version(config: Optional[Dict] = None) -> str:
    """Compute a deterministic content hash of all classification rules and keyword tables."""
    cats_cfg = (config or {}).get("categories", {}) if isinstance(config, dict) else {}
    normalized_cats = {
        str(k): sorted(str(w).lower().strip() for w in (v.get("keywords", []) if isinstance(v, dict) else []))
        for k, v in sorted(cats_cfg.items(), key=lambda kv: str(kv[0]))
    }
    payload = {
        "fluid_tags": sorted(FLUID_RELATED_TAGS),
        "fluid_terms": list(FLUID_RELATED_TERMS),
        "fluid_categories": sorted(FLUID_RELATED_CATEGORIES),
        "intelligent_method_terms": list(INTELLIGENT_METHOD_TERMS),
        "intelligent_cfd_context_terms": list(INTELLIGENT_CFD_CONTEXT_TERMS),
        "subdomain_rules": SUBDOMAIN_RULES,
        "parent_tags": PARENT_TAGS,
        "frontier_root": FRONTIER_ROOT_TAG,
        "frontier_ml": list(FRONTIER_ML_TERMS),
        "frontier_anchors": list(NUMERICAL_DISCRETIZATION_ANCHORS),
        "strict_pde": list(STRICT_NON_FLUID_PDE_TERMS),
        "noise_blacklist": list(NON_PDE_NOISE_BLACKLIST),
        "operator_couple": list(FRONTIER_OPERATOR_COUPLE_TERMS),
        "frontier_rules": FRONTIER_SUBDOMAIN_RULES,
        "keyword_canonical": KEYWORD_CANONICAL,
        "financial_noise_pattern": _FINANCIAL_NOISE_RE.pattern,
        "non_fluid_discipline_noise_pattern": _NON_FLUID_DISCIPLINE_NOISE_RE.pattern,
        "hard_fluid_anchor_pattern": _HARD_FLUID_ANCHOR_RE.pattern,
        "method_origin_clause_pattern": _METHOD_ORIGIN_CLAUSE_RE.pattern,
        "cross_disciplinary_interface_terms": list(CROSS_DISCIPLINARY_INTERFACE_TERMS),
        "interface_fluid_cooccur_pattern": _INTERFACE_FLUID_COOCCUR_RE.pattern,
        "rule_logic_version": "strict_icfd_alignment_v3",
        "config_categories": normalized_cats,
    }
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:16]


def write_classification_report(papers, output_dir):
    report = {}
    for paper in papers:
        primary = paper.get("primary_domain") or "未分类"
        report.setdefault(primary, [])
        if len(report[primary]) >= 12:
            continue
        report[primary].append({
            "title": paper.get("title", ""),
            "source": paper.get("source", ""),
            "publication_type": paper.get("publication_type", ""),
            "venue": paper.get("venue") or paper.get("conference") or "",
            "citation_count": paper.get("citation_count"),
            "classification_score": paper.get("classification_score", {}).get(primary),
            "doi": paper.get("doi", ""),
            "arxiv_id": paper.get("arxiv_id", ""),
        })
    path = os.path.join(output_dir, "classification_report.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    logger.info(f"分类验证报告已保存到: {path}")
