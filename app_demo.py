import streamlit as st
import sqlite3
import pandas as pd
import httpx
import re
import os

# ==============================================================================
# 配置
# ==============================================================================
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "inventory.db")
OLLAMA_URL = "http://localhost:11434/api/generate"
LLM_MODEL = "deepseek-r1:7b"

st.set_page_config(
    page_title="Text-to-SQL Agent",
    page_icon="🤖",
    layout="wide"
)

# ==============================================================================
# 数据库工具
# ==============================================================================
def get_db_schema() -> str:
    """从 SQLite 数据库读取真实 Schema"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = cursor.fetchall()

    schema_parts = []
    for (table_name,) in tables:
        cursor.execute(f"PRAGMA table_info({table_name})")
        columns = cursor.fetchall()
        # 顺便取几条样例数据让 LLM 更好理解
        cursor.execute(f"SELECT * FROM {table_name} LIMIT 2")
        sample_rows = cursor.fetchall()
        col_names = [col[1] for col in columns]
        sample_str = "\n  ".join(str(r) for r in sample_rows) if sample_rows else "无数据"

        schema_parts.append(
            f"Table: {table_name}\n"
            f"Columns: {', '.join(f'{col[1]} ({col[2]})' for col in columns)}\n"
            f"Sample Data:\n  {sample_str}"
        )
    conn.close()
    return "\n\n".join(schema_parts)


def execute_query(sql: str) -> dict:
    """在 SQLite 上执行 SQL，返回结果或错误"""
    try:
        conn = sqlite3.connect(DB_PATH)
        # 仅允许 SELECT 查询，防止注入修改
        if not sql.strip().upper().startswith("SELECT"):
            return {"status": "error", "message": "只允许 SELECT 查询"}
        df = pd.read_sql_query(sql, conn)
        conn.close()
        return {"status": "success", "data": df}
    except Exception as e:
        return {"status": "error", "message": str(e)}


# ==============================================================================
# LLM 调用
# ==============================================================================
def clean_sql_response(text: str) -> str:
    """从 LLM 回复中健壮地提取 SQL"""
    # 去掉 思考标签
    text = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL)

    # 优先提取 markdown 代码块中的 SQL
    code_blocks = re.findall(r'```(?:sql)?\s*([\s\S]*?)```', text)
    if code_blocks:
        sql = code_blocks[0].strip()
        sql = re.sub(r'\s+', ' ', sql)
        return sql

    # 其次找 SELECT ... ; 模式
    sql_match = re.search(r'(SELECT\s+.+?;)', text, re.IGNORECASE | re.DOTALL)
    if sql_match:
        sql = sql_match.group(1).strip()
        sql = re.sub(r'\s+', ' ', sql)
        return sql

    # 最后直接返回清洗后的文本
    text = re.sub(r'```sql\s*', '', text)
    text = re.sub(r'```\s*', '', text)
    text = text.strip()
    return text


def generate_sql(question: str, schema: str) -> str:
    """调用 Ollama 生成 SQL"""
    prompt = f"""你是一个 SQLite 专家。根据下面的数据库结构，将用户的问题翻译成 SQL 查询语句。

数据库结构：
{schema}

要求：
- 只输出 SQL 语句，不要解释
- 不要使用 markdown 代码块标记
- 语句以分号结尾

用户问题：{question}
SQL："""

    with httpx.Client(timeout=60.0) as client:
        resp = client.post(
            OLLAMA_URL,
            json={"model": LLM_MODEL, "prompt": prompt, "stream": False}
        )
    raw_sql = resp.json().get("response", "")
    return clean_sql_response(raw_sql)


# ==============================================================================
# Streamlit 主界面
# ==============================================================================
st.title("🤖 Text-to-SQL Agent")
st.markdown("输入自然语言问题，AI 自动生成 SQL 并查询数据库。")

# 侧边栏：显示数据库结构
with st.sidebar:
    st.header("📦 数据库结构")
    with st.spinner("读取数据库 Schema..."):
        schema = get_db_schema()
    st.text(schema)

    st.markdown("---")
    st.caption(f"模型: {LLM_MODEL}")

# 主面板
user_input = st.text_input(
    "💡 你想查询什么？",
    value="最贵的商品是什么？",
    placeholder="例如：价格超过500的商品有哪些？"
)

if st.button("🚀 生成并执行 SQL", type="primary"):
    if not user_input.strip():
        st.warning("请输入问题")
        st.stop()

    # Step 1: 生成 SQL
    with st.status("🤔 Agent 工作流运行中...", expanded=True) as status:
        st.write("📖 **Step 1: Schema 加载** — 从 SQLite 读取真实表结构")
        schema = get_db_schema()

        st.write("🧠 **Step 2: LLM 生成 SQL** — 调用本地 DeepSeek-R1 生成查询")
        with st.spinner("正在生成 SQL..."):
            sql = generate_sql(user_input, schema)
        st.code(sql, language="sql")

        st.write("⚡ **Step 3: 执行 SQL** — 在 SQLite 上运行查询")
        result = execute_query(sql)

        if result["status"] == "error":
            st.error(f"SQL 执行失败: {result['message']}")
            status.update(label="❌ 查询失败", state="error")
            st.stop()

        df = result["data"]
        status.update(label="✅ 查询完成", state="complete", expanded=False)

    # 显示结果
    col1, col2 = st.columns([3, 2])

    with col1:
        st.subheader("📊 查询结果")
        if df.empty:
            st.info("查询结果为空")
        else:
            st.dataframe(df, use_container_width=True)
            st.caption(f"共 {len(df)} 条记录")

    with col2:
        st.subheader("📝 自然语言解读")
        # 用 LLM 解读结果
        with st.spinner("正在生成解读..."):
            interpretation_prompt = f"""用户问: {user_input}
SQL: {sql}
查询结果:
{df.to_string()}

请用自然语言总结查询结果。不要提 SQL 或数据库。"""
            try:
                with httpx.Client(timeout=30.0) as client:
                    resp = client.post(
                        OLLAMA_URL,
                        json={"model": LLM_MODEL, "prompt": interpretation_prompt, "stream": False}
                    )
                answer = resp.json().get("response", "")
                # 去掉 think 标签
                answer = re.sub(r'<think>.*?</think>', '', answer, flags=re.DOTALL).strip()
                st.success(answer)
            except Exception as e:
                st.info(f"基于数据库查询结果：共返回 {len(df)} 条数据。")
