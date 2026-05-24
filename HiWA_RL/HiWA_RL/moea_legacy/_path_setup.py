"""
路径设置 —— 在 moea_legacy/ 下的入口脚本中 import 此模块，
自动将 moea_legacy/ 和项目根目录加入 sys.path，
使所有原始导入路径（operators.xxx, algorithms.xxx, config, problem.xxx, utils.xxx, rl.xxx）
均可正常工作。

用法（在每个入口脚本最顶部）:
    import _path_setup  # noqa: F401
"""
import sys
import os

_here = os.path.dirname(os.path.abspath(__file__))
_root = os.path.dirname(_here)

# moea_legacy 自身优先（解析 operators.xxx, algorithms.moea_2de 等）
if _here not in sys.path:
    sys.path.insert(0, _here)

# 项目根目录（解析 config, problem.xxx, utils.xxx, rl.xxx）
if _root not in sys.path:
    sys.path.insert(1, _root)
