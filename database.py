import os
from datetime import datetime
from sqlalchemy import create_engine, event, text, Column, Integer, String, Float, Boolean, JSON, DateTime, ForeignKey, Text
from sqlalchemy import UniqueConstraint
from sqlalchemy.orm import declarative_base, sessionmaker, deferred
from engine.db_upgrade import protect_upgrade
from project_config import get_db_path, is_desktop_mode, read_settings

# 1. 数据库文件路径（开发模式指向项目根目录；桌面模式指向安装时选定的数据/数据库目录）
_RAW_DB_ENV = os.getenv("DB_PATH", "").strip()
DB_PATH = str(get_db_path())
Path_DB = os.path.dirname(DB_PATH)
if Path_DB:
    os.makedirs(Path_DB, exist_ok=True)
# 优先兼容直接传入 sqlite:/// URL 的环境变量，否则使用规范化后的本地文件路径
SQLALCHEMY_DATABASE_URL = (
    _RAW_DB_ENV if _RAW_DB_ENV.lower().startswith("sqlite:///") else f"sqlite:///{DB_PATH}"
)

def _create_sqlite_engine(url: str):
    eng = create_engine(url, connect_args={"check_same_thread": False})

    @event.listens_for(eng, "connect")
    def _on_connect(connection, _record):
        _enable_foreign_keys(connection, _record)

    return eng


def _enable_foreign_keys(connection, _record):
    connection.execute("PRAGMA foreign_keys=ON")
    try:
        connection.execute("PRAGMA busy_timeout=10000")
    except Exception:
        pass


