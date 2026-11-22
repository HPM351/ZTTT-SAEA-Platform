import os
from datetime import datetime
from sqlalchemy import create_engine, event, text, Column, Integer, String, Float, Boolean, JSON, DateTime, ForeignKey
from sqlalchemy.orm import declarative_base, sessionmaker
from project_config import PROJECT_ROOT

# 1. 数据库文件路径
DB_PATH = str(PROJECT_ROOT / "saea_data.db")
# 优先读取环境变量，默认回退到当前目录下的 db 文件
SQLALCHEMY_DATABASE_URL = os.getenv("DB_PATH", f"sqlite:///{DB_PATH}")

# 2. 创建数据库引擎
engine = create_engine(SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


@event.listens_for(engine, "connect")
def _enable_foreign_keys(connection, _record):
    connection.execute("PRAGMA foreign_keys=ON")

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
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


def init_db():
    Base.metadata.create_all(bind=engine)
    # Some older releases deleted the task row but kept its learning logs.
    # Restore only the known identity. Dates, configuration and paths are unknown.
    with engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO tasks (id, name, status)
            SELECT DISTINCT l.task_id, '历史在线学习日志', 'archived_logs'
            FROM nn_online_logs AS l
            WHERE l.task_id IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM tasks AS t WHERE t.id = l.task_id)
        """))
