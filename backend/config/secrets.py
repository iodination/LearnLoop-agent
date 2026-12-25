"""密钥层：只从环境变量读取，绝不写入代码、绝不回传前端。

需求 NFR-S2：
  - 密钥存于环境配置或独立配置文件，不写入源码与版本库
  - 密钥不得经由后端接口回传前端
  - 日志中不得出现密钥原文
"""

import os

from dotenv import load_dotenv

from config.settings import PROJECT_ROOT

# 支持项目根与 backend 目录两处 .env
load_dotenv(PROJECT_ROOT / ".env")
load_dotenv(PROJECT_ROOT / "backend" / ".env")


def llm_api_key() -> str:
    """语言模型密钥。支持 DeepSeek / 通义 / OpenAI 等兼容服务。

    兼容两种注入名：平台既有的 MKAP_LLM_API_KEY 优先，其次官方示例使用的
    DEEPSEEK_API_KEY。两者都是进程环境变量（可由 backend/.env 载入），
    绝不写入源码、日志或接口响应。
    """
    for name in ("MKAP_LLM_API_KEY", "DEEPSEEK_API_KEY"):
        value = os.getenv(name, "").strip()
        if value:
            return value
    return ""


def embedding_api_key() -> str:
    """向量化密钥。未单独配置时复用语言模型密钥。"""
    return os.getenv("MKAP_EMBEDDING_API_KEY", "").strip() or llm_api_key()


def masked(key: str) -> str:
    """日志与接口中展示密钥的安全形式。"""
    if not key:
        return ""
    if len(key) <= 8:
        return "*" * len(key)
    return f"{key[:4]}{'*' * 8}{key[-4:]}"


def configured() -> dict:
    """只返回"是否已配置"，不返回密钥本体。供前端展示用。"""
    return {
        "llm_api_key": bool(llm_api_key()),
        "embedding_api_key": bool(embedding_api_key()),
    }