# 2. 创建数据库引擎
engine = _create_sqlite_engine(SQLALCHEMY_DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def begin_read_snapshot(db):
    """SQLite 的 legacy transaction mode 不为 SELECT 发 BEGIN。由短生命周期的读会话关闭事务。"""
    connection = db.connection()
    if connection.dialect.name == "sqlite" and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN")


def rebind_database(new_db_path: str) -> str:
    """Hot-switch the active SQLite file (e.g. after setup wizard or workspace import)."""
    global DB_PATH, SQLALCHEMY_DATABASE_URL, engine
    normalized = os.path.normpath(os.path.abspath(str(new_db_path)))
    parent = os.path.dirname(normalized)
    if parent:
        os.makedirs(parent, exist_ok=True)
    new_url = f"sqlite:///{normalized}"
    old_engine = engine
    new_engine = _create_sqlite_engine(new_url)
    # Validate and migrate the candidate before redirecting the shared session factory.
    try:
        _initialize_schema(new_engine)
    except BaseException:
        new_engine.dispose()
        raise
    DB_PATH = normalized
    SQLALCHEMY_DATABASE_URL = new_url
    engine = new_engine
    SessionLocal.configure(bind=new_engine)
    try:
        old_engine.dispose()
    except Exception:
        pass
    return normalized

# ==========================================
# 3. 定义数据表结构 (去物理化版本)
# ==========================================
class Task(Base):
    __tablename__ = "tasks"
    id = Column(String, primary_key=True, index=True)
    name = Column(String, index=True)
    cst_path = Column(String)
    status = Column(String, default="running")
    config_json = Column(JSON)
    created_at = Column(DateTime, default=datetime.now)

class MagicRun(Base):
    """Review records are not Individuals. No scoring, GP training or BO budget."""
    __tablename__ = "magic_runs"
    __table_args__ = (
        UniqueConstraint("task_id", "display_no", name="uq_magic_display"),
        UniqueConstraint("batch", "ordinal", name="uq_magic_order"),
        UniqueConstraint("import_key", name="uq_magic_import"),
    )
    id = Column(String, primary_key=True)
    batch = Column(String, index=True, nullable=False)
    ordinal = Column(Integer, nullable=False)
    task_id = Column(String, ForeignKey("tasks.id", ondelete="SET NULL"), index=True)
    source_index = Column(Integer)
    source_individual = Column(Integer)
    after_gen = Column(Integer)
    display_no = Column(Integer)
    origin = Column(String, nullable=False)
    import_key = Column(String)
    name = Column(String, nullable=False)
    status = Column(String, nullable=False, index=True)
    attempt = Column(Integer, default=1, nullable=False)
    parallel = Column(Integer, default=1, nullable=False)
    cancel = Column(Boolean, default=False, nullable=False)
    detail = Column(JSON, default=dict, nullable=False)
    catalog = deferred(Column(JSON))
    created_at = Column(DateTime, default=datetime.now, nullable=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)


class Generation(Base):
    __tablename__ = "generations"
    id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(String, ForeignKey("tasks.id"), index=True)
    gen_index = Column(Integer, index=True)
    best_score = Column(Float)
    best_metrics_json = Column(JSON)  # 动态收纳当代最优个体的所有标量指标

class Individual(Base):
    __tablename__ = "individuals"
    id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(String, ForeignKey("tasks.id"), index=True)
    gen_index = Column(Integer, index=True)
    ind_index = Column(Integer)
    params_json = Column(JSON)
    score = Column(Float)
    metrics_json = Column(JSON)       # 动态收纳该个体的所有标量指标 (替代原 power_val, eff_val 等)
    is_valid = Column(Boolean, default=True)

class Waveform(Base):
    __tablename__ = "waveforms"
    id = Column(Integer, primary_key=True, autoincrement=True)
    individual_id = Column(Integer, ForeignKey("individuals.id"), index=True)
    task_id = Column(String, index=True)
    gen_index = Column(Integer)
    ind_index = Column(Integer)
    waves_json = Column(JSON)         # 动态收纳所有的波形字典，前端按 Key 解析即可


class NnOnlineLog(Base):
    __tablename__ = "nn_online_logs"
    id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(String, ForeignKey("tasks.id"), index=True)
    gen_index = Column(Integer, index=True)
    loss = Column(Float)
    error = Column(Float)
    details_json = Column(JSON, nullable=True)  # 预留字段：记录学习率等其他微调超参


# ==========================================
# 4. 优化断点续跑 — Checkpoint 表
# ==========================================
class Checkpoint(Base):
    __tablename__ = "checkpoints"
    task_id = Column(String, primary_key=True, index=True)
    algo_type = Column(String, nullable=False)
    gen = Column(Integer, nullable=False)
    state_json = Column(JSON, nullable=False)  # Chrom, FitnV, cache 等运行时状态
    # 任务跑完时这一行不再删掉，只打上完成标记：追加（见 engine/task_extend.py）要照它接着算，
    # 半路停下的任务是 False（那是「断点续跑」用的断点）。旧库没有这一列，按 NULL＝False 兼容。
    finished = Column(Boolean)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


# ==========================================
# 5. 大模型调用记录 — LlmCall 表（12-09）
# ==========================================
class LlmCall(Base):
    """大模型的一次调用（开跑前体检、开局设计、名额建议、收尾复盘）：给了它什么、它怎么想、回了什么、结果怎么被采用。
    任务归档目录里的 llm_log.jsonl 照旧写（页面上的“任务记录”读它）；这里和点记录放在一处，按任务回溯每一步的原因。
    task_id 不设外键：体检那一条在建任务之前就有暂存目录名。"""
    __tablename__ = "llm_calls"
    id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(String, index=True)
    ts = Column(Float)                      # 这条记录写入的时刻（epoch 秒）
    tag = Column(String)                    # precheck / warm_start / quota / review / review_agent
    model = Column(String)
    latency_s = Column(Float)
    fell_back = Column(Boolean)
    error = Column(Text)                    # 出错、被限流、回复解析不了的原因；正常调用为空
    system = Column(Text)                   # 给了它什么：系统提示词
    prompt = Column(Text)                   # 给了它什么：用户提示词全文
    reasoning = Column(Text)                # 它的推理过程（思考模式的 reasoning）
    response = Column(Text)                 # 它的回复
    usage = Column(JSON)
    point_index = Column(Integer)           # 结果落到了第几个点（一次给几个设计时逐个见 meta）
    explanation = Column(Text)              # 结果怎么被采用：一段可读的说明
    meta = Column(JSON)                     # 结构化的细节：设计清单、候选、取舍规则、导入标记


# ==========================================
# 6. AI 面板的对话记录 — TaskChatMessage 表（12-10）
# ==========================================
class TaskChatMessage(Base):
    """AI 面板里对一个任务的一问一答（只读分析，engine/task_chat.py）。原先只放在后端内存里，重启就没了；
    12-10 起入库，面板打开时从库里恢复。没用 chat_messages 这个名字：老版本（V4 / V6 的智能体对话）的库里
    已经有 chat_messages、chat_sessions 两张表和数据，不是一回事，不动它们。"""
    __tablename__ = "task_chat_messages"
    id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(String, index=True)
    role = Column(String)                    # user：问；ai：答
    content = Column(Text)
    reasoning = Column(Text)                 # 思考模式的推理过程（只有 ai 有）
    facts_json = Column(JSON)                # 这一问附给模型的上下文摘要（面板上“已查阅…”那几项）
    ts = Column(Float)                       # 写入时刻（epoch 秒）


def legacy_columns(connection):
    """Read-only schema check for existing tables. Only known additive migrations are safe."""
    optional = {
        "tasks": {"cst_path", "config_json", "created_at"},
        "individuals": {"gen_index", "ind_index", "params_json", "score", "metrics_json", "is_valid"},
        "waveforms": {"individual_id"},
        "nn_online_logs": {"details_json"},
        "checkpoints": {"finished"},
    }
    additions = []
    for table in Base.metadata.sorted_tables:
        rows = connection.execute(f'PRAGMA table_info("{table.name}")').fetchall()
        if not rows:
            continue
        names = {row[1] for row in rows}
        missing = set(table.columns.keys()) - names
        required = missing - optional.get(table.name, set())
        if required:
            raise ValueError(f"数据表 {table.name} 缺少必要字段 {', '.join(sorted(required))}")
        if {row[1] for row in rows if row[5]} != set(table.primary_key.columns.keys()):
            raise ValueError(f"数据表 {table.name} 的主键与当前版本不兼容")
        additions.extend(table.c[name] for name in sorted(missing))
    return additions


def prepare_import(path):
    """Initialize only the detached import copy. No live connection or setting changes."""
    candidate = _create_sqlite_engine(f"sqlite:///{path}")
    try:
        _initialize_schema(candidate, detached=True)
    finally:
        candidate.dispose()


def _initialize_schema(target, *, detached=False):
    with target.begin() as connection:
        # SQLite legacy mode needs an explicit transaction for DDL. Reserve the
        # writer before the snapshot so no commit can slip between it and ALTER.
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        raw = connection.connection.driver_connection
        additions = legacy_columns(raw)
        with protect_upgrade(raw, Base.metadata.tables, additions, detached=detached) as expected:
            for column in additions:
                # Do not invent historical data for newly added nullable columns.
                sql_type = column.type.compile(dialect=target.dialect)
                connection.exec_driver_sql(
                    f'ALTER TABLE "{column.table.name}" ADD COLUMN "{column.name}" {sql_type}'
                )
            Base.metadata.create_all(bind=connection)
            if additions and legacy_columns(raw):
                raise ValueError("数据库升级后仍有缺失字段")
            # Restore only the known identity of old tasks with orphaned logs.
            restored = connection.execute(text("""
                INSERT INTO tasks (id, name, status)
                SELECT DISTINCT l.task_id, '历史在线学习日志', 'archived_logs'
                FROM nn_online_logs AS l
                WHERE l.task_id IS NOT NULL
                  AND NOT EXISTS (SELECT 1 FROM tasks AS t WHERE t.id = l.task_id)
            """))
            if expected is not None:
                expected["tasks"] += restored.rowcount


def init_db():
    try:
        # Never let sqlite silently replace a disconnected, explicitly linked
        # database with a fresh empty file. New workspaces still create normally.
        if is_desktop_mode() and not _RAW_DB_ENV and read_settings().get("db_mode") == "existing":
            if not os.path.isfile(DB_PATH) or not os.path.getsize(DB_PATH):
                raise ValueError("找不到已关联的数据库或文件为空，请检查原工作区位置和磁盘连接")
        _initialize_schema(engine)
    except Exception:
        if is_desktop_mode():
            print("HPM_DB_UPGRADE=FAILED", flush=True)
        raise
